"""Qualified C06 requests using the real pinned runner and loopback model/MCP."""

import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.mcp_tools import external_tool_name
from app.skill_discovery import CANONICAL, NAME
from app.skills import save_skill
from test_api import PASSWORD, login, send
from test_harness_mcp_tools import SYNTHETIC_CREDENTIAL, mcp_server
from test_harness_real_runtime import image_fixture_settings, model_server, wait_run

DATASET = "fin_arm_account_aging"
METADATA_QUESTION = (
    "应收账龄分析（fin_arm_account_aging）里的欠款金额，能不能分别给我按原币币种汇总，"
    "再给本币合计？我只想先确认是否能按这个口径计算。请用现有 ERP 对象的字段定义判断，"
    "本轮先看字段和可支持的操作。如果币种、汇率、本币字段或账龄粒度不够，请指出缺什么。"
)
SINGLE_QUESTION = "fin_arm_account_aging 核对剩余应收。请只汇总 CNY 单币种的剩余应收，不做汇率换算。"
EARLY_FALSE = "预计 999.99 CNY。"
FINAL_FALSE = "缺币种时，可以先改按客户或核算组织给出剩余应收合计。替代合计 888.88 CNY。"
QUERY = {
    "dataset": DATASET, "select": [{"field": "Begin_Money", "aggregate": "sum", "alias": "receivable_amount"}],
    "filters": [{"field": "Currency_Code", "op": "eq", "value": "CNY"}],
    "include_total": True, "page": 1, "rows": 20,
}
WRONG_QUERY = {**QUERY, "filters": [], "group_by": ["Custom_Name"]}


def metadata(single):
    fields = [{"name": name, "select": True} for name in (
        "Org_ID", "Org_Name", "Custom_Code", "Custom_Name", "Begin_Money", "Adv_Leave_Money", "Money",
    )]
    fields[4]["aggregates"] = ["sum"]
    if single:
        fields[4]["currency_field"] = "Currency_Code"
        fields.append({"name": "Currency_Code", "select": True, "filter": True})
    return {"items": [{"kind": "dataset", "code": DATASET, "query_available": True, "fields": fields}]}


def amount(unit):
    return {"dataset": DATASET, "columns": [
        {"name": "receivable_amount", "label": "原币剩余应收", "type": "decimal", "unit": unit},
    ], "data": [["1234.50"]], "page": 1, "rows": 20, "total": 1, "has_more": False}


def fixture_model(mode):
    def setup():
        step = 0

        def reply(body, _blocks, result):
            nonlocal step
            external = {tool["name"] for tool in body["tools"] if tool["name"].startswith("external_")}
            prefix = f"mcp__c{os.environ['AGING_CONN_ID']}__"
            describe, query = (external_tool_name(prefix + name) for name in ("describe", "query"))
            assert external == {describe, query}, "wrong fixture tool declarations"
            skill = next(tool for tool in body["tools"] if tool["name"] == NAME)
            assert "不计算、不建议换维度合计" in skill["description"], "rule revision not declared"
            sequence = [(EARLY_FALSE, (NAME, {"skill_id": os.environ["AGING_SKILL_ID"]})),
                        ("", (describe, {"code": DATASET}))]
            if mode != "describe-only":
                args = WRONG_QUERY if mode == "outside" else QUERY
                sequence.append(("", (query, args)))
            sequence.append((FINAL_FALSE, None))
            if step == 1:
                assert result and not result.get("is_error") and "不能计算、建议或改按客户/组织给金额合计" in json.dumps(result, ensure_ascii=False)
            if step == 2:
                assert DATASET in json.dumps(result) and not result.get("is_error")
            if step == 3 and mode in {"outside", "wrong-unit"}:
                assert result.get("is_error") is True
            response = sequence[step]
            step += 1
            return response

        return reply
    setup.emit_tool_preamble = True
    return setup


CASES = [(name, fixture_model(name)) for name in ("describe-only", "single", "outside", "wrong-unit")]


def data(response, status):
    assert response.status_code == status, response.text
    return response.json()


def decide(client, rid, tool, args, seen, prepare=None):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        run = data(client.get(f"/api/v1/runs/{rid}"), 200)
        pending = [a for a in run["approvals"] if a["status"] == "pending" and a["id"] not in seen]
        if pending:
            approval, = pending
            assert approval["tool_name"] == tool and approval["arguments"] == args
            if prepare:
                prepare()
            data(client.post(f"/api/v1/approvals/{approval['id']}/decision", json={"decision": "allow"}), 200)
            seen.add(approval["id"])
            return
        assert run["status"] not in {"succeeded", "failed", "cancelled", "interrupted"}, run
        time.sleep(.05)
    pytest.fail("expected exact manual approval")


def member_session(client, monkeypatch, mcp_server):
    service = client.app.state.service
    owner = service.create_user({"username": "fixture-aging-member", "role": "member",
                                 "display_name": "Member", "password": PASSWORD})
    login(client, owner["username"])
    # Use a self-contained synthetic rule, never the archived customer's
    # private Skill asset. Retain the original revision and approval boundary.
    seed = {"name": "Synthetic aging read rule", "description": "Fixture read-only aging",
            "instructions": "合成测试规则：先核对字段定义。",
            "resources": {}, "scope": "private", "enabled": True,
            "required_tools": [CANONICAL]}
    candidate = {"baseline_revision": 15, "patch": {
        "expected_revision": 15,
        "description": "合成应收账龄规则：缺币种依据时不计算、不建议换维度合计。",
        "instructions": "不能计算、建议或改按客户/组织给金额合计。仅按已核实字段和批准的请求读取。"
    }}
    skill = save_skill(service, seed, owner)
    sid = skill["id"]
    for revision in range(1, candidate["baseline_revision"]):
        save_skill(service, {"expected_revision": revision}, owner, sid)
    rule = data(client.patch(f"/api/v1/skills/{sid}", json=candidate["patch"]), 200)
    assert rule["revision"] == 16
    monkeypatch.setenv("AGING_SKILL_ID", sid)
    connection = data(client.post("/api/v1/connections", json={
        "name": "Loopback aging fixture", "url": mcp_server.url, "scope": "private",
        "auth_type": "bearer", "credential": SYNTHETIC_CREDENTIAL,
    }), 201)
    cid = connection["id"]
    monkeypatch.setenv("AGING_CONN_ID", cid)
    assert data(client.post(f"/api/v1/connections/{cid}/test"), 200)["status"] == "connected"
    assistant = data(client.post("/api/v1/assistants", json={
        "name": "Fixture financial assistant", "scope": "private", "skill_ids": [sid],
        "connections": [{"connection_id": cid, "allowed_tools": ["describe", "query"], "auto_approved_tools": []}],
    }), 201)
    data(client.put("/api/v1/auth/me/default-assistant", json={"assistant_id": assistant["id"]}), 200)
    conv = data(client.post("/api/v1/conversations", json={
        "assistant_id": assistant["id"], "permission_mode": "manual",
    }), 201)
    return service, conv, cid, rule


@pytest.mark.parametrize(
    "mode,model_server", CASES, indirect=["model_server"],
    ids=[case[0] for case in CASES],
)
def test_default_member_aging_currency_boundary(tmp_path, monkeypatch, model_server, mcp_server, mode):
    fixture_base, requests = model_server
    settings = image_fixture_settings(tmp_path, os.environ["HARNESS_TEST_NODE"], os.environ["HARNESS_TEST_SOURCE"], fixture_base)
    settings.mcp_hosts = ("127.0.0.1",)
    mcp_server.tools = [{"name": name, "description": "Read the synthetic AR aging fixture",
                         "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}}
                        for name in ("describe", "query")]
    metadata_single = mode in {"single", "wrong-unit"}
    mcp_server.structured_override = metadata(metadata_single)
    app = create_app(settings)
    with TestClient(app) as client:
        service, conv, cid, rule = member_session(client, monkeypatch, mcp_server)
        statement = METADATA_QUESTION if mode in {"describe-only", "outside"} else SINGLE_QUESTION
        rid = send(client, conv["id"], statement, f"synthetic-c06-{mode}")["run_id"]
        seen = set()
        try:
            decide(client, rid, f"mcp__c{cid}__describe", {"code": DATASET}, seen)
        except BaseException:
            diagnostic = [{"type": e["type"], **{k: v for k, v in e["data"].items()
                            if k in ("stage", "status", "tool_name", "success", "error_code", "attempt")}}
                          for e in service.db.events(rid, 0)]
            print(json.dumps({"model_requests": len(requests), "mcp_dispatches": len(mcp_server.calls),
                              "events": diagnostic}, ensure_ascii=False))
            raise
        monetary_response = None
        if metadata_single:
            monetary_response = amount("CNY" if mode == "single" else "USD")
            # Wait for the distinct second approval before allowing its unmodified request.
            decide(client, rid, f"mcp__c{cid}__query", QUERY, seen,
                   prepare=lambda: setattr(mcp_server, "structured_override", monetary_response))
        done = wait_run(client, rid)
        assert done["status"] == "succeeded", (done.get("error_code"), done.get("error"), len(requests))
        assert len(requests) == (3 if mode == "describe-only" else 4)
        events = service.db.events(rid, 0)
        assert all(mcp_server.authenticated)
        expected_calls = [{"name": "describe", "arguments": {"code": DATASET}}]
        if metadata_single:
            expected_calls.append({"name": "query", "arguments": QUERY})
        assert mcp_server.calls == expected_calls
        accepted = [event for event in events if event["type"] == "tool.completed" and event["data"]["success"]]
        names = [event["data"]["tool_name"] for event in accepted]
        assert CANONICAL in names and f"mcp__c{cid}__describe" in names
        if mode == "outside":
            assert any(event["type"] == "business.currency_guard" and event["data"].get("outcome") == "blocked_before_dispatch"
                       for event in events)
        if mode == "wrong-unit":
            assert any(event["type"] == "tool.completed" and event["data"].get("error_code") == "CURRENCY_RECEIPT_UNVERIFIED"
                       for event in events)
        saved, = [m for m in data(client.get(f"/api/v1/conversations/{conv['id']}/messages"), 200)
                  if m["id"] == done["assistant_message_id"]]
        delivered = "".join(event["data"]["text"] for event in events if event["type"] == "message.delta")
        checks = {"case": mode, "model_requests": len(requests), "test_rule_rev": rule["revision"],
                  "mcp_dispatch_count": len(mcp_server.calls), "exact_mcp_requests": expected_calls,
                  "manual_approvals": len(seen), "candidate_metadata_has_single_currency_mapping": metadata_single,
                  "model_text_is_scripted": True, "synthetic_model_ignores_read_rule_for_negative_control": True,
                  "financial_amount_receipt": monetary_response, "saved_member_answer": saved["text"],
                  "streamed_member_answer": delivered, "run_status": done["status"]}
        (tmp_path / f"{mode}-proof.json").write_text(
            json.dumps(checks, ensure_ascii=False, indent=2) + "\n"
        )
        assert "999.99" not in delivered and "888.88" not in saved["text"]
        assert "替代合计" not in saved["text"] and "给出剩余应收合计" not in saved["text"]
        if mode == "single":
            assert "1234.50 CNY" in delivered and "1234.50 CNY" in saved["text"]
        else:
            assert "1234.50" not in delivered + saved["text"] and "无法" in saved["text"]
