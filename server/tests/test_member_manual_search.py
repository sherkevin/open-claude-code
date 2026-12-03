"""A private official manual is separately pinned, addressed and audited in an ordinary run."""
from types import SimpleNamespace
import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import uid, dump
from app.harness_runtime import HarnessRuntime
from app.main import create_app
from app.manual_search import search, arguments
from app.security import AppError
from test_api import FakeRuntime, PASSWORD, login


@pytest.fixture
def member(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_KNOWLEDGE_EMBEDDING_MODEL","local-lexical-v1")
    settings=Settings(data_dir=tmp_path,provider_settings="",runtime_type="harness",model="fixture",origins=("http://testserver",))
    with TestClient(create_app(settings,runtime_factory=FakeRuntime)) as client:
        service=client.app.state.service
        owner,other=[service.create_user({"username":name,"password":PASSWORD,"role":"member","display_name":name})
                     for name in ("owner-member","other-member")]
        login(client,"owner-member")
        kb=service.knowledge.save({"name":"合成手册","scope":"private"},owner)
        doc=service.knowledge.upload(kb["id"],owner,"fixture.md","## 拼盒操作\n选择包装层级，核对拼盒数量，保存拼盒设置。".encode())
        decoy=service.knowledge.upload(kb["id"],owner,"decoy.md","拼盒操作的无关草稿。禁止进入检索。".encode())
        aid=service.save_assistant({"name":"手册测试","scope":"private","knowledge_base_ids":[kb["id"]],"connections":[]},user=owner)["id"]
        endpoint=f"/api/v1/assistants/{aid}/manuals/{doc['id']}"
        grant={"system":"MES","version":doc["version"],"sha256":doc["sha256"]}
        yield SimpleNamespace(client=client,service=service,owner=owner,other=other,kb=kb,doc=doc,decoy=decoy,aid=aid,endpoint=endpoint,grant=grant)


def prepare(env):
    service=env.service
    cid=service.create_conversation({"assistant_id":env.aid,"title":"ordinary","permission_mode":"manual"},env.owner)["id"]
    run_id=service.prepare_run(cid,{"text":"MES 如何拼盒？","file_ids":[],"client_request_id":uid()},env.owner)[0]["run_id"]
    service.db.execute("UPDATE runs SET status='running' WHERE id=?",(run_id,))
    return cid, run_id


def test_normal_owner_registration_and_tool_result(member):
    e=member; c=e.client
    login(c,"other-member"); assert c.put(e.endpoint,json=e.grant).status_code in (403,404)
    login(c,"owner-member"); assert c.put(e.endpoint,json={**e.grant,"sha256":"0"*64}).status_code==409
    assert c.put(e.endpoint,json=e.grant).status_code==200
    cid,rid=prepare(e)
    rt=HarnessRuntime(e.service,cid,e.service.runtime_config(cid),None,None)
    assert "manual_search" in {d["name"] for d in rt.bridge.definitions()}
    rt.current_run=e.service.require("runs",rid)
    response=asyncio.run(rt.bridge.tools["manual_search"].handler({"query":"如何拼盒","system":"MES","top_k":1}))
    assert not response.get("is_error"),response
    payload=json.loads(response["content"][0]["text"])
    assert payload["status"]=="found" and "保存拼盒设置" in payload["results"][0]["excerpt"]
    assert "无关草稿" not in str(payload) and "fixture.md" not in str(payload) and "document_id" not in str(payload)
    hit=e.service.db.one("SELECT * FROM manual_search_hits WHERE run_id=?",(rid,))
    assert hit["document_id"]==e.doc["id"] and hit["sha256"]==e.doc["sha256"]
    assert search(e.service,e.owner,e.aid,rid,uid(),{"query":"拼盒","system":"ERP"})["results"]==[]
    assert c.delete(e.endpoint).status_code==204
    with pytest.raises(AppError):search(e.service,e.owner,e.aid,rid,uid(),{"query":"拼盒"})
    from app.huawi_receipt_resume import require_readable_receipt_history
    with pytest.raises(AppError,match="BUSINESS_CONTEXT_REQUIRES_NEW_CONVERSATION"):
        require_readable_receipt_history(e.service,cid,e.owner["id"])


def test_changed_document_and_unauthorized_context_fail_closed(member):
    e=member;assert e.client.put(e.endpoint,json=e.grant).status_code==200
    cid,rid=prepare(e)
    with pytest.raises(AppError):search(e.service,e.other,e.aid,rid,uid(),{"query":"拼盒"})
    with pytest.raises(AppError):arguments({"query":"x","document_id":e.decoy["id"]})
    with pytest.raises(AppError):arguments({"query":"x","top_k":True})
    e.service.db.execute("UPDATE knowledge_documents SET current_version=2 WHERE id=?",(e.doc["id"],))
    with pytest.raises(AppError):search(e.service,e.owner,e.aid,rid,uid(),{"query":"拼盒"})
    assert e.service.db.one("SELECT COUNT(*) n FROM manual_search_hits")["n"]==0

def test_revocation_of_one_hit_cannot_be_hidden_by_another_live_binding(member):
    e = member
    assert e.client.put(e.endpoint,json=e.grant).status_code == 200
    alternate = f"/api/v1/assistants/{e.aid}/manuals/{e.decoy['id']}"
    assert e.client.put(alternate,json={**e.grant,"system":"ERP","sha256":e.decoy["sha256"]}).status_code == 200
    cid,rid = prepare(e)
    assert search(e.service,e.owner,e.aid,rid,uid(),{"query":"拼盒","system":"MES"})["status"] == "found"
    assert e.client.delete(e.endpoint).status_code == 204
    with pytest.raises(AppError,match="MANUAL_VERSION_CHANGED"):
        e.service.authorize_tool(cid,"mcp__workspace__manual_search",{"query":"拼盒"})
