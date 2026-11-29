"""HW-037g synthetic verification of the private business run client.

Only the local FastAPI app, the existing synthetic Huawi account bundle and an
injected synthetic runtime are used. No provider, MCP server, customer account,
credential, browser or external endpoint is contacted. Assertions cover the
exact member/config gate, manual permission mode, one-time submission, duplicate
prevention, bounded awaiting-approval observation, run scoping and redaction.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import stat
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from test_api import PASSWORD, client, configured, login, poll  # noqa: F401
from test_huawi_account_bundle import private_bundle

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "private_business_run_verification",
    ROOT / "scripts" / "verify_private_business_run.py",
)
v = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(v)

SENSITIVE_ROW = "SENSITIVE-ROW-VALUE-do-not-report"
SENSITIVE_ANSWER = "SENSITIVE-ANSWER-do-not-report"
SENSITIVE_LABEL = "SENSITIVE-LABEL-do-not-report"
APPROVAL_QUESTION = "合成后端验收：等待人工审批的只读问题"

COUNT_RECEIPT = {
    "dataset": "synthetic_table",
    "receipt_kind": "tool_reported_count_cells",
    "returned_aggregate_rows": 1,
    "page_size": 20,
    "scope_verified": False,
    "counts": [
        {"alias": "cnt", "field": "*", "aggregate": "count", "value": 17},
    ],
    # These must never survive the strict projection.
    "label": SENSITIVE_LABEL,
    "rows": [{"cnt": SENSITIVE_ROW}],
}


class VerificationRuntime:
    """Deterministic runtime injected only by these tests."""

    hold_approval = False
    release = True

    def __init__(self, service, conversation_id, config, approve, emit):
        self.service = service
        self.conversation_id = conversation_id
        self.emit = emit
        self.stopped = asyncio.Event()

    async def connect(self):
        pass

    async def execute(self, run, message):
        if type(self).hold_approval and message["text"] == APPROVAL_QUESTION:
            # Mirror the real runtime's durable waiting state; never approve.
            self.service.db.execute(
                "UPDATE runs SET status='awaiting_approval' WHERE id=?", (run["id"],)
            )
            await self.emit(
                "approval.required",
                {
                    "approval_id": "synthetic-approval",
                    "run_id": run["id"],
                    "tool_name": "mcp__synthetic__query",
                    "status": "pending",
                    "arguments": {"dataset": "synthetic_table"},
                    "expires_at": "2099-01-01T00:00:00+00:00",
                },
            )
            while not type(self).release:
                await asyncio.sleep(0.01)
            return
        await self.emit(
            "tool.completed",
            {
                "tool_call_id": "synthetic-call",
                "tool_name": "mcp__synthetic__query",
                "success": True,
                "source_ids": ["sensitive-source-id"],
                "count_receipt": dict(COUNT_RECEIPT),
                "business_result": {
                    "title": SENSITIVE_LABEL,
                    "columns": [{"key": "cnt", "label": SENSITIVE_LABEL, "type": "number"}],
                    "rows": [{"cnt": SENSITIVE_ROW}],
                    "warnings": [],
                },
                "result_facts": {"total_rows": "unknown"},
            },
        )
        await self.emit(
            "message.delta",
            {"message_id": run["assistant_message_id"], "text": SENSITIVE_ANSWER},
        )
        await self.emit(
            "usage.updated",
            {
                "input_tokens": 1,
                "output_tokens": 1,
                "estimated_cost_usd": None,
                "currency": "USD",
            },
        )

    async def interrupt(self):
        self.stopped.set()

    async def close(self):
        pass


@pytest.fixture
def run_client(configured):
    VerificationRuntime.hold_approval = False
    VerificationRuntime.release = True
    app = create_app(configured, runtime_factory=VerificationRuntime)
    with TestClient(app) as client:
        app.state.service.create_user(
            {
                "username": "admin",
                "display_name": "管理员",
                "password": PASSWORD,
                "role": "admin",
            }
        )
        login(client)
        try:
            yield client
        finally:
            VerificationRuntime.release = True
            VerificationRuntime.hold_approval = False


class RecordingClient:
    """Record request paths/bodies while delegating to the real TestClient."""

    def __init__(self, client):
        self.client = client
        self.calls = []

    def request(self, method, path, **kwargs):
        self.calls.append(
            {"method": method, "path": path, "json": kwargs.get("json")}
        )
        return self.client.request(method, path, **kwargs)

    def paths(self):
        return [call["path"] for call in self.calls]


def plan_for(bundle):
    assistant, connection, skill = (
        bundle["assistant"],
        bundle["connection"],
        bundle["skill"],
    )
    return {
        "username": bundle["owner"]["username"],
        "assistant_id": assistant["id"],
        "assistant_base_revision": assistant["revision"],
        "assistant_base_sha256": v.digest(assistant["instructions"]),
        "connection_id": connection["id"],
        "connection_revision": connection["revision"],
        "existing_skill_ids": assistant["skill_ids"],
        "skills": [
            {
                "name": skill["name"],
                "id": skill["id"],
                "body_sha256": v.digest(skill["instructions"]),
                "default": True,
            }
        ],
    }


def applied_plan(client):
    bundle = private_bundle(client, with_skill=True)
    plan = plan_for(bundle)
    result = v.apply_bundle(client, plan, apply=True)
    assert result["status"] == "applied", result
    return bundle, plan


def model_pair(client):
    defaults = client.app.state.service.catalog.defaults
    return defaults["default_model_id"], defaults["default_reasoning_level"]


def create_conversation(client, plan, model_id, reasoning_level, title="HW-037g synthetic"):
    response = client.post(
        "/api/v1/conversations",
        json={
            "assistant_id": plan["assistant_id"],
            "title": title,
            "model_id": model_id,
            "reasoning_level": reasoning_level,
            "auto_model_routing": False,
            "permission_mode": "manual",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def submit(client, conversation_id, text, request_id, model_id, reasoning_level):
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={
            "client_request_id": request_id,
            "text": text,
            "file_ids": [],
            "skill_ids": [],
            "model_id": model_id,
            "reasoning_level": reasoning_level,
            "auto_route": False,
        },
    )
    assert response.status_code == 202, response.text
    return response.json()["run_id"]


# ---------------------------------------------------------------------------
# Configuration gate
# ---------------------------------------------------------------------------

def test_verify_config_requires_already_applied_and_verifies_hashes(client):
    bundle = private_bundle(client, with_skill=True)
    plan = plan_for(bundle)
    path = f"/api/v1/assistants/{plan['assistant_id']}"
    before = client.get(path).json()

    with pytest.raises(v.VerificationError, match="already applied"):
        v.verify_config(client, plan)
    # The failed verification is read-only.
    assert client.get(path).json() == before

    applied = v.apply_bundle(client, plan, apply=True)
    assert applied["status"] == "applied"
    result = v.verify_config(client, plan)

    assert result["status"] == "verified"
    assert result["migration_status"] == "already_applied"
    assert result["manual_only"] is True
    assert result["allowed_tools"] == ["describe", "query"]
    assert result["auto_approved_tools"] == []
    assert result["assistant_revision"] == applied["assistant_revision"]
    assert result["connection_revision"] == plan["connection_revision"]
    assert result["assistant_base_sha256"] == plan["assistant_base_sha256"]
    assert result["instructions_sha256"] == v.digest(client.get(path).json()["instructions"])
    assert len(result["config_sha256"]) == 64
    assert result["member_username"] == plan["username"]


def test_verify_config_rejects_widened_or_auto_approved_tools(client):
    bundle = private_bundle(client, with_skill=True)
    plan = plan_for(bundle)
    response = client.patch(
        f"/api/v1/assistants/{plan['assistant_id']}",
        json={
            "connections": [
                {
                    "connection_id": plan["connection_id"],
                    "allowed_tools": ["describe", "query", "call"],
                    "auto_approved_tools": ["describe"],
                }
            ]
        },
    )
    assert response.status_code == 200, response.text
    with pytest.raises(v.VerificationError, match="not manual read-only"):
        v.verify_config(client, plan)


def test_verify_config_rejects_admin_or_other_member(client):
    _bundle, plan = applied_plan(client)
    login(client, "admin")
    with pytest.raises(v.VerificationError, match="exact intended member"):
        v.verify_config(client, plan)


# ---------------------------------------------------------------------------
# New run: explicit authorization, exact contract, one submission
# ---------------------------------------------------------------------------

def test_new_run_requires_explicit_start_and_confirmation(run_client, tmp_path):
    _bundle, plan = applied_plan(run_client)
    model_id, reasoning_level = model_pair(run_client)
    recorder = RecordingClient(run_client)
    question = "合成后端验收问题：只读统计，不导出任何行。"

    for index, (start, confirm) in enumerate(
        ((False, True), (True, False), (False, False))
    ):
        with pytest.raises(v.VerificationError, match="explicit start"):
            v.verify_new_run(
                recorder,
                plan,
                question=question,
                model_id=model_id,
                reasoning_level=reasoning_level,
                receipt_path=tmp_path / f"refused-{index}.json",
                start=start,
                operator_confirmed=confirm,
            )
    assert recorder.calls == []


def test_new_run_exact_contract_single_submission_and_redaction(run_client, tmp_path):
    _bundle, plan = applied_plan(run_client)
    model_id, reasoning_level = model_pair(run_client)
    question = "合成后端验收问题：请只读统计合成表记录数，不导出任何行。"
    recorder = RecordingClient(run_client)
    receipt_path = tmp_path / "hw037g-run-receipt.json"

    report = v.verify_new_run(
        recorder,
        plan,
        question=question,
        model_id=model_id,
        reasoning_level=reasoning_level,
        receipt_path=receipt_path,
        start=True,
        operator_confirmed=True,
        poll_seconds=10,
        poll_interval=0.02,
    )

    assert report["schema"] == v.SCHEMA
    assert report["mode"] == "new_run"
    assert report["status"] == "succeeded"
    assert report["run"]["status"] == "succeeded"
    assert report["conversation"]["permission_mode"] == "manual"
    assert report["conversation"]["auto_model_routing"] is False
    assert report["verification"]["member"] == "verified"
    assert report["verification"]["private_assistant_connection"] == "verified"
    assert report["verification"]["migration_config_hashes"] == "verified"
    assert report["verification"]["manual_tool_scope"] == "verified"
    assert report["verification"]["run_ownership"] == "verified"
    assert report["verification"]["manual_at_run_time"] == "verified_at_submit"
    assert report["verification"]["model_answer"] == "present"
    assert report["verification"]["business_evidence"] == "structure_verified"
    assert report["evidence"]["aggregation_receipt_count"] == 1
    receipt = report["evidence"]["aggregation_receipts"][0]
    assert receipt == {
        "dataset": "synthetic_table",
        "receipt_kind": "tool_reported_count_cells",
        "returned_aggregate_rows": 1,
        "page_size": 20,
        "scope_verified": False,
        "counts": [{"alias": "cnt", "aggregate": "count", "value": 17}],
    }
    assert report["request"]["question_sha256"] == v.digest(question)
    assert report["request"]["empty_explicit_skills"] is True
    assert report["request"]["auto_route"] is False
    assert report["customer_parity"] == "not_asserted"
    assert report["verification"]["customer_parity"] == "not_asserted"

    rendered = json.dumps(report, ensure_ascii=False)
    for forbidden in (
        question,
        SENSITIVE_ROW,
        SENSITIVE_ANSWER,
        SENSITIVE_LABEL,
        "sensitive-source-id",
        PASSWORD,
    ):
        assert forbidden not in rendered

    conversation_posts = [
        call
        for call in recorder.calls
        if call["method"] == "POST" and call["path"] == "/api/v1/conversations"
    ]
    message_posts = [
        call
        for call in recorder.calls
        if call["method"] == "POST" and call["path"].endswith("/messages")
    ]
    assert len(conversation_posts) == 1
    assert len(message_posts) == 1

    message_payload = message_posts[0]["json"]
    assert message_payload["text"] == question
    assert message_payload["skill_ids"] == []
    assert message_payload["file_ids"] == []
    assert message_payload["auto_route"] is False
    assert message_payload["model_id"] == model_id
    assert message_payload["reasoning_level"] == reasoning_level
    assert message_payload["client_request_id"] == report["request"]["client_request_id"]
    assert v.CLIENT_REQUEST_ID.fullmatch(message_payload["client_request_id"])

    conversation_payload = conversation_posts[0]["json"]
    assert conversation_payload["assistant_id"] == plan["assistant_id"]
    assert conversation_payload["auto_model_routing"] is False
    assert conversation_payload["permission_mode"] == "manual"
    assert conversation_payload["model_id"] == model_id
    assert conversation_payload["reasoning_level"] == reasoning_level

    # No approval decision, cancel, steering or other mutating endpoint.
    assert not any("/approvals" in path for path in recorder.paths())
    assert not any(
        path.endswith("/cancel") or "/steering" in path for path in recorder.paths()
    )

    assert stat.S_IMODE(os.stat(receipt_path).st_mode) == 0o600
    receipt_text = receipt_path.read_text(encoding="utf-8")
    saved = json.loads(receipt_text)
    assert saved["run"]["id"] == report["run"]["id"]
    assert saved["conversation"]["id"] == report["conversation"]["id"]
    assert saved["request"]["client_request_id"] == message_payload["client_request_id"]
    for forbidden in (
        question,
        SENSITIVE_ROW,
        SENSITIVE_ANSWER,
        SENSITIVE_LABEL,
        "sensitive-source-id",
        PASSWORD,
    ):
        assert forbidden not in receipt_text


def test_new_run_stops_at_awaiting_approval_without_approving(run_client, tmp_path):
    VerificationRuntime.hold_approval = True
    VerificationRuntime.release = False
    run_id = None
    try:
        _bundle, plan = applied_plan(run_client)
        model_id, reasoning_level = model_pair(run_client)
        recorder = RecordingClient(run_client)
        report = v.verify_new_run(
            recorder,
            plan,
            question=APPROVAL_QUESTION,
            model_id=model_id,
            reasoning_level=reasoning_level,
            receipt_path=tmp_path / "hw037g-awaiting.json",
            start=True,
            operator_confirmed=True,
            poll_seconds=10,
            poll_interval=0.02,
        )
        run_id = report["run"]["id"]
        assert report["status"] == "awaiting_approval"
        assert report["run"]["status"] == "awaiting_approval"
        assert report["evidence"]["approval_required_count"] == 1
        assert report["evidence"]["approval_resolved_count"] == 0
        assert report["evidence"]["manual_gate_observed"] is True
        assert "manual approval" in report["next_step"].lower()
        assert not any("/approvals" in path for path in recorder.paths())
        assert not any(path.endswith("/decision") for path in recorder.paths())
        assert not any(path.endswith("/cancel") for path in recorder.paths())
    finally:
        VerificationRuntime.release = True
        VerificationRuntime.hold_approval = False
        if run_id is not None:
            # Let the synthetic runtime return; the client never did this.
            completed = poll(run_client, run_id)
            assert completed["status"] in v.TERMINAL


# ---------------------------------------------------------------------------
# Existing run: read-only, exact run/conversation scoping
# ---------------------------------------------------------------------------

def test_existing_run_read_is_scoped_to_the_supplied_run(run_client):
    _bundle, plan = applied_plan(run_client)
    model_id, reasoning_level = model_pair(run_client)
    conversation_id = create_conversation(run_client, plan, model_id, reasoning_level)
    first_question = "合成只读问题一：统计记录数。"
    second_question = "合成只读问题二：统计记录数。"
    first_run = submit(
        run_client, conversation_id, first_question, "hw037g-existing-0001",
        model_id, reasoning_level,
    )
    poll(run_client, first_run)
    second_run = submit(
        run_client, conversation_id, second_question, "hw037g-existing-0002",
        model_id, reasoning_level,
    )
    poll(run_client, second_run)
    assert first_run != second_run

    recorder = RecordingClient(run_client)
    report = v.verify_existing_run(
        recorder,
        plan,
        conversation_id=conversation_id,
        run_id=first_run,
        expected_question=first_question,
        model_id=model_id,
        reasoning_level=reasoning_level,
        poll_seconds=10,
        poll_interval=0.02,
    )

    assert report["mode"] == "existing_run"
    assert report["status"] == "succeeded"
    assert report["run"]["id"] == first_run
    assert report["run"]["conversation_id"] == conversation_id
    assert report["conversation"]["assistant_id"] == plan["assistant_id"]
    assert report["verification"]["run_ownership"] == "verified"
    assert report["verification"]["manual_at_run_time"] == "not_exposed_by_api"
    assert report["evidence"]["aggregation_receipt_count"] == 1
    assert report["evidence"]["aggregation_receipts"][0]["counts"] == [
        {"alias": "cnt", "aggregate": "count", "value": 17}
    ]
    assert report["request"]["question_sha256"] == v.digest(first_question)

    paths = recorder.paths()
    assert not any(second_run in path for path in paths)
    assert not any(path.endswith("/messages") for path in paths)
    assert any(f"/api/v1/runs/{first_run}" in path for path in paths)
    assert not any("/approvals" in path for path in paths)
    assert second_question not in json.dumps(report, ensure_ascii=False)
    assert SENSITIVE_ANSWER not in json.dumps(report, ensure_ascii=False)


def test_existing_run_rejects_foreign_conversation_and_wrong_model(run_client):
    _bundle, plan = applied_plan(run_client)
    model_id, reasoning_level = model_pair(run_client)
    first = create_conversation(run_client, plan, model_id, reasoning_level, "first")
    second = create_conversation(run_client, plan, model_id, reasoning_level, "second")
    run_id = submit(
        run_client, first, "合成只读问题：统计。", "hw037g-foreign-0001",
        model_id, reasoning_level,
    )
    poll(run_client, run_id)

    with pytest.raises(v.VerificationError, match="does not belong"):
        v.verify_existing_run(
            run_client, plan, conversation_id=second, run_id=run_id, poll_seconds=0
        )
    with pytest.raises(v.VerificationError, match="model"):
        v.verify_existing_run(
            run_client,
            plan,
            conversation_id=first,
            run_id=run_id,
            model_id="not-the-fixed-model",
            reasoning_level=reasoning_level,
            poll_seconds=0,
        )


def test_existing_run_fails_closed_if_conversation_not_manual(run_client):
    _bundle, plan = applied_plan(run_client)
    model_id, reasoning_level = model_pair(run_client)
    conversation_id = create_conversation(run_client, plan, model_id, reasoning_level)
    run_id = submit(
        run_client, conversation_id, "合成只读问题：统计。", "hw037g-mode-0001",
        model_id, reasoning_level,
    )
    poll(run_client, run_id)
    service = run_client.app.state.service
    service.db.execute(
        "UPDATE conversations SET permission_mode='auto' WHERE id=?", (conversation_id,)
    )
    with pytest.raises(v.VerificationError, match="manual permission mode"):
        v.verify_existing_run(
            run_client, plan, conversation_id=conversation_id, run_id=run_id,
            poll_seconds=0,
        )


# ---------------------------------------------------------------------------
# Deterministic transport and projection boundaries
# ---------------------------------------------------------------------------

def test_uncertain_post_is_not_retried_on_http_error():
    calls = []

    def unavailable(request):
        calls.append(str(request.url))
        return httpx.Response(503, json={"error": {"code": "UNAVAILABLE"}})

    with httpx.Client(
        base_url="https://example.invalid/project/kaiwu/",
        transport=httpx.MockTransport(unavailable),
    ) as client:
        with pytest.raises(v.MigrationError, match="no automatic retry"):
            v.request(
                client,
                "POST",
                "api/v1/conversations/synthetic/messages",
                expected=202,
                payload={"client_request_id": "synthetic"},
            )
    assert calls == [
        "https://example.invalid/project/kaiwu/api/v1/conversations/synthetic/messages"
    ]


def test_transport_error_is_not_retried():
    calls = []

    def broken(request):
        calls.append(str(request.url))
        raise httpx.ConnectError("synthetic transport failure", request=request)

    with httpx.Client(
        base_url="https://example.invalid/project/kaiwu/",
        transport=httpx.MockTransport(broken),
    ) as client:
        with pytest.raises(v.MigrationError, match="transport error"):
            v.request(
                client,
                "POST",
                "api/v1/conversations/synthetic/messages",
                expected=202,
                payload={"client_request_id": "synthetic"},
            )
    assert len(calls) == 1


def test_relative_route_preserves_the_https_subpath():
    calls = []

    def ok(request):
        calls.append(str(request.url))
        return httpx.Response(200, json={"ok": True})

    with httpx.Client(
        base_url="https://example.invalid/project/kaiwu/",
        transport=httpx.MockTransport(ok),
    ) as client:
        assert v.request(client, "GET", "api/v1/auth/me") == {"ok": True}
    assert calls == ["https://example.invalid/project/kaiwu/api/v1/auth/me"]


def test_client_request_ids_are_unique_and_scoped():
    values = {v.new_client_request_id() for _ in range(500)}
    assert len(values) == 500
    assert all(v.CLIENT_REQUEST_ID.fullmatch(value) for value in values)


def test_sanitize_count_receipt_drops_rows_labels_and_unsafe_cells():
    receipt = {
        "dataset": "synthetic_table",
        "receipt_kind": "tool_reported_count_cells",
        "returned_aggregate_rows": 1,
        "page_size": 20,
        "scope_verified": False,
        "counts": [
            {"alias": "cnt", "field": "*", "aggregate": "count", "value": 17,
             "label": SENSITIVE_LABEL},
            {"alias": "bad alias", "aggregate": "count", "value": 3},
            {"alias": "negative", "aggregate": "count", "value": -1},
            {"alias": "fractional", "aggregate": "count", "value": 1.5},
        ],
        "rows": [{"cnt": SENSITIVE_ROW}],
        "label": SENSITIVE_LABEL,
        "request_id": "sensitive-request-id",
    }
    safe = v.sanitize_count_receipt(receipt)
    assert safe == {
        "dataset": "synthetic_table",
        "receipt_kind": "tool_reported_count_cells",
        "returned_aggregate_rows": 1,
        "page_size": 20,
        "scope_verified": False,
        "counts": [{"alias": "cnt", "aggregate": "count", "value": 17}],
    }
    assert "SENSITIVE" not in json.dumps(safe)
    assert "sensitive-request-id" not in json.dumps(safe)


def test_trace_projection_ignores_subagents_and_business_rows():
    trace = {
        "run": {"id": "run-1", "conversation_id": "conv-1"},
        "events": [
            {
                "type": "tool.completed",
                "data": {
                    "success": True,
                    "count_receipt": dict(COUNT_RECEIPT),
                    "business_result": {"rows": [{"cnt": SENSITIVE_ROW}]},
                    "source_ids": ["sensitive-source-id"],
                },
            },
            {
                "type": "tool.completed",
                "data": {
                    "success": True,
                    "subagent_child_id": "child-1",
                    "count_receipt": {
                        **COUNT_RECEIPT,
                        "counts": [
                            {"alias": "cnt", "aggregate": "count", "value": 99}
                        ],
                    },
                },
            },
            {"type": "approval.required", "data": {"approval_id": "synthetic"}},
            {"type": "approval.resolved", "data": {"approval_id": "synthetic"}},
        ],
    }
    evidence = v.evidence_from_trace(
        trace, run_id="run-1", conversation_id="conv-1"
    )
    assert evidence["tool_completed_count"] == 1
    assert evidence["tool_success_count"] == 1
    assert evidence["approval_required_count"] == 1
    assert evidence["approval_resolved_count"] == 1
    assert evidence["manual_gate_observed"] is True
    assert evidence["aggregation_receipt_count"] == 1
    assert evidence["aggregation_receipts"][0]["counts"] == [
        {"alias": "cnt", "aggregate": "count", "value": 17}
    ]
    rendered = json.dumps(evidence, ensure_ascii=False)
    assert SENSITIVE_ROW not in rendered
    assert SENSITIVE_LABEL not in rendered
    assert "sensitive-source-id" not in rendered


def test_trace_projection_rejects_a_foreign_run():
    trace = {"run": {"id": "other-run", "conversation_id": "conv-1"}, "events": []}
    with pytest.raises(v.VerificationError, match="different run"):
        v.evidence_from_trace(trace, run_id="run-1", conversation_id="conv-1")
    with pytest.raises(v.VerificationError, match="different conversation"):
        v.evidence_from_trace(
            {"run": {"id": "run-1", "conversation_id": "other-conv"}, "events": []},
            run_id="run-1",
            conversation_id="conv-1",
        )


def test_failed_or_incomplete_count_receipts_do_not_become_evidence():
    trace = {"run": {"id": "run-1", "conversation_id": "conv-1"}, "events": [
        {"type": "tool.completed", "data": {"success": False, "count_receipt": COUNT_RECEIPT}},
        {"type": "tool.completed", "data": {"success": True, "count_receipt": {"dataset": "synthetic"}}},
    ]}
    evidence = v.evidence_from_trace(trace, run_id="run-1", conversation_id="conv-1")
    assert evidence["aggregation_receipt_count"] == 0

def test_trace_message_scope_rejects_other_turn():
    trace = {"messages": [{"run_id": "run-other", "conversation_id": "conv-1", "role": "user", "text": "synthetic"}]}
    with pytest.raises(v.VerificationError, match="not scoped"):
        v._answer_evidence(trace, "conv-1", "run-1", None)
