"""A private official manual is separately pinned, addressed and audited in an ordinary run."""
from io import BytesIO
from types import SimpleNamespace
import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.config import Settings
from app.db import uid, dump
from app.harness_runtime import HarnessRuntime
from app.main import create_app
from app.manual_search import TOOL, search, arguments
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
    assert set(payload["results"][0]) == {"system", "excerpt", "source_id", "citation"}
    assert c.get("/api/v1/sources/" + payload["results"][0]["source_id"]).status_code == 404
    hit=e.service.db.one("SELECT * FROM manual_search_hits WHERE run_id=?",(rid,))
    assert hit["document_id"]==e.doc["id"] and hit["sha256"]==e.doc["sha256"]
    assert search(e.service,e.owner,e.aid,rid,uid(),{"query":"拼盒","system":"ERP"})["results"]==[]
    assert e.service.db.one("SELECT COUNT(*) n FROM evidence_sources WHERE run_id=?", (rid,))["n"] == 1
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


def manual_pdf():
    writer = PdfWriter()
    writer.add_blank_page(320, 200)
    page = writer.add_blank_page(320, 200)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 30 100 Td (Confirm packaging label settings before saving.) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def complete_manual_hit(env, run_id, source_id, *, call_id="manual-tool-event", success=True, tool=TOOL):
    env.service.db.event(run_id, "tool.completed", {
        "tool_name": tool, "tool_call_id": call_id, "success": success, "source_ids": [source_id],
    })


@pytest.mark.parametrize("revocation", ["manual_unbound", "other_document_version", "assistant_knowledge_removed"])
def test_manual_sources_disclose_version_and_page_only_through_authorized_routes(member, revocation):
    e = member
    pdf = manual_pdf()
    doc = e.service.knowledge.upload(e.kb["id"], e.owner, "private-device-labels.pdf", pdf)
    endpoint = f"/api/v1/assistants/{e.aid}/manuals/{doc['id']}"
    assert e.client.put(endpoint, json={**e.grant, "sha256": doc["sha256"]}).status_code == 200
    _, rid = prepare(e)
    result = search(e.service, e.owner, e.aid, rid, "provider-call", {"query": "packaging label settings"})
    hit, = result["results"]
    assert set(hit) == {"system", "excerpt", "source_id", "citation"}
    assert "Confirm packaging" in hit["excerpt"] and "private-device-labels.pdf" not in str(hit)
    source_id = hit["source_id"]
    assert e.service.db.one("SELECT kind,resource_type FROM evidence_sources WHERE id=?", (source_id,)) == {
        "kind": "knowledge", "resource_type": "manual_source",
    }
    assert not e.service.evidence.trusted_sources(rid, [source_id], e.owner)
    assert e.service.evidence.trusted_sources(rid, [source_id], e.owner, include_pending=True)
    complete_manual_hit(e, rid, source_id)
    detail = f"/api/v1/sources/{source_id}"
    assert e.client.get(detail).status_code == 404
    uncited = e.service.evidence.finalize(rid, "Review the settings before saving.")
    cited = e.service.evidence.finalize(rid, "Review the settings first. " + hit["citation"])
    assert uncited["citations"] == [{
        "id": source_id, "number": 1, "kind": "knowledge", "url": detail,
        "attribution": "read", "title": "业务手册",
    }]
    assert len(cited["citations"]) == 1 and cited["citations"][0]["attribution"] == "cited"
    assert "手册检索记录" in uncited["text"]
    assert all("private-device-labels.pdf" not in json.dumps(answer) and doc["id"] not in json.dumps(answer)
               for answer in (uncited, cited))
    _, another_run = prepare(e)
    assert not e.service.evidence.finalize(another_run, hit["citation"])["citations"]
    e.service.db.execute("UPDATE runs SET status='succeeded' WHERE id=?", (rid,))
    source = e.client.get(detail)
    assert source.status_code == 200
    assert source.json()["title"] == "private-device-labels.pdf" and source.json()["document_version"] == 1
    assert source.json()["locator"]["page"] == 2
    assert source.json()["document_id"] is None
    assert source.json()["content_url"] == detail + "/content"
    original = e.client.get(detail + "/content")
    assert original.status_code == 200 and original.content == pdf
    assert original.headers["Content-Security-Policy"] == "sandbox"
    assert original.headers["Cache-Control"] == "private, no-store"
    login(e.client, "other-member")
    assert e.client.get(detail).status_code in (403, 404)
    assert e.client.get(detail + "/content").status_code in (403, 404)
    login(e.client, "owner-member")
    if revocation == "manual_unbound":
        assert e.client.delete(endpoint).status_code == 204
    elif revocation == "other_document_version":
        e.service.db.execute("UPDATE knowledge_documents SET current_version=2 WHERE id=?", (doc["id"],))
    else:
        e.service.db.execute("UPDATE assistants SET knowledge_base_ids='[]' WHERE id=?", (e.aid,))
    assert e.client.get(detail).status_code == 404
    assert e.client.get(detail + "/content").status_code == 404
    assert e.client.get(f"/api/v1/runs/{rid}/sources").json() == []
    assert e.client.get(f"/api/v1/knowledge-documents/{doc['id']}/content?version=1").status_code == 200


@pytest.mark.parametrize("failure", ["never_completed", "tool_failed", "other_tool", "transport_timeout", "turn_failed"])
def test_failed_or_discarded_manual_hit_is_not_exposed(member, failure):
    e = member
    assert e.client.put(e.endpoint, json=e.grant).status_code == 200
    _, rid = prepare(e)
    result = search(e.service, e.owner, e.aid, rid, "provider-call", {"query": "拼盒"})
    hit, = result["results"]
    source_id = hit["source_id"]
    if failure != "never_completed":
        complete_manual_hit(e, rid, source_id, success=failure != "tool_failed",
                            tool="mcp__workspace__knowledge_search" if failure == "other_tool" else TOOL)
    if failure == "transport_timeout":
        e.service.db.event(rid, "tool.discarded", {"tool_name": TOOL, "tool_call_id": "manual-tool-event",
                                                  "error_code": "HARNESS_RESULT_DELIVERY_TIMEOUT"})
    turn_status = "failed" if failure == "turn_failed" else "succeeded"
    e.service.db.execute("UPDATE runs SET status=? WHERE id=?", (turn_status, rid))
    for text in ("Review settings first.", hit["citation"]):
        answer = e.service.evidence.finalize(rid, text, include_manual=turn_status == "succeeded")
        assert answer["citations"] == [] and source_id not in answer["text"]
    assert e.client.get("/api/v1/sources/" + source_id).status_code == 404
    assert e.client.get("/api/v1/sources/" + source_id + "/content").status_code == 404
    assert e.client.get(f"/api/v1/runs/{rid}/sources").json() == []
