"""Exercise the private default Skill via the member HTTP UI API and the actual pinned Node runtime."""
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.private_metric_batch import NAME
from test_api import PASSWORD, login, send
from test_harness_mcp_tools import SYNTHETIC_CREDENTIAL, mcp_server
from test_harness_real_runtime import image_fixture_settings, model_server, wait_run
from test_huawi_private_metric_batch import query, scalar


def batch_model_reply():
    step = 0
    query_args = query("ledger")

    def answer(body, blocks, result):
        nonlocal step
        names = {tool["name"] for tool in body["tools"]}
        external, = [name for name in names if name.startswith("external_")]
        assert NAME in names
        sequence = [
            ("", (NAME, {"operation": "begin", "query_tool": external,
                         "metrics": [{"label": "Fixture count", "query": query_args}]})),
            ("", (external, query_args)), ("", (NAME, {"operation": "settle"})),
            ("Fixture count is zero.", None),
        ]
        next_step = sequence[step]
        step += 1
        return next_step
    return answer


@pytest.mark.parametrize("model_server", [batch_model_reply], indirect=True)
def test_member_default_skill_initializes_and_settles_with_pinned_node(tmp_path, model_server, mcp_server):
    node, source = os.getenv("HARNESS_TEST_NODE"), os.getenv("HARNESS_TEST_SOURCE")
    if not node or not source:
        pytest.skip("requires pinned Node Harness")
    base, requests = model_server
    settings = image_fixture_settings(tmp_path, node, source, base)
    settings.mcp_hosts = ("127.0.0.1",)
    mcp_server.tools = [{"name": "query", "description": "Synthetic read", "inputSchema": {"type": "object"},
                         "annotations": {"readOnlyHint": True}}]
    mcp_server.structured_override = scalar("ledger", 0)
    app = create_app(settings)
    with TestClient(app) as client:
        service = app.state.service
        service.create_user({"username": "fixture-huawei", "display_name": "Fixture", "role": "member",
                             "password": PASSWORD})
        login(client, "fixture-huawei")
        source_md = Path(__file__).resolve().parents[2] / "examples/huawi-metric-batch/SKILL.md"
        skill = client.post("/api/v1/skills/import", json={"markdown": source_md.read_text(), "scope": "private"})
        assert skill.status_code == 201, skill.text
        conn = client.post("/api/v1/connections", json={"name": "Local fixture", "url": mcp_server.url,
                           "auth_type": "bearer", "credential": SYNTHETIC_CREDENTIAL, "scope": "private"})
        assert conn.status_code == 201, conn.text
        cid = conn.json()["id"]
        assert client.post(f"/api/v1/connections/{cid}/test").json()["status"] == "connected"
        assistant = client.post("/api/v1/assistants", json={"name": "Fixture assistant", "scope": "private",
                     "skill_ids": [skill.json()["id"]], "connections": [{"connection_id": cid,
                                   "allowed_tools": ["query"], "auto_approved_tools": []}]})
        assert assistant.status_code == 201, assistant.text
        conv = client.post("/api/v1/conversations", json={"assistant_id": assistant.json()["id"],
                                                          "permission_mode": "manual"}).json()
        run = send(client, conv["id"], "Return the fixture metric.", "metric-batch-pinned-node")["run_id"]
        pending = wait_run(client, run, {"awaiting_approval"})
        assert pending["status"] == "awaiting_approval", (pending.get("error_code"),len(requests),len(mcp_server.calls))
        assert not mcp_server.calls
        approval, = pending["approvals"]
        assert approval["tool_name"] == f"mcp__c{cid}__query"
        decision = client.post(f"/api/v1/approvals/{approval['id']}/decision", json={"decision": "allow"})
        assert decision.status_code == 200, decision.text
        assert wait_run(client, run)["status"] == "succeeded"
        assert len(requests) == 4 and [c["arguments"] for c in mcp_server.calls] == [query("ledger")]
        trace = client.get(f"/api/v1/runs/{run}/trace").json()
        completions = [e["data"] for e in trace["events"] if e["type"] == "tool.completed"
                       and "metric_batch_receipt" in e["data"]]
        assert len(completions) == 2 and "business_result" not in completions[0]
        assert completions[1]["metric_batch_receipt"]["complete"] is True
        assert completions[1]["business_result"]["rows"][0] == {
            "metric": "Fixture count", "value": "0", "status": "已取得", "note": None,
        }
