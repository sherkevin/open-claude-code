import json
import re
import time
from uuid import UUID
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import uid
from app.main import create_app
from app.private_reminders import ReminderCreate, chat_intent, create, deliver_due
from test_api import FakeRuntime, PASSWORD, login, poll, send

ROOT = "/api/v1/reminders"
MARKER = Path(__file__).resolve().parents[2]/"examples/xiaoguanbao-reminder-messages/SKILL.md"


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_KNOWLEDGE_EMBEDDING_MODEL","local-lexical-v1")
    return Settings(data_dir=tmp_path, provider_settings="", runtime_type="harness", model="fixture",
                    origins=("http://testserver",), mcp_hosts=("127.0.0.1",))


def setup(client, name="reminder-member", enrolled=True):
    svc=client.app.state.service
    user=svc.create_user({"username":name,"role":"member","display_name":name,"password":PASSWORD})
    login(client,name)
    marker=client.post("/api/v1/skills/import",json={"markdown":MARKER.read_text(),"scope":"private"}).json()
    assistant=client.post("/api/v1/assistants",json={"name":"提醒验收","scope":"private","connections":[],
                          "skill_ids":[marker["id"]] if enrolled else []}).json()
    cid=client.post("/api/v1/conversations",json={"assistant_id":assistant["id"]}).json()["id"]
    return user,assistant,marker,cid


def data(text="核对演示资料", seconds=60):
    return {"text":text,"request_id":uid(),"scheduled_at":(datetime.now(timezone.utc)+timedelta(seconds=seconds)).isoformat()}


def url(cid):
    return f"/api/v1/conversations/{cid}/reminders"


def list_messages(client, **params):
    response=client.get(ROOT,params={"view":"messages",**params})
    assert response.status_code==200,response.text
    return response.json()["items"]


def ask(client,cid,question):
    accepted=send(client,cid,question,uid())
    result=poll(client,accepted["run_id"])
    assert result["status"]=="succeeded",result
    assert result["execution_kind"]=="private_reminder" and result["model_call_count"]==0
    svc=client.app.state.service
    run=svc.require("runs",accepted["run_id"])
    meta=json.loads(run["execution_meta"])
    assert meta["execution_kind"]=="private_reminder" and meta["model_call_count"]==0
    return svc.require("messages",run["assistant_message_id"])["text"]


def test_real_worker_delivers_after_restart_and_owner_can_find_and_read(settings):
    with TestClient(create_app(settings,runtime_factory=FakeRuntime)) as client:
        member,_,_,cid=setup(client)
        assert client.get(ROOT+"/capability").json()=={"enabled":True}
        assert client.get(url(cid)+"/capability").json()=={"enabled":True}
        assert "确认" in ask(client,cid,"明早九点提醒我核对资料")
        assert client.get(ROOT).json()["items"]==[]
        body=data(seconds=3)
        created=client.post(url(cid),json=body)
        assert created.status_code==201,created.text
        plan=created.json();code=plan["reminder_code"]
        assert re.fullmatch(r"TX-[A-Z2-7]{4}-[A-Z2-7]{4}",code)
        assert "id" not in plan and plan["title"] is None and plan["delivered_at"] is None
        assert client.post(url(cid),json=body).json()==plan
        assert list_messages(client,q=code)==[]
        assert "尚未送达" in ask(client,cid,"查提醒 "+code)
        assert client.get("/api/v1/schedules").json()["items"]==[]
        count=client.app.state.service.db.one("SELECT count(*) n FROM runs")["n"]
    with TestClient(create_app(settings,runtime_factory=FakeRuntime)) as client:
        login(client,member["username"])
        deadline=time.monotonic()+10
        while not (hits:=list_messages(client,q="演示资料",unread_only=True)) and time.monotonic()<deadline:
            time.sleep(.12)
        assert len(hits)==1 and code in hits[0]["title"] and hits[0]["status"]=="delivered"
        assert hits[0]["delivered_at"]>=plan["scheduled_at"] and hits[0]["scheduled_at"]==plan["scheduled_at"]
        svc=client.app.state.service
        assert svc.db.one("SELECT count(*) n FROM runs")["n"]==count
        assert svc.db.one("SELECT count(*) n FROM message_queue")["n"]==0
        deliver_due(svc);deliver_due(svc)
        assert len(list_messages(client,q=code.lower()))==1
        assert "已送达" in ask(client,cid,"查提醒 "+code)
        assert client.post(f"{ROOT}/{code}/cancel").status_code==409
        result=client.post(f"{ROOT}/{code}/read")
        assert result.status_code==200 and result.json()["read_at"]
        assert list_messages(client,q=code,unread_only=True)==[]
        assert [r["text"] for r in list_messages(client,q=code,unread_only=False)]==[body["text"]]
        assert client.post(url(cid),json=body).json()["status"]=="delivered"


def test_concurrent_replay_conflict_cancellation_and_legacy_id(settings):
    with TestClient(create_app(settings,runtime_factory=FakeRuntime)) as client:
        user,_,_,cid=setup(client)
        svc=client.app.state.service
        body=data()
        with ThreadPoolExecutor(max_workers=3) as pool:
            replies=list(pool.map(lambda _:create(svc,user,cid,ReminderCreate(**body)),range(3)))
        assert replies[0]==replies[1]==replies[2]
        code=replies[0]["reminder_code"]
        assert client.post(url(cid),json={**body,"text":"changed"}).status_code==409
        assert client.post(f"{ROOT}/{code}/read").status_code==409
        internal=svc.db.one("SELECT id FROM private_reminder_plans WHERE reminder_code=?",(code,))["id"]
        assert "确认取消" in ask(client,cid,"取消提醒 "+code)
        assert client.post(f"{ROOT}/{UUID(internal)}/cancel").json()["status"]=="cancelled"
        assert client.post(f"{ROOT}/{code}/cancel").json()["status"]=="cancelled"
        svc.db.execute("UPDATE private_reminder_plans SET scheduled_at=? WHERE id=?",("2000-01-01T00:00:00+00:00",internal))
        deliver_due(svc)
        assert list_messages(client)==[]
        assert client.get(ROOT,params={"q":code}).json()["items"][0]["status"]=="cancelled"


@pytest.mark.parametrize("revocation",["unbind","disable_skill","disable_user","archive","change_assistant","disable_assistant"])
def test_due_rechecks_current_authority(settings,revocation):
    with TestClient(create_app(settings,runtime_factory=FakeRuntime)) as client:
        user,a,marker,cid=setup(client)
        svc=client.app.state.service
        code=client.post(url(cid),json=data()).json()["reminder_code"]
        if revocation=="unbind":
            svc.db.execute("UPDATE assistants SET skill_ids='[]' WHERE id=?",(a["id"],))
        if revocation=="disable_skill":
            svc.db.execute("UPDATE skills SET enabled=0 WHERE id=?",(marker["id"],))
        if revocation=="disable_user":
            svc.db.execute("UPDATE users SET enabled=0 WHERE id=?",(user["id"],))
        if revocation=="archive":
            svc.db.execute("UPDATE conversations SET archived=1 WHERE id=?",(cid,))
        if revocation=="change_assistant":
            other=client.post("/api/v1/assistants",json={"name":"其他助手","scope":"private","skill_ids":[marker["id"]]}).json()
            svc.db.execute("UPDATE conversations SET assistant_id=? WHERE id=?",(other["id"],cid))
        if revocation=="disable_assistant":
            svc.db.execute("UPDATE assistants SET enabled=0 WHERE id=?",(a["id"],))
        svc.db.execute("UPDATE private_reminder_plans SET scheduled_at=? WHERE reminder_code=?",("2000-01-01T00:00:00+00:00",code))
        deliver_due(svc)
        assert svc.db.one("SELECT status FROM private_reminder_plans WHERE reminder_code=?",(code,))["status"]=="failed"
        assert svc.db.one("SELECT count(*) n FROM private_reminder_messages")["n"]==0
        assert svc.db.one("SELECT count(*) n FROM message_queue")["n"]==0


def test_cross_account_and_non_enrolled_assistant(settings):
    with TestClient(create_app(settings,runtime_factory=FakeRuntime)) as client:
        owner,_,_,cid=setup(client)
        body=data()
        code=client.post(url(cid),json=body).json()["reminder_code"]
        other,_,_,foreign=setup(client,name="reminder-other",enrolled=False)
        assert client.get(ROOT+"/capability").json()=={"enabled":False}
        assert client.get(url(foreign)+"/capability").json()=={"enabled":False}
        assert client.get(url(cid)+"/capability").status_code==404
        assert client.post(url(cid),json=data()).status_code==404
        assert client.post(url(foreign),json=data()).status_code==403
        assert client.post(f"{ROOT}/{code}/cancel").status_code==404
        assert client.post(f"{ROOT}/{code}/read").status_code==404
        assert client.get(ROOT,params={"q":code}).json()["items"]==[]
        assert list_messages(client)==[]
        login(client,owner["username"])
        for stamp in ["2026-12-02T12:00:00",data(seconds=-3)["scheduled_at"],data(seconds=400*86400)["scheduled_at"]]:
            assert client.post(url(cid),json={**body,"request_id":uid(),"scheduled_at":stamp}).status_code==422
        for text in [" ","x"*2001]:
            assert client.post(url(cid),json={**body,"request_id":uid(),"text":text}).status_code==422
        assert client.post("/api/v1/auth/logout").status_code in {200,204}
        assert client.get(ROOT).status_code==401


@pytest.mark.parametrize(("text","expected"),[
    ("明早九点提醒我查看资料","create"),("请帮我添加一次性提醒","create"),
    ("查找我的提醒消息","find"),("请取消提醒 TX-AAAA-BBBB","cancel"),
    ("每天九点提醒我",""),("昨天谁提醒我了？",""),("普通问数","")])
def test_explicit_chat_intent(text,expected):
    assert (chat_intent(text) or "")==expected


def test_mailbox_uses_atomic_delivery_and_immutable_text_and_owner(settings, monkeypatch):
    with TestClient(create_app(settings,runtime_factory=FakeRuntime)) as client:
        user,_,_,cid=setup(client)
        svc=client.app.state.service
        code=client.post(url(cid),json=data("验收快照")).json()["reminder_code"]
        db=svc.db
        db.execute("UPDATE private_reminder_plans SET scheduled_at=? WHERE reminder_code=?",("2000-01-01T00:00:00+00:00",code))
        write=db.execute
        def interrupt(sql, *args, **kw):
            if sql.startswith("UPDATE private_reminder_plans SET status='delivered'"):
                raise RuntimeError("test interruption")
            return write(sql,*args,**kw)
        with monkeypatch.context() as patch:
            patch.setattr(db,"execute",interrupt)
            with pytest.raises(RuntimeError,match="test interruption"):
                deliver_due(svc)
        assert list_messages(client)==[]
        assert db.one("SELECT status FROM private_reminder_plans WHERE reminder_code=?",(code,))["status"]=="scheduled"
        deliver_due(svc)
        db.execute("UPDATE private_reminder_plans SET text='测试计划已变更' WHERE reminder_code=?",(code,))
        assert list_messages(client,q="快照")[0]["text"]=="验收快照"
        assert list_messages(client,q="已变更")==[]
        assert list_messages(client,q="%")==[]
        other,_,_,other_cid=setup(client,name="separate-account")
        assert client.get(url(other_cid)+"/capability").json()["enabled"]
        assert list_messages(client,q=code)==[]
        assert client.post(f"{ROOT}/{code}/read").status_code==404
        assert "没有找到" in ask(client,other_cid,"查提醒 "+code)
        svc.create_user({"username":"reminders-isolated-admin","display_name":"隔离管理员","role":"admin","password":PASSWORD})
        login(client,"reminders-isolated-admin")
        assert list_messages(client,q=code)==[]
        assert client.post(f"{ROOT}/{code}/read").status_code==404
