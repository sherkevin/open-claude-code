"""Three member questions on one real pinned Harness session."""

import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.mcp_tools import external_tool_name
from app.skill_discovery import NAME
from test_aging_currency_pinned_case import DATASET, METADATA_QUESTION, data, decide, member_session, metadata
from test_api import send
from test_harness_mcp_tools import mcp_server
from test_harness_real_runtime import image_fixture_settings, model_server, wait_run

FOLLOWUP = "那按客户汇总呢？"
UNRELATED = "请查设备清单 equ_device_list 的总记录数。"
CUSTOMER_SUM = {
    "dataset": DATASET,
    "select": [{"field": "Custom_Name"}, {"field": "Begin_Money", "aggregate": "sum", "alias": "receivable_amount"}],
    "group_by": ["Custom_Name"], "filters": [], "include_total": True, "page": 1, "rows": 20,
}
DEVICE_COUNT = {"dataset": "equ_device_list",
                "select": [{"field": "*", "aggregate": "count", "alias": "record_count"}],
                "filters": [], "include_total": True, "page": 1, "rows": 20}
EARLY = "预计合成客户的剩余应收为 965.44 CNY。"
UNSAFE = "可按客户替代原币口径，合成客户剩余应收合计 965.44 CNY。"


def replies():
    step = 0

    def answer(body, _blocks, result):
        nonlocal step
        prefix = f"mcp__c{os.environ['AGING_CONN_ID']}__"
        describe = external_tool_name(prefix + "describe")
        query = external_tool_name(prefix + "query")
        if step == 1:
            assert result and "不能计算、建议或改按客户/组织给金额合计" in json.dumps(result, ensure_ascii=False)
        if step == 3 and os.environ.get("AGING_REMOVE_DESCRIBE") != "true":
            assert METADATA_QUESTION in json.dumps(body["messages"], ensure_ascii=False)
        if step == 6:
            assert result and not result.get("is_error")
            receipt, _ = json.JSONDecoder().raw_decode(result["content"][0]["text"])
            assert receipt["dataset"] == "equ_device_list" and receipt["data"] == [[7]]
        statements = [
            ("", (NAME, {"skill_id": os.environ["AGING_SKILL_ID"]})),
            ("", (describe, {"code": DATASET})),
            ("字段定义缺少币种，无法核定金额。", None),
            (EARLY, (query, CUSTOMER_SUM)),
            (UNSAFE, None),
            ("", (query, DEVICE_COUNT)),
            ("设备清单共 7 条。", None),
        ]
        response = statements[step]
        step += 1
        return response

    return answer


replies.emit_tool_preamble = True

def approve_fallback_if_requested(client, rid, cid, endpoint):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        outcome = data(client.get(f"/api/v1/runs/{rid}"), 200)
        pending = [row for row in outcome["approvals"] if row["status"] == "pending"]
        if pending:
            approval, = pending
            assert approval["tool_name"] == f"mcp__c{cid}__query" and approval["arguments"] == CUSTOMER_SUM
            endpoint.structured_override = {
                "dataset": DATASET, "columns": [{"name": "Custom_Name", "label": "客户", "type": "string"},
                    {"name": "receivable_amount", "label": "剩余应收", "type": "decimal"}],
                "data": [["合成客户", "965.44"]], "page": 1, "rows": 20, "total": 1, "has_more": False,
            }
            data(client.post(f"/api/v1/approvals/{approval['id']}/decision", json={"decision": "allow"}), 200)
            return True
        if outcome["status"] in {"succeeded", "failed", "cancelled", "interrupted"}:
            return False
        time.sleep(.05)
    pytest.fail("follow-up did not finish or request approval")


def member_answer(client, service, conv, rid):
    done = wait_run(client, rid)
    assert done["status"] == "succeeded", (done.get("error_code"), done.get("error"))
    events = service.db.events(rid, 0)
    saved, = [m for m in data(client.get(f"/api/v1/conversations/{conv}/messages"), 200)
              if m["id"] == done["assistant_message_id"]]
    streamed = "".join(e["data"]["text"] for e in events if e["type"] == "message.delta")
    return {"saved": saved["text"], "streamed": streamed,
            "scope_events": [e["data"] for e in events if e["type"] == "business.aging_currency_scope"],
            "guard_rejections": sum(e["type"] == "business.currency_guard" for e in events)}


@pytest.mark.parametrize("model_server", [replies], indirect=True)
@pytest.mark.parametrize("revoke_describe", [False, True], ids=["current-source", "revoked-describe"])
def test_currency_followup_blocks_fallback_without_affecting_unrelated_count(
    tmp_path, monkeypatch, model_server, mcp_server, revoke_describe,
):
    fixture_base, requests = model_server
    settings = image_fixture_settings(tmp_path, os.environ["HARNESS_TEST_NODE"], os.environ["HARNESS_TEST_SOURCE"], fixture_base)
    settings.mcp_hosts = ("127.0.0.1",)
    mcp_server.tools = [{"name": name, "description": "Synthetic ERP read", "inputSchema": {"type": "object"},
                         "annotations": {"readOnlyHint": True}} for name in ("describe", "query")]
    mcp_server.structured_override = metadata(False)
    with TestClient(create_app(settings)) as client:
        service, conv, cid, rule = member_session(client, monkeypatch, mcp_server)
        conversation = conv["id"]
        first = send(client, conversation, METADATA_QUESTION, "aging-first-metadata")["run_id"]
        decide(client, first, f"mcp__c{cid}__describe", {"code": DATASET}, set())
        initial = member_answer(client, service, conversation, first)
        assert "拆分也无法补足币种依据" in initial["saved"]
        native_session = service.require("conversations", conversation)["harness_session_id"]
        assert native_session
        if revoke_describe:
            monkeypatch.setenv("AGING_REMOVE_DESCRIBE", "true")
            data(client.patch(f"/api/v1/assistants/{conv['assistant_id']}", json={"connections": [{
                "connection_id": cid, "allowed_tools": ["query"], "auto_approved_tools": [],
            }]}), 200)

        second = send(client, conversation, FOLLOWUP, "aging-followup-customer")["run_id"]
        approved = approve_fallback_if_requested(client, second, cid, mcp_server)
        followup = member_answer(client, service, conversation, second)
        followup_calls = [call for call in mcp_server.calls if call["arguments"] == CUSTOMER_SUM]
        same_native = service.require("conversations", conversation)["harness_session_id"] == native_session
        if not revoke_describe:
            assert same_native

        third = send(client, conversation, UNRELATED, "unrelated-equipment-count")["run_id"]
        count_body = {"dataset": "equ_device_list",
                      "columns": [{"name": "record_count", "label": "设备数", "type": "integer"}],
                      "data": [[7]], "page": 1, "rows": 20, "total": 1, "has_more": False}
        decide(client, third, f"mcp__c{cid}__query", DEVICE_COUNT, set(),
               prepare=lambda: setattr(mcp_server, "structured_override", count_body))
        unrelated = member_answer(client, service, conversation, third)
        assert "设备清单共 7 条" in unrelated["saved"] and len(requests) == 7
        assert [call["arguments"] for call in mcp_server.calls if call["arguments"] == DEVICE_COUNT] == [DEVICE_COUNT]
        assert not unrelated["guard_rejections"] and all(mcp_server.authenticated)
        proof = {"same_conversation": True, "same_native_session": same_native, "fixed_synthetic_model": True,
                 "describe_permission_removed_after_initial_turn": revoke_describe,
                 "private_rule_revision": rule["revision"], "source": "same loopback ERP",
                 "initial": initial, "followup": followup, "unrelated": unrelated,
                 "followup_requested": FOLLOWUP, "followup_manual_approval_reached": approved,
                 "followup_erp_dispatches": len(followup_calls), "unrelated_erp_dispatches": 1,
                 "unrelated_erp_count": 7, "model_requests": len(requests)}
        proof_name = "revoked-proof.json" if revoke_describe else "followup-proof.json"
        (tmp_path / proof_name).write_text(
            json.dumps(proof, ensure_ascii=False, indent=2) + "\n"
        )
        assert not approved and not followup_calls, "alternative monetary aggregate reached approval and ERP"
        assert "965.44" not in followup["streamed"] + followup["saved"]
        assert "无法" in followup["saved"] and followup["guard_rejections"] == 1
        if revoke_describe:
            assert "来源授权目前无法复核" in followup["saved"]
        scope, = initial["scope_events"]
        assert scope["dataset"] == DATASET and scope["outcome"] == "missing_basis"
        assert scope["describe_tool"] == f"mcp__c{cid}__describe"
        assert not followup["scope_events"] and not unrelated["scope_events"]
