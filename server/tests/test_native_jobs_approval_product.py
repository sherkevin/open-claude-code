"""P2-003ah: actual approval request, real vote/decision API, non-executing start.

Every happy-path approval in this file is created by
``POST /native-jobs/approval-request`` and resolved through the real
``POST /api/v1/approvals/{id}/decision`` route.  Approval rows are never seeded
as proof of the end-to-end path.  Two explicit counterexamples seed approvals
directly to prove the legacy/alternate path is refused when the actual
approval-request seam is enabled.

The injected ``FakeRuntime`` is never connected: these routes never execute a
job, PTY, shell, process, tool or model request.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import native_jobs_approval_request as approval_request
from app import native_jobs_start_admission as start
from app.config import Settings
from app.db import dump, now
from app.main import create_app
from app.native_jobs_deployment_mode import (
    MigrationApproval, NativeJobsDeploymentMode, initialize_schema as initialize_mode_schema,
)
from test_api import PASSWORD, FakeRuntime, login

SESSION = "workspace-" + "j" * 32
KIND = "bash"
LABEL = "echo hello"
RUN = "run-approval-product-0001"
RUN2 = "run-approval-product-0002"
REQUEST = "approval-request-0001"
REQUEST2 = "approval-request-0002"
START_REQUEST = "start-request-0001"
START_REQUEST2 = "start-request-0002"
RUN_LEDGER = "ledger-approval-1"


def _settings(tmp_path, *, start_enabled: bool = True,
              approval_enabled: bool = True, mode: str = "durable",
              trial: bool = False) -> Settings:
    return Settings(
        data_dir=tmp_path, provider_settings="",
        origins=("http://testserver",),
        mcp_hosts=("localhost", "127.0.0.1"),
        idle_seconds=60, approval_seconds=30,
        runtime_type="harness",
        deployment_mode="trial" if trial else "normal",
        native_jobs_deployment_mode=mode,
        harness_native_jobs_start_admission_enabled=start_enabled,
        harness_native_jobs_approval_request_enabled=approval_enabled,
    )


def _bootstrap(service) -> None:
    initialize_mode_schema(service.db)
    store = NativeJobsDeploymentMode(service.db, enabled=True)
    store.bootstrap_legacy(MigrationApproval(
        operator="operator", evidence="ticket",
        legacy_runtime_creation_fenced=True, durable_writer_creation_fenced=True))
    store.migrate_to_durable(MigrationApproval(
        operator="operator", evidence="ticket", expected_revision=1,
        legacy_runtime_creation_fenced=True, durable_writer_creation_fenced=True))
    start.initialize_schema(service.db)
    approval_request.initialize_schema(service.db)


def _arguments(kind: str = KIND, label: str = LABEL) -> str:
    return json.dumps({"kind": kind, "label": label}, ensure_ascii=False,
                      sort_keys=True, separators=(",", ":"))


def _request_body(**overrides) -> dict:
    body = {
        "harness_session_id": SESSION,
        "client_request_id": REQUEST,
        "run_id": RUN,
        "kind": KIND,
        "label": LABEL,
        "confirm": True,
    }
    body.update(overrides)
    return body


def _start_body(approval_id: str, **overrides) -> dict:
    body = {
        "harness_session_id": SESSION,
        "client_request_id": START_REQUEST,
        "approval_id": approval_id,
        "run_id": RUN,
        "kind": KIND,
        "label": LABEL,
        "confirm": True,
    }
    body.update(overrides)
    return body


def _approval_path(cid: str, suffix: str = "") -> str:
    return f"/api/v1/conversations/{cid}/native-jobs/approval-request{suffix}"


def _start_path(cid: str, suffix: str = "") -> str:
    return f"/api/v1/conversations/{cid}/native-jobs/start{suffix}"


def _error(response) -> str:
    return response.json()["error"]["code"]


def _login_as(client, username: str) -> None:
    client.cookies.clear()
    login(client, username)


@pytest.fixture
def jobs_env(tmp_path):
    FakeRuntime.connects = 0
    app = create_app(_settings(tmp_path), runtime_factory=FakeRuntime)
    with TestClient(app) as client:
        service = app.state.service
        admin1 = service.create_user({"username": "admin", "display_name": "管理员一",
                                      "password": PASSWORD, "role": "admin"})
        admin2 = service.create_user({"username": "admin2", "display_name": "管理员二",
                                      "password": PASSWORD, "role": "admin"})
        member = service.create_user({"username": "member", "display_name": "员工",
                                      "password": PASSWORD, "role": "member"})
        _login_as(client, "admin")
        assistant = client.post(
            "/api/v1/assistants",
            json={"name": "Jobs", "scope": "team", "connections": []}).json()
        _login_as(client, "member")
        conversation = client.post(
            "/api/v1/conversations",
            json={"assistant_id": assistant["id"]}).json()
        cid = conversation["id"]
        service.db.execute(
            "UPDATE conversations SET runtime_type='harness', harness_session_id=?, "
            "archived=0 WHERE id=?", (SESSION, cid))
        for run_id, ledger in ((RUN, RUN_LEDGER), (RUN2, RUN_LEDGER + "-2")):
            service.db.execute(
                "INSERT INTO runs(id,conversation_id,user_id,client_request_id,"
                "message_id,assistant_message_id,status,error,usage,created_at,"
                "completed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, cid, member["id"], ledger, "message-" + run_id, None,
                 "running", None, "{}", now(), None))
        _login_as(client, "admin")
        policy = client.put(
            f"/api/v1/assistants/{assistant['id']}/high-risk-approval",
            json={"enabled": True, "allowed_tools": [start.TOOL],
                  "admin_allowlist": [admin1["id"], admin2["id"]]})
        assert policy.status_code == 200, policy.text
        _bootstrap(service)
        yield {
            "client": client, "service": service, "admin1": admin1,
            "admin2": admin2, "member": member, "assistant": assistant,
            "conversation": conversation, "cid": cid,
        }


def _create_approval(env, body: dict | None = None):
    client = env["client"]
    _login_as(client, "member")
    response = client.post(_approval_path(env["cid"]), json=body or _request_body())
    return response


def _vote(env, approval_id: str, decision: str, username: str):
    client = env["client"]
    _login_as(client, username)
    return client.post(f"/api/v1/approvals/{approval_id}/decision",
                       json={"decision": decision})


def _allowed_approval(env, body: dict | None = None) -> str:
    created = _create_approval(env, body)
    assert created.status_code == 200, created.text
    approval_id = created.json()["approval_id"]
    first = _vote(env, approval_id, "allow", "admin")
    assert first.status_code == 200 and first.json()["status"] == "pending", first.text
    second = _vote(env, approval_id, "allow", "admin2")
    assert second.status_code == 200 and second.json()["status"] == "allowed", second.text
    return approval_id


# ---------------------------------------------------------------------------
# Default-off, trial and configuration.
# ---------------------------------------------------------------------------

def test_approval_request_is_default_disabled(tmp_path):
    FakeRuntime.connects = 0
    app = create_app(_settings(tmp_path, approval_enabled=False),
                     runtime_factory=FakeRuntime)
    with TestClient(app) as client:
        service = app.state.service
        service.create_user({"username": "admin", "display_name": "admin",
                             "password": PASSWORD, "role": "admin"})
        login(client, "admin")
        response = client.post(_approval_path("any-conversation"),
                               json=_request_body())
        assert response.status_code == 404
        assert _error(response) == "NATIVE_JOBS_APPROVAL_REQUEST_DISABLED"
        read = client.get(_approval_path("any-conversation", f"/{REQUEST}"))
        assert read.status_code == 404
        # The disabled seam performs no schema or approval write.
        assert not service.db.all(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (approval_request.TABLE,))


def test_approval_request_router_is_absent_when_start_is_disabled(tmp_path):
    FakeRuntime.connects = 0
    app = create_app(_settings(tmp_path, start_enabled=False,
                               approval_enabled=False),
                     runtime_factory=FakeRuntime)
    with TestClient(app) as client:
        service = app.state.service
        service.create_user({"username": "admin", "display_name": "admin",
                             "password": PASSWORD, "role": "admin"})
        login(client, "admin")
        response = client.post(_approval_path("any-conversation"),
                               json=_request_body())
        assert response.status_code == 404


def test_approval_request_is_refused_in_trial(tmp_path):
    FakeRuntime.connects = 0
    app = create_app(_settings(tmp_path, trial=True), runtime_factory=FakeRuntime)
    with TestClient(app) as client:
        service = app.state.service
        service.create_user({"username": "admin", "display_name": "admin",
                             "password": PASSWORD, "role": "admin"})
        login(client, "admin")
        response = client.post(_approval_path("any-conversation"),
                               json=_request_body())
        # Trial deployments do not mount the native Jobs router at all; the
        # trial error handler turns the unmatched route into FEATURE_DISABLED.
        assert response.status_code == 403
        assert _error(response) == "FEATURE_DISABLED"


def test_enabling_approval_request_requires_start_and_durable(tmp_path):
    with pytest.raises(ValueError):
        _settings(tmp_path, start_enabled=False, approval_enabled=True)
    with pytest.raises(ValueError):
        _settings(tmp_path, mode="legacy", approval_enabled=True)
    with pytest.raises(ValueError):
        _settings(tmp_path, mode="", approval_enabled=True)


# ---------------------------------------------------------------------------
# Request creation, idempotency and no caller-supplied approval data.
# ---------------------------------------------------------------------------

def test_request_creates_one_pending_dual_approval(jobs_env):
    env = jobs_env
    response = _create_approval(env)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["schema"] == "native-jobs-approval-request/v1"
    assert body["status"] == "pending"
    assert body["approval_mode"] == "dual"
    assert body["required_approvals"] == 2
    assert body["votes"] == 0
    assert body["provenance_verified"] is False
    assert body["policy_current"] is True
    assert body["execution_enabled"] is False
    assert body["dispatch"] == "not_performed"
    assert body["producer"] == "unavailable"
    assert body["containment"] == "unproven"
    assert body["completion_evidence"] == "none"
    assert body["replayed"] is False
    assert body["run_id"] == RUN
    assert body["harness_session_id"] == SESSION
    assert len(body["request_digest"]) == 64
    approval_id = body["approval_id"]

    service = env["service"]
    row = service.db.one("SELECT * FROM approvals WHERE id=?", (approval_id,))
    assert row["tool_name"] == start.TOOL
    assert row["status"] == "pending"
    assert row["approval_mode"] == "dual"
    assert row["required_approvals"] == 2
    assert row["arguments"] == _arguments()
    assert row["approver_allowlist"] == dump([env["admin1"]["id"], env["admin2"]["id"]])
    assert service.db.one(
        "SELECT COUNT(*) AS n FROM approval_votes WHERE approval_id=?",
        (approval_id,))["n"] == 0
    assert service.db.one(
        f"SELECT COUNT(*) AS n FROM {approval_request.TABLE}")["n"] == 1
    # Nothing executed and no model was called.
    assert FakeRuntime.connects == 0
    assert service.db.one("SELECT COUNT(*) AS n FROM model_usage_calls")["n"] == 0
    run = service.db.one("SELECT status FROM runs WHERE id=?", (RUN,))
    assert run == {"status": "running"}

    replay = _create_approval(env)
    assert replay.status_code == 200
    assert replay.json()["approval_id"] == approval_id
    assert replay.json()["replayed"] is True
    assert service.db.one(
        f"SELECT COUNT(*) AS n FROM {approval_request.TABLE}")["n"] == 1
    assert service.db.one("SELECT COUNT(*) AS n FROM approvals")["n"] == 1


def test_caller_cannot_supply_approval_or_policy_fields(jobs_env):
    env = jobs_env
    for overrides in (
        {"approval_id": "caller-approval-1"},
        {"status": "allowed"},
        {"arguments": {"kind": KIND, "label": LABEL}},
        {"approval_mode": "single"},
        {"required_approvals": 1},
        {"approver_ids": [env["admin1"]["id"]]},
        {"approval_policy_revision": 99},
        {"confirm": False},
    ):
        response = _create_approval(env, _request_body(**overrides))
        assert response.status_code == 422, (overrides, response.text)
    service = env["service"]
    assert service.db.one("SELECT COUNT(*) AS n FROM approvals")["n"] == 0
    assert service.db.one(
        f"SELECT COUNT(*) AS n FROM {approval_request.TABLE}")["n"] == 0
    assert FakeRuntime.connects == 0


def test_request_replay_conflict_and_duplicate_intent(jobs_env):
    env = jobs_env
    assert _create_approval(env).status_code == 200
    changed = _create_approval(env, _request_body(label="echo changed"))
    assert changed.status_code == 409
    assert _error(changed) == "NATIVE_JOBS_APPROVAL_REQUEST_CONFLICT"
    duplicate = _create_approval(env, _request_body(client_request_id=REQUEST2))
    assert duplicate.status_code == 409
    assert _error(duplicate) == "NATIVE_JOBS_APPROVAL_REQUEST_CONFLICT"
    service = env["service"]
    assert service.db.one(
        f"SELECT COUNT(*) AS n FROM {approval_request.TABLE}")["n"] == 1
    assert service.db.one("SELECT COUNT(*) AS n FROM approvals")["n"] == 1


def test_owner_cannot_request_for_another_users_conversation(jobs_env):
    env = jobs_env
    service = env["service"]
    other = service.create_user({"username": "other", "display_name": "其他",
                                 "password": PASSWORD, "role": "member"})
    _login_as(env["client"], "other")
    response = env["client"].post(_approval_path(env["cid"]),
                                  json=_request_body())
    assert response.status_code == 404
    assert _error(response) == "NOT_FOUND"
    read = env["client"].get(_approval_path(env["cid"], f"/{REQUEST}"))
    assert read.status_code == 404
    assert service.db.one(
        f"SELECT COUNT(*) AS n FROM {approval_request.TABLE}")["n"] == 0
    assert service.db.one("SELECT COUNT(*) AS n FROM approvals")["n"] == 0
    assert other["id"] != env["member"]["id"]


# ---------------------------------------------------------------------------
# Two distinct authorized voters and real vote provenance.
# ---------------------------------------------------------------------------

def test_two_distinct_admins_allow_then_non_executing_admission(jobs_env):
    env = jobs_env
    service = env["service"]
    created = _create_approval(env)
    assert created.status_code == 200, created.text
    approval_id = created.json()["approval_id"]

    first = _vote(env, approval_id, "allow", "admin")
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "pending"
    assert first.json()["votes"] == 1
    repeated = _vote(env, approval_id, "allow", "admin")
    assert repeated.status_code == 409
    assert _error(repeated) == "APPROVAL_DUPLICATE_VOTE"

    requester = _vote(env, approval_id, "allow", "member")
    assert requester.status_code == 403
    assert _error(requester) == "REQUESTER_CANNOT_APPROVE"

    second = _vote(env, approval_id, "allow", "admin2")
    assert second.status_code == 200, second.text
    assert second.json()["status"] == "allowed"
    assert second.json()["votes"] == 2
    approval = service.db.one("SELECT * FROM approvals WHERE id=?", (approval_id,))
    assert approval["status"] == "allowed"
    assert approval["decision_source"] == "dual_admin"
    assert set(json.loads(approval["approver_ids"])) == {
        env["admin1"]["id"], env["admin2"]["id"]}
    assert service.db.one(
        "SELECT COUNT(*) AS n FROM approval_votes WHERE approval_id=? "
        "AND decision='allow'", (approval_id,))["n"] == 2

    before_run = service.db.one("SELECT status FROM runs WHERE id=?", (RUN,))
    before_active = service.db.one(
        "SELECT active_run_id FROM conversations WHERE id=?", (env["cid"],))
    _login_as(env["client"], "member")
    start_response = env["client"].post(
        _start_path(env["cid"]), json=_start_body(approval_id))
    assert start_response.status_code == 200, start_response.text
    admitted = start_response.json()
    assert admitted["state"] == "admitted"
    assert admitted["approval_id"] == approval_id
    assert admitted["execution_enabled"] is False
    assert admitted["dispatch"] == "not_performed"
    assert admitted["producer"] == "unavailable"
    assert admitted["containment"] == "unproven"
    assert admitted["completion_evidence"] == "none"
    assert admitted["replayed"] is False

    # Idempotent start replay.
    replay = env["client"].post(_start_path(env["cid"]),
                                json=_start_body(approval_id))
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True
    assert service.db.one(
        f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 1

    # No execution surface was touched.
    assert FakeRuntime.connects == 0
    assert service.db.one("SELECT COUNT(*) AS n FROM model_usage_calls")["n"] == 0
    assert service.db.one("SELECT status FROM runs WHERE id=?", (RUN,)) == before_run
    assert service.db.one(
        "SELECT active_run_id FROM conversations WHERE id=?",
        (env["cid"],)) == before_active
    events = service.db.events(RUN, 0)
    assert any(event["type"] == "approval.dual_vote" for event in events)
    assert not any(
        event["type"].startswith("tool.") or "job" in event["type"]
        for event in events)

    # The approval-request projection reports real provenance.
    _login_as(env["client"], "member")
    view = env["client"].get(_approval_path(env["cid"], f"/{REQUEST}"))
    assert view.status_code == 200
    assert view.json()["status"] == "allowed"
    assert view.json()["votes"] == 2
    assert view.json()["provenance_verified"] is True
    assert view.json()["policy_current"] is True


def test_denial_blocks_admission(jobs_env):
    env = jobs_env
    created = _create_approval(env)
    approval_id = created.json()["approval_id"]
    denied = _vote(env, approval_id, "deny", "admin")
    assert denied.status_code == 200, denied.text
    assert denied.json()["status"] == "denied"

    _login_as(env["client"], "member")
    response = env["client"].post(_start_path(env["cid"]),
                                  json=_start_body(approval_id))
    assert response.status_code == 409
    assert _error(response) == "NATIVE_JOBS_START_APPROVAL_REVOKED"
    service = env["service"]
    assert service.db.one(f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 0
    assert FakeRuntime.connects == 0
    assert service.db.one("SELECT COUNT(*) AS n FROM model_usage_calls")["n"] == 0
    view = env["client"].get(_approval_path(env["cid"], f"/{REQUEST}")).json()
    assert view["status"] == "denied"
    assert view["provenance_verified"] is False


def test_non_allowlisted_admin_cannot_vote(jobs_env):
    env = jobs_env
    service = env["service"]
    service.create_user({"username": "admin3", "display_name": "管理员三",
                         "password": PASSWORD, "role": "admin"})
    created = _create_approval(env)
    approval_id = created.json()["approval_id"]
    response = _vote(env, approval_id, "allow", "admin3")
    assert response.status_code == 403
    assert _error(response) == "ADMIN_APPROVAL_NOT_ALLOWED"
    assert service.db.one(
        "SELECT COUNT(*) AS n FROM approval_votes WHERE approval_id=?",
        (approval_id,))["n"] == 0


def test_requester_can_deny_but_not_allow(jobs_env):
    env = jobs_env
    created = _create_approval(env)
    approval_id = created.json()["approval_id"]
    allowed = _vote(env, approval_id, "allow", "member")
    assert allowed.status_code == 403
    assert _error(allowed) == "REQUESTER_CANNOT_APPROVE"
    denied = _vote(env, approval_id, "deny", "member")
    assert denied.status_code == 200
    assert denied.json()["status"] == "denied"


# ---------------------------------------------------------------------------
# Expiry, stale policy and stale session.
# ---------------------------------------------------------------------------

def test_expired_approval_blocks_vote_and_admission(jobs_env):
    env = jobs_env
    service = env["service"]
    created = _create_approval(env)
    approval_id = created.json()["approval_id"]
    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    service.db.execute("UPDATE approvals SET expires_at=? WHERE id=?",
                       (past, approval_id))

    vote = _vote(env, approval_id, "allow", "admin")
    assert vote.status_code == 409
    assert _error(vote) == "APPROVAL_EXPIRED"

    _login_as(env["client"], "member")
    response = env["client"].post(_start_path(env["cid"]),
                                  json=_start_body(approval_id))
    assert response.status_code == 409
    assert _error(response) == "NATIVE_JOBS_START_APPROVAL_EXPIRED"
    assert service.db.one(f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 0

    # A request replay commits the due expiry transition, then the start
    # admission refuses the now-expired approval.
    replay = _create_approval(env)
    assert replay.status_code == 200
    assert replay.json()["status"] == "expired"
    assert replay.json()["expired"] is True
    row = service.db.one("SELECT * FROM approvals WHERE id=?", (approval_id,))
    assert row["status"] == "expired"
    assert service.db.one(
        "SELECT COUNT(*) AS n FROM approval_votes")["n"] == 0
    again = env["client"].post(_start_path(env["cid"]),
                               json=_start_body(approval_id))
    assert again.status_code == 409
    assert _error(again) == "NATIVE_JOBS_START_APPROVAL_REVOKED"
    assert service.db.one(f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 0
    assert FakeRuntime.connects == 0


def test_stale_policy_blocks_vote_and_admission(jobs_env):
    env = jobs_env
    client = env["client"]
    created = _create_approval(env)
    approval_id = created.json()["approval_id"]
    # Any policy save bumps the revision, invalidating the snapshot.
    _login_as(client, "admin")
    saved = client.put(
        f"/api/v1/assistants/{env['assistant']['id']}/high-risk-approval",
        json={"enabled": True, "allowed_tools": [start.TOOL],
              "admin_allowlist": [env["admin1"]["id"], env["admin2"]["id"]]})
    assert saved.status_code == 200

    vote = _vote(env, approval_id, "allow", "admin")
    assert vote.status_code == 409
    assert _error(vote) == "APPROVAL_POLICY_CHANGED"
    _login_as(client, "member")
    response = client.post(_start_path(env["cid"]), json=_start_body(approval_id))
    assert response.status_code == 409
    # The vote was refused, so the approval is still pending and the start
    # route refuses it as pending before any policy lookup.  A policy changed
    # after both votes is covered by test_allowed_approval_is_refused_after_policy_change.
    assert _error(response) == "NATIVE_JOBS_START_CONFLICT"
    view = client.get(_approval_path(env["cid"], f"/{REQUEST}")).json()
    assert view["policy_current"] is False
    assert view["provenance_verified"] is False
    assert env["service"].db.one(
        f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 0
    assert FakeRuntime.connects == 0


def test_allowed_approval_is_refused_after_policy_change(jobs_env):
    env = jobs_env
    client = env["client"]
    approval_id = _allowed_approval(env)
    _login_as(client, "admin")
    saved = client.put(
        f"/api/v1/assistants/{env['assistant']['id']}/high-risk-approval",
        json={"enabled": True, "allowed_tools": [start.TOOL],
              "admin_allowlist": [env["admin1"]["id"], env["admin2"]["id"]]})
    assert saved.status_code == 200
    _login_as(client, "member")
    response = client.post(_start_path(env["cid"]), json=_start_body(approval_id))
    assert response.status_code == 409
    assert _error(response) == "NATIVE_JOBS_START_APPROVAL_REVOKED"
    assert env["service"].db.one(
        f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 0


def test_stale_session_blocks_request_and_admission(jobs_env):
    env = jobs_env
    service = env["service"]
    client = env["client"]
    approval_id = _allowed_approval(env)
    new_session = "workspace-" + "k" * 32
    service.db.execute("UPDATE conversations SET harness_session_id=? WHERE id=?",
                       (new_session, env["cid"]))
    _login_as(env["client"], "member")

    response = client.post(_approval_path(env["cid"]), json=_request_body())
    assert response.status_code == 409
    assert _error(response) == "NATIVE_JOBS_APPROVAL_REQUEST_SESSION_CHANGED"

    response = client.post(_start_path(env["cid"]), json=_start_body(approval_id))
    assert response.status_code == 409
    assert _error(response) == "NATIVE_JOBS_START_SESSION_CHANGED"

    response = client.post(
        _start_path(env["cid"]),
        json=_start_body(approval_id, harness_session_id=new_session))
    assert response.status_code == 409
    assert _error(response) == "NATIVE_JOBS_START_APPROVAL_REVOKED"
    assert service.db.one(f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 0
    assert FakeRuntime.connects == 0


# ---------------------------------------------------------------------------
# Mismatch, replay reuse and legacy/alternate-path refusal.
# ---------------------------------------------------------------------------

def test_mismatched_intent_and_approval_reuse_are_refused(jobs_env):
    env = jobs_env
    client = env["client"]
    approval_id = _allowed_approval(env)
    _login_as(client, "member")

    mismatch = client.post(
        _start_path(env["cid"]),
        json=_start_body(approval_id, label="echo a different command"))
    assert mismatch.status_code == 409
    assert _error(mismatch) == "NATIVE_JOBS_START_CONFLICT"
    assert env["service"].db.one(
        f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 0

    first = client.post(_start_path(env["cid"]), json=_start_body(approval_id))
    assert first.status_code == 200, first.text
    assert first.json()["state"] == "admitted"
    reused = client.post(
        _start_path(env["cid"]),
        json=_start_body(approval_id, client_request_id=START_REQUEST2))
    assert reused.status_code == 409
    assert _error(reused) == "NATIVE_JOBS_START_CONFLICT"
    assert env["service"].db.one(
        f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 1
    assert FakeRuntime.connects == 0
    assert env["service"].db.one(
        "SELECT COUNT(*) AS n FROM model_usage_calls")["n"] == 0


def test_legacy_single_approval_cannot_bypass_the_actual_entry(jobs_env):
    """Negative counterexample: a directly seeded legacy approval is refused."""
    env = jobs_env
    service = env["service"]
    legacy = "legacy-approval-0001"
    service.db.execute(
        "INSERT INTO approvals(id,run_id,user_id,tool_name,arguments,status,"
        "created_at,expires_at,approval_mode) "
        "VALUES(?,?,?,?,?,'allowed',?,?,'single')",
        (legacy, RUN, env["member"]["id"], start.TOOL, _arguments(), now(),
         (datetime.now(timezone.utc) + timedelta(seconds=300)).isoformat()))
    _login_as(env["client"], "member")
    response = env["client"].post(_start_path(env["cid"]),
                                  json=_start_body(legacy))
    assert response.status_code == 409
    assert _error(response) == "NATIVE_JOBS_START_APPROVAL_REVOKED"
    assert service.db.one(f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 0
    # The actual request entry refuses to adopt the legacy approval.
    created = _create_approval(env)
    assert created.status_code == 409
    assert _error(created) == "NATIVE_JOBS_APPROVAL_REQUEST_CONFLICT"
    assert service.db.one(
        f"SELECT COUNT(*) AS n FROM {approval_request.TABLE}")["n"] == 0


def test_dual_approval_without_the_request_binding_is_refused(jobs_env):
    """Negative counterexample: real votes alone are not a provenance binding."""
    env = jobs_env
    service = env["service"]
    admin1, admin2 = env["admin1"]["id"], env["admin2"]["id"]
    policy = service.high_risk_approval.policy(env["assistant"]["id"])
    arguments = json.loads(_arguments())
    snapshot_digest = hashlib.sha256(
        dump({"tool": start.TOOL, "arguments": arguments}).encode("utf-8")
    ).hexdigest()
    approval = "dual-approval-0001"
    expiry = (datetime.now(timezone.utc) + timedelta(seconds=300)).isoformat()
    service.db.execute(
        "INSERT INTO approvals(id,run_id,user_id,tool_name,arguments,status,"
        "created_at,expires_at,strategy,approval_mode,required_approvals,"
        "approver_allowlist,approver_ids,approval_policy_id,"
        "approval_policy_revision,approval_policy_digest,"
        "approval_request_digest,decision_source) "
        "VALUES(?,?,?,?,?,'allowed',?,?,'dual','dual',2,?,?,?,?,?,?,'dual_admin')",
        (approval, RUN2, env["member"]["id"], start.TOOL, _arguments(), now(),
         expiry, dump([admin1, admin2]), dump([admin1, admin2]),
         policy["policy_id"], policy["revision"],
         service.high_risk_approval._digest_policy(policy), snapshot_digest))
    for voter in (admin1, admin2):
        service.db.execute(
            "INSERT INTO approval_votes(approval_id,voter_id,decision,"
            "decided_at,role) VALUES(?,?,'allow',?, 'admin')",
            (approval, voter, now()))
    assert service.high_risk_approval._row_policy_current(
        service.db.one("SELECT * FROM approvals WHERE id=?", (approval,)))
    _login_as(env["client"], "member")
    response = env["client"].post(
        _start_path(env["cid"]),
        json=_start_body(approval, run_id=RUN2))
    assert response.status_code == 409
    assert _error(response) == "NATIVE_JOBS_START_APPROVAL_REVOKED"
    assert service.db.one(f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 0


def test_start_refuses_missing_approval_binding_unique_index(jobs_env):
    env = jobs_env
    approval_id = _allowed_approval(env)
    env['service'].db.execute('DROP INDEX native_jobs_approval_request_approval')
    _login_as(env['client'], 'member')
    response = env['client'].post(_start_path(env['cid']), json=_start_body(approval_id))
    assert response.status_code == 503, response.text
    assert env['service'].db.one(f'SELECT COUNT(*) AS n FROM {start.TABLE}')['n'] == 0


def test_start_refuses_changed_binding_allowlist(jobs_env):
    env = jobs_env
    approval_id = _allowed_approval(env)
    env['service'].db.execute(
        'UPDATE native_jobs_approval_request SET approver_allowlist=? WHERE approval_id=?',
        (dump([env['admin1']['id']]), approval_id))
    _login_as(env['client'], 'member')
    response = env['client'].post(_start_path(env['cid']), json=_start_body(approval_id))
    assert response.status_code == 409, response.text
    assert env['service'].db.one(f'SELECT COUNT(*) AS n FROM {start.TABLE}')['n'] == 0


def test_no_execution_surface_in_the_new_modules():
    for module in (approval_request,
                   __import__("app.conversation_native_jobs_start",
                              fromlist=["_"])):
        with open(module.__file__, encoding="utf-8") as handle:
            source = handle.read()
        for forbidden in (
            "subprocess", "os.system", "create_subprocess",
            "asyncio.create_subprocess", "pty.", "os.fork", "multiprocessing",
            "socket.", "httpx", "requests.", "ctx.jobs.start", "tool-jobs",
            "terminal-bash", "eval(", "exec(",
        ):
            assert forbidden not in source, (module.__name__, forbidden)
