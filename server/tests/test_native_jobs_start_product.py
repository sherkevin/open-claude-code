"""P2-003ag: product host start admission route.

These cases exercise the feature-gated ``POST /native-jobs/start`` route through
the real application, owner gate, durable deployment marker and SQLite
database.  Nothing here starts a job, PTY, shell, process, tool or model turn;
the injected runtime is never connected (``FakeRuntime.connects`` stays zero).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import native_jobs_start_admission as start
from app.config import Settings
from app.main import create_app
from app.native_jobs_deployment_mode import (
    MigrationApproval,
    NativeJobsDeploymentMode,
    initialize_schema as initialize_mode_schema,
)
from test_api import (  # noqa: F401  (pytest fixtures)
    PASSWORD, FakeRuntime, assistant, client, configured, conversation, login,
)

SESSION = "workspace-" + "b" * 32
KIND = "bash"
LABEL = "echo hello"
RUN = "run-product-0001"
APPROVAL = "approval-product-0001"
REQUEST = "start-request-0001"


def _settings(tmp_path, *, enabled: bool = True,
              mode: str = "durable") -> Settings:
    return Settings(
        data_dir=tmp_path, provider_settings="",
        origins=("http://testserver",),
        mcp_hosts=("localhost", "127.0.0.1"),
        idle_seconds=60, approval_seconds=3,
        runtime_type="harness",
        native_jobs_deployment_mode=mode,
        harness_native_jobs_start_admission_enabled=enabled,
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


def _expires(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def _arguments(kind: str = KIND, label: str = LABEL) -> str:
    return json.dumps({"kind": kind, "label": label}, ensure_ascii=False,
                      sort_keys=True, separators=(",", ":"))


def _seed(service, cid: str, *, approval_status: str = "allowed",
          approval_mode: str = "single", expires_in: int = 3600,
          kind: str = KIND, label: str = LABEL,
          tool_name: str = start.TOOL, arguments: str | None = None) -> None:
    owner = service.require("conversations", cid)["user_id"]
    from app.db import now
    stamp = now()
    service.db.execute(
        "UPDATE conversations SET runtime_type='harness', harness_session_id=?, "
        "archived=0 WHERE id=?", (SESSION, cid))
    service.db.execute(
        "INSERT INTO runs(id,conversation_id,user_id,client_request_id,"
        "message_id,assistant_message_id,status,error,usage,created_at,"
        "completed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (RUN, cid, owner, "request-ledger-1", "message-product-1", None,
         "running", None, "{}", stamp, None))
    service.db.execute(
        "INSERT INTO approvals(id,run_id,user_id,tool_name,arguments,status,"
        "created_at,expires_at,approval_mode) VALUES(?,?,?,?,?,?,?,?,?)",
        (APPROVAL, RUN, owner, tool_name,
         arguments if arguments is not None else _arguments(kind, label),
         approval_status, stamp, _expires(expires_in), approval_mode))


def _body(**overrides) -> dict:
    body = {
        "harness_session_id": SESSION,
        "client_request_id": REQUEST,
        "approval_id": APPROVAL,
        "run_id": RUN,
        "kind": KIND,
        "label": LABEL,
        "confirm": True,
    }
    body.update(overrides)
    return body


def _path(cid: str, suffix: str = "/start") -> str:
    return f"/api/v1/conversations/{cid}/native-jobs{suffix}"


def _error(response) -> str:
    return response.json()["error"]["code"]


@pytest.fixture
def start_env(tmp_path):
    FakeRuntime.connects = 0
    app = create_app(_settings(tmp_path), runtime_factory=FakeRuntime)
    with TestClient(app) as client:
        service = app.state.service
        service.create_user({"username": "admin", "display_name": "admin",
                             "password": PASSWORD, "role": "admin"})
        login(client)
        _bootstrap(service)
        yield client, service


def _owned_conversation(client, service) -> str:
    cid = conversation(client)["id"]
    return cid


# ---------------------------------------------------------------------------
# Feature gate.
# ---------------------------------------------------------------------------

def test_start_admission_route_is_disabled_by_default(client):
    cid = conversation(client)["id"]
    response = client.post(_path(cid), json=_body())
    # The router is not mounted at all when the default-off switch is false.
    assert response.status_code == 404


def test_enabling_start_admission_requires_durable_mode(tmp_path):
    with pytest.raises(ValueError):
        _settings(tmp_path, enabled=True, mode="")
    with pytest.raises(ValueError):
        _settings(tmp_path, enabled=True, mode="legacy")


# ---------------------------------------------------------------------------
# Admission and non-execution.
# ---------------------------------------------------------------------------

def test_admits_owner_bound_non_executing_intent(start_env):
    client, service = start_env
    cid = _owned_conversation(client, service)
    _seed(service, cid)
    before_run = service.db.one("SELECT status FROM runs WHERE id=?", (RUN,))
    before_conversation = service.db.one(
        "SELECT active_run_id FROM conversations WHERE id=?", (cid,))

    response = client.post(_path(cid), json=_body())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["schema"] == "native-jobs-start-admission/v1"
    assert body["state"] == "admitted"
    assert body["execution_enabled"] is False
    assert body["dispatch"] == "not_performed"
    assert body["producer"] == "unavailable"
    assert body["containment"] == "unproven"
    assert body["completion_evidence"] == "none"
    assert body["replayed"] is False
    assert body["conversation_id"] == cid
    assert body["harness_session_id"] == SESSION
    assert len(body["request_digest"]) == 64

    # No execution surface was touched.
    assert FakeRuntime.connects == 0
    after_run = service.db.one("SELECT status FROM runs WHERE id=?", (RUN,))
    assert after_run == before_run == {"status": "running"}
    after_conversation = service.db.one(
        "SELECT active_run_id FROM conversations WHERE id=?", (cid,))
    assert after_conversation == before_conversation
    assert service.db.one(
        "SELECT COUNT(*) AS n FROM model_usage_calls")["n"] == 0
    # The intent is recorded as non-executing.
    row = service.db.one(
        f"SELECT * FROM {start.TABLE} WHERE conversation_id=?", (cid,))
    assert row["execution_enabled"] == 0
    assert row["dispatch"] == "not_performed"


def test_replay_returns_the_recorded_admission(start_env):
    client, service = start_env
    cid = _owned_conversation(client, service)
    _seed(service, cid)
    first = client.post(_path(cid), json=_body())
    second = client.post(_path(cid), json=_body())
    assert first.status_code == second.status_code == 200
    assert first.json()["replayed"] is False
    assert second.json()["replayed"] is True
    assert service.db.one(
        f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 1
    assert FakeRuntime.connects == 0


def test_conflicting_payload_is_rejected_without_side_effects(start_env):
    client, service = start_env
    cid = _owned_conversation(client, service)
    _seed(service, cid)
    assert client.post(_path(cid), json=_body()).status_code == 200
    response = client.post(_path(cid), json=_body(label="echo changed"))
    assert response.status_code == 409
    assert _error(response) == "NATIVE_JOBS_START_CONFLICT"
    assert service.db.one(
        f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 1


def test_read_back_is_owner_scoped(start_env):
    client, service = start_env
    cid = _owned_conversation(client, service)
    _seed(service, cid)
    client.post(_path(cid), json=_body())
    response = client.get(_path(cid, f"/start/{REQUEST}"))
    assert response.status_code == 200
    assert response.json()["state"] == "admitted"
    assert response.headers["cache-control"] == "no-store"
    missing = client.get(_path(cid, "/start/missing-request-0001"))
    assert missing.status_code == 404


# ---------------------------------------------------------------------------
# Approval validity.
# ---------------------------------------------------------------------------

def test_revoked_approval_is_rejected(start_env):
    client, service = start_env
    cid = _owned_conversation(client, service)
    _seed(service, cid, approval_status="denied")
    response = client.post(_path(cid), json=_body())
    assert response.status_code == 409
    assert _error(response) == "NATIVE_JOBS_START_APPROVAL_REVOKED"
    assert service.db.one(
        f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 0
    assert FakeRuntime.connects == 0


def test_expired_approval_is_rejected(start_env):
    client, service = start_env
    cid = _owned_conversation(client, service)
    _seed(service, cid, expires_in=-1)
    response = client.post(_path(cid), json=_body())
    assert response.status_code == 409
    assert _error(response) == "NATIVE_JOBS_START_APPROVAL_EXPIRED"


def test_pending_approval_is_rejected(start_env):
    client, service = start_env
    cid = _owned_conversation(client, service)
    _seed(service, cid, approval_status="pending")
    response = client.post(_path(cid), json=_body())
    assert response.status_code == 409
    assert _error(response) == "NATIVE_JOBS_START_CONFLICT"


# ---------------------------------------------------------------------------
# Ownership and session binding.
# ---------------------------------------------------------------------------

def test_foreign_owner_cannot_admit(start_env):
    client, service = start_env
    cid = _owned_conversation(client, service)
    _seed(service, cid)
    service.create_user({"username": "member", "display_name": "member",
                         "password": PASSWORD, "role": "member"})
    client.cookies.clear()
    login(client, "member")
    response = client.post(_path(cid), json=_body())
    assert response.status_code == 404
    assert _error(response) == "NOT_FOUND"
    assert service.db.one(
        f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 0


def test_changed_session_is_rejected(start_env):
    client, service = start_env
    cid = _owned_conversation(client, service)
    _seed(service, cid)
    response = client.post(
        _path(cid), json=_body(harness_session_id="workspace-" + "c" * 32))
    assert response.status_code == 409
    assert _error(response) == "NATIVE_JOBS_START_SESSION_CHANGED"


def test_archived_conversation_is_rejected(start_env):
    client, service = start_env
    cid = _owned_conversation(client, service)
    _seed(service, cid)
    service.db.execute("UPDATE conversations SET archived=1 WHERE id=?", (cid,))
    response = client.post(_path(cid), json=_body())
    assert response.status_code == 409
    assert _error(response) == "NATIVE_JOBS_START_SESSION_BUSY"


# ---------------------------------------------------------------------------
# Deployment mode.
# ---------------------------------------------------------------------------

def test_legacy_marker_refuses_admission(start_env):
    client, service = start_env
    cid = _owned_conversation(client, service)
    _seed(service, cid)
    store = NativeJobsDeploymentMode(service.db, enabled=True)
    store.rollback_to_legacy(MigrationApproval(
        operator="operator", evidence="ticket", expected_revision=2,
        legacy_runtime_creation_fenced=True,
        durable_writer_creation_fenced=True))
    response = client.post(_path(cid), json=_body())
    assert response.status_code == 409
    assert _error(response) == "NATIVE_JOBS_START_MODE_REFUSED"
    assert service.db.one(
        f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 0


# ---------------------------------------------------------------------------
# Request validation.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("overrides", [
    {"confirm": False},
    {"confirm": None},
    {"kind": "bad kind!"},
    {"client_request_id": "short"},
    {"harness_session_id": "bad session"},
    {"extra": "field"},
])
def test_invalid_requests_are_refused_before_any_write(start_env, overrides):
    client, service = start_env
    cid = _owned_conversation(client, service)
    _seed(service, cid)
    payload = _body()
    payload.update(overrides)
    response = client.post(_path(cid), json=payload)
    assert response.status_code == 422
    assert service.db.one(
        f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 0


def test_start_router_module_has_no_execution_surface():
    from app import conversation_native_jobs_start as router_module
    with open(router_module.__file__, encoding="utf-8") as handle:
        source = handle.read()
    for forbidden in (
        "subprocess", "os.system", "create_subprocess", "asyncio.create_subprocess",
        "pty.", "os.fork", "multiprocessing", "socket.", "httpx", "requests.",
        "ctx.jobs.start", "tool-jobs", "terminal-bash", "eval(", "exec(",
    ):
        assert forbidden not in source, forbidden


def test_controller_session_change_between_gate_and_transaction(start_env, monkeypatch):
    from app import conversation_native_jobs_start as route
    client, service = start_env
    cid = _owned_conversation(client, service)
    _seed(service, cid)
    original = route._owner_gate

    def change_after_gate(*args):
        result = original(*args)
        service.db.execute("UPDATE conversations SET harness_session_id=? WHERE id=?",
                           ("workspace-" + "c" * 32, cid))
        return result

    monkeypatch.setattr(route, "_owner_gate", change_after_gate)
    response = client.post(_path(cid), json=_body())
    assert response.status_code == 409, response.text
    assert _error(response) == "NATIVE_JOBS_START_SESSION_CHANGED"
    assert service.db.one(f"SELECT COUNT(*) AS n FROM {start.TABLE}")["n"] == 0
