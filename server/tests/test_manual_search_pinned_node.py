"""Start the pinned real Node plugin through ordinary member chat, with a local model endpoint."""
import json
import os

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from test_api import login, PASSWORD, send
from test_harness_real_runtime import image_fixture_settings, model_server, wait_run


def manual_reply():
    def respond(body, _blocks, result):
        assert "manual_search" in {tool["name"] for tool in body["tools"]}
        if result is None:
            return "", ("manual_search", {"query": "包装属性", "system": "MES", "top_k": 1})
        content = json.dumps(result, ensure_ascii=False)
        assert "小包" in content and "保存" in content and not result.get("is_error"), content
        return "选择小包，核对包装属性后保存。", None
    return respond


@pytest.mark.parametrize("model_server", [manual_reply], indirect=True)
def test_normal_member_manual_tool_initializes_and_returns_through_node(tmp_path, model_server):
    node, source = os.getenv("HARNESS_TEST_NODE"), os.getenv("HARNESS_TEST_SOURCE")
    if not node or not source:
        pytest.skip("requires installed pinned Node and Harness")
    base, requests = model_server
    app = create_app(image_fixture_settings(tmp_path, node, source, base))
    with TestClient(app) as client:
        service = app.state.service
        owner = service.create_user({"username": "manual-member", "role": "member", "display_name": "Member", "password": PASSWORD})
        login(client, owner["username"])
        kb = service.knowledge.save({"name":"Private manual","scope":"private"},owner)
        doc = service.knowledge.upload(kb["id"],owner,"fixture.md","包装属性：选择小包，核对包装属性后保存。".encode())
        response = client.post("/api/v1/assistants",json={"name":"手册","scope":"private","knowledge_base_ids":[kb["id"]],"connections":[]})
        assert response.status_code == 201
        aid = response.json()["id"]
        bound = client.put(f"/api/v1/assistants/{aid}/manuals/{doc['id']}",json={"system":"MES","version":1,"sha256":doc["sha256"]})
        assert bound.status_code == 200
        cid = client.post("/api/v1/conversations", json={"assistant_id":aid,"permission_mode":"manual"}).json()["id"]
        rid = send(client,cid,"怎样设置物料包装属性？","manual-native-test")["run_id"]
        result = wait_run(client,rid)
        assert result["status"] == "succeeded", (result.get("error_code"),result.get("error"),len(requests))
        assert len(requests) == 2
        events = client.get(f"/api/v1/runs/{rid}/trace").json()["events"]
        calls = [e["data"] for e in events if e["type"] == "tool.completed" and e["data"]["tool_name"] == "mcp__workspace__manual_search"]
        assert len(calls) == 1 and calls[0]["success"] is True
        source_id, = calls[0]["source_ids"]
        hit = service.db.one("SELECT document_id,version FROM manual_search_hits WHERE run_id=?", (rid,))
        assert hit == {"document_id":doc["id"],"version":1}
        messages = client.get(f"/api/v1/conversations/{cid}/messages").json()
        message, = [m for m in messages if m["role"] == "assistant" and "核对包装属性后保存" in m["text"]]
        citation, = message["citations"]
        assert citation == {"id": source_id, "number": 1, "kind": "knowledge", "title": "业务手册",
                            "attribution": "read", "url": f"/api/v1/sources/{source_id}"}
        source = client.get(citation["url"]).json()
        assert source["document_version"] == 1 and source["document_id"] is None
        assert client.get(source["content_url"]).status_code == 200
