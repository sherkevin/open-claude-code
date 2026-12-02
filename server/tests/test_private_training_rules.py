import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import uid
from app.main import create_app
from app.training_rules import RULES
from test_api import FakeRuntime, PASSWORD, login, poll, send


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_KNOWLEDGE_EMBEDDING_MODEL", "local-lexical-v1")
    settings = Settings(data_dir=tmp_path, provider_settings="", runtime_type="harness", model="fixture",
                        origins=("http://testserver",), mcp_hosts=("127.0.0.1",))
    with TestClient(create_app(settings, runtime_factory=FakeRuntime)) as client:
        yield client


def provision(client):
    user = client.app.state.service.create_user({"username":"learner","role":"member","display_name":"会员","password":PASSWORD})
    login(client, user["username"])
    template=Path(__file__).resolve().parents[2]/"examples/preserve-training-as-skills/SKILL.md"
    marker=client.post("/api/v1/skills/import",json={"markdown":template.read_text(),"scope":"private"}).json()
    assert marker["name"]=="preserve-training-as-skills" and marker["required_tools"]==[]
    a = client.post("/api/v1/assistants", json={"name":"显示偏好验收","scope":"private","connections":[],"skill_ids":[marker["id"]]}).json()
    return user, a


def teach(client, aid, question="记成规则：以后并列比较时采用表格。", wait=poll):
    cid = client.post("/api/v1/conversations",json={"assistant_id":aid}).json()["id"]
    run = send(client,cid,question,uid())
    assert wait(client,run["run_id"])["status"] == "succeeded"
    mid = run["message"]["id"]
    return cid, mid, f"/api/v1/conversations/{cid}/messages/{mid}/training-rule"


def choice(review, option="table"):
    topic = next(t for t in review["topics"] if t["id"] == "comparison")
    return {"topic":"comparison","choice":option,"confirmed":True,"expected_revision":topic["revision"],
            "expected_assistant_revision":review["assistant_revision"]}


def save(client, url, option="table"):
    review = client.get(url)
    assert review.status_code == 200,review.text
    args = choice(review.json(), option)
    response = client.post(url,json=args)
    assert response.status_code == 200,response.text
    return response.json(), args


def next_chat(client, aid):
    cid = client.post("/api/v1/conversations",json={"assistant_id":aid}).json()["id"]
    r = send(client,cid,"请按已约定的方式比较两个字段的显示",uid())
    assert poll(client,r["run_id"])["status"] == "succeeded"
    return json.loads(client.app.state.service.require("runs",r["run_id"])["skill_snapshots"])


def test_member_confirm_update_conflict_and_revoke(session):
    client=session
    user, a=provision(client)
    svc=client.app.state.service
    cid,mid,url=teach(client,a["id"])
    assert next_chat(client,a["id"]) == []
    first,args=save(client,url)
    rule=client.get("/api/v1/skills/"+first["id"]).json()
    assert rule["scope"]=="private" and rule["owner_id"]==user["id"] and rule["required_tools"]==[] and rule["resources"]=={}
    assert rule["instructions"]==RULES["comparison"][1]["table"] and rule["revision"]==1
    assert client.post(url,json=args).json()==first
    assert [x["id"] for x in next_chat(client,a["id"])]==[rule["id"]]
    _,_,url2=teach(client,a["id"],"下次比较时按项目列点。请记成规则。")
    second,_=save(client,url2,"list")
    assert (second["id"],second["revision"])==(first["id"],2)
    assert client.post(url,json=args).status_code==409
    assert [s["instructions"] for s in next_chat(client,a["id"])]==[RULES["comparison"][1]["list"]]
    assert len(client.get("/api/v1/skills/"+first["id"]+"/versions").json())==2
    proof=svc.db.one("SELECT * FROM private_chat_rules WHERE skill_id=? AND skill_revision=1",(rule["id"],))
    assert (proof["source_conversation_id"],proof["message_id"],proof["choice"])==(cid,mid,"table")
    assert "以后" not in json.dumps(proof,ensure_ascii=False)
    assert client.patch("/api/v1/skills/"+rule["id"],json={"expected_revision":2,"enabled":False}).status_code==200
    assert next_chat(client,a["id"])==[]
    assert client.delete("/api/v1/skills/"+rule["id"]).status_code==204
    _,_,again=teach(client,a["id"])
    fresh,_=save(client,again)
    assert fresh["id"] != rule["id"] and fresh["revision"] == 1
    assert [x["id"] for x in next_chat(client,a["id"])] == [fresh["id"]]


@pytest.mark.parametrize("external_edit", [
    {"instructions":"独立编辑的内容"}, {"description":"独立维护的用途"}, {"name":"另一个用途"},
])
def test_approval_role_owner_scope_answer_and_unrelated_skill(session, external_edit):
    client=session
    user,a=provision(client)
    another=client.post("/api/v1/assistants",json={"name":"未启用","scope":"private","connections":[]}).json()
    _,_,not_enabled=teach(client,another["id"])
    assert client.get(not_enabled).status_code==403
    cid,mid,url=teach(client,a["id"],"记成规则：测试数据 12345，请生成固定输出。")
    review=client.get(url).json()
    args=choice(review)
    for mutation in ({"confirmed":False},{"choice":"测试数据12345"},{"instructions":"测试数据12345"},{"required_tools":["query"]}):
        response=client.post(url,json={**args,**mutation})
        assert response.status_code==422,response.text
    reply=next(m["id"] for m in client.get(f"/api/v1/conversations/{cid}/messages").json() if m["role"]=="assistant")
    assert client.get(url.replace(mid,reply)).status_code==422
    _,_,plain=teach(client,a["id"],"这个回答不要保存成规则。")
    assert client.get(plain).status_code==422
    assert [s["name"] for s in client.get("/api/v1/skills").json()] == ["preserve-training-as-skills"]
    saved,_=save(client,url)
    sid=saved["id"]
    assert "12345" not in json.dumps(client.get("/api/v1/skills/"+sid).json(),ensure_ascii=False)
    client.patch("/api/v1/skills/"+sid,json={"expected_revision":1,**external_edit})
    assert next_chat(client,a["id"])==[]
    _,_,again=teach(client,a["id"])
    assert client.post(again,json=choice(client.get(again).json())).status_code==409
    client.app.state.service.create_user({"username":"second","role":"member","display_name":"其他会员","password":PASSWORD})
    login(client,"second")
    assert client.get(url).status_code in (403,404)
    assert client.get("/api/v1/skills/"+sid).status_code in (403,404)
    assert client.post(url,json=args).status_code in (403,404)


def style_response():
    def respond(body, blocks, result):
        prompt=" ".join(b.get("text","") for b in blocks)
        if "比较甲项与乙项的展示方式" in prompt:
            assert RULES["comparison"][1]["table"] in prompt,prompt
            return "| 项目 | 展示 |\n| --- | --- |\n| 甲项 | 待选 |\n| 乙项 | 待选 |",None
        return "你可以在自己的消息下查看并确认长期规则。",None
    return respond


from test_harness_real_runtime import image_fixture_settings, model_server, wait_run


@pytest.mark.parametrize("model_server",[style_response],indirect=True)
def test_pinned_node_observes_saved_rule_in_new_member_chat(tmp_path, model_server):
    node,source=os.getenv("HARNESS_TEST_NODE"),os.getenv("HARNESS_TEST_SOURCE")
    if not node or not source:pytest.skip("requires pinned Node runtime")
    base,records=model_server
    with TestClient(create_app(image_fixture_settings(tmp_path,node,source,base))) as client:
        _,a=provision(client)
        _,_,url=teach(client,a["id"],wait=wait_run)
        saved,_=save(client,url)
        cid=client.post("/api/v1/conversations",json={"assistant_id":a["id"]}).json()["id"]
        r=send(client,cid,"比较甲项与乙项的展示方式",uid())
        result=wait_run(client,r["run_id"])
        assert result["status"]=="succeeded",(result.get("error_code"),result.get("error"))
        messages=client.get(f"/api/v1/conversations/{cid}/messages").json()
        assert any(m["role"]=="assistant" and "| 甲项 |" in m["text"] for m in messages)
        assert len(records)==1  # The training proposal never reached the model.
        assert not any(t["name"] in ("read_bound_skill","save_skill") for t in records[0]["tools"])
        assert not any(e["type"]=="tool.started" for e in client.get(f"/api/v1/runs/{r['run_id']}/trace").json()["events"])
