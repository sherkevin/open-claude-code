"""Product host read-only path for native Jobs/Terminal state.

These cases cover the feature-gated GET endpoint, the shared maintenance
reservation, exact owner/session validation, explicit off/unavailable
distinctions, and the receipt contract from ``app/harness_native_state.py``.
The last case starts the real pinned Node Harness through the product profile
and resumes a seeded session without any model request.

No case starts a job producer, PTY backend, shell, tool, model turn or business
call.
"""
from __future__ import annotations

import asyncio
import os
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.conversation_native_state import native_state_view
from app.harness_native_state import PINNED_COMMIT, JobsStateReceipt, TerminalStateReceipt
from app.harness_runtime import HarnessRuntime
from app.main import create_app
from app.runtime import RunManager, SessionActor
from app.security import AppError
from test_api import (  # noqa: F401  (pytest fixtures)
    PASSWORD, FakeRuntime, client, configured, conversation, login, poll, send,
)
from test_harness_native_state_child import _seed_balanced_session
from test_harness_real_runtime import image_fixture_settings, model_server

SESSION = "workspace-" + "d" * 32
NOW = 1_700_000_000_000
JOB = {
    "id": "bash-0123456789abcdef", "kind": "bash", "label": "synthetic label",
    "status": "running", "progress": "2/3", "startedAt": NOW - 1000,
    "output": {"total": 12, "earliest": 0},
}
TERMINAL = {"sessionId": "pty-1", "name": "main", "type": "shell",
            "status": {"kind": "running"}}


def _jobs(**overrides) -> dict:
    value = {"schema": "workspace-jobs-state/v1",
             "sourceCommit": PINNED_COMMIT, "sessionId": SESSION,
             "liveOnly": True, "observedAt": NOW, "available": True, "jobs": []}
    value.update(overrides)
    return value


def _terminals(**overrides) -> dict:
    value = {"schema": "workspace-terminal-state/v1",
             "sourceCommit": PINNED_COMMIT, "sessionId": SESSION,
             "liveOnly": True, "observedAt": NOW, "available": True, "terminals": []}
    value.update(overrides)
    return value


def _error(response) -> str:
    return response.json()["error"]["code"]


# ---------------------------------------------------------------------------
# Receipt validation: no Node, no runtime, no model.
# ---------------------------------------------------------------------------

def test_native_state_view_accepts_exact_owned_live_status():
    view = native_state_view(_jobs(jobs=[JOB]), _terminals(terminals=[TERMINAL]),
                             session_id=SESSION, now_ms=NOW)
    assert view["schema"] == "harness-native-state/v1"
    assert view["source_commit"] == PINNED_COMMIT
    assert view["session_id"] == SESSION
    assert view["available"] is True and view["live_only"] is True
    # An empty or live registry is not completion evidence.
    assert view["completion_evidence"] == "none"
    assert view["execution_enabled"] is False
    assert view["live_jobs"] == 1 and view["live_terminals"] == 1
    assert view["jobs"] == [JOB]
    assert view["terminals"] == [TERMINAL]
    # Owner is host-verified, never copied into the status projection.
    assert "owner" not in view["jobs"][0]


def test_native_state_view_preserves_explicit_exited_signal():
    terminal = {"sessionId": "pty-2", "type": "shell",
                "status": {"kind": "exited", "exitCode": 0, "signal": None}}
    view = native_state_view(_jobs(), _terminals(terminals=[terminal]),
                             session_id=SESSION, now_ms=NOW)
    # The official projection distinguishes an explicit null signal from an
    # absent field; the product view must not erase that distinction.
    assert view["terminals"][0]["status"] == {
        "kind": "exited", "exitCode": 0, "signal": None}


@pytest.mark.parametrize("jobs,terminals,now_ms", [
    (_jobs(sessionId="foreign-session"), _terminals(), NOW),
    (_jobs(), _terminals(sessionId="foreign-session"), NOW),
    (_jobs(observedAt=NOW - 30_001), _terminals(), NOW),
    (_jobs(), _terminals(observedAt=NOW + 30_001), NOW),
    (_jobs(jobs=[{**JOB, "status": "paused"}]), _terminals(), NOW),
    (_jobs(jobs=[{**JOB, "output": {"total": 1, "earliest": 2}}]), _terminals(), NOW),
    (None, _terminals(), NOW),
    (_jobs(), None, NOW),
    ({"schema": "workspace-jobs-state/v1"}, _terminals(), NOW),
    ({**_jobs(), "extra": True}, _terminals(), NOW),
])
def test_native_state_view_fails_closed_on_foreign_stale_or_malformed(jobs, terminals, now_ms):
    with pytest.raises(AppError) as error:
        native_state_view(jobs, terminals, session_id=SESSION, now_ms=now_ms)
    assert error.value.status == 502
    assert error.value.code == "NATIVE_STATE_RECEIPT_INVALID"


@pytest.mark.parametrize("jobs,terminals", [
    (_jobs(available=False), _terminals()),
    (_jobs(), _terminals(available=False)),
])
def test_native_state_view_reports_unavailable_not_empty(jobs, terminals):
    with pytest.raises(AppError) as error:
        native_state_view(jobs, terminals, session_id=SESSION, now_ms=NOW)
    assert error.value.status == 503
    assert error.value.code == "NATIVE_STATE_UNAVAILABLE"


# ---------------------------------------------------------------------------
# HarnessRuntime: validate the two official RPC receipts without a child.
# ---------------------------------------------------------------------------

class _FakeClient:
    """Mimics the SDK's response-model validation without a Node process."""

    def __init__(self, responses):
        self.responses, self.calls = responses, []

    def request(self, method, params, *, response_model, timeout_seconds):
        self.calls.append((method, params, timeout_seconds))
        value = self.responses[method]
        if isinstance(value, BaseException):
            raise value
        return response_model.model_validate(value)


def _bare_runtime(responses):
    runtime = object.__new__(HarnessRuntime)
    runtime.session_id = SESSION
    runtime.subagent_child_id = None
    runtime.current_run = None
    runtime.client = _FakeClient(responses)
    runtime.service = SimpleNamespace(
        settings=SimpleNamespace(harness_native_state_enabled=True),
        policy=SimpleNamespace(is_trial=False))
    return runtime


def test_runtime_native_state_reads_only_the_exact_owned_session():
    # HarnessRuntime uses the live clock for the freshness decision.
    now = int(time.time() * 1000)
    runtime = _bare_runtime({
        "workspace/jobs-state": _jobs(observedAt=now, jobs=[JOB]),
        "workspace/terminal-state": _terminals(observedAt=now, terminals=[TERMINAL]),
    })
    value = asyncio.run(runtime.native_state())
    assert value["session_id"] == SESSION and value["available"] is True
    assert runtime.client.calls == [
        ("workspace/jobs-state", {"sessionId": SESSION}, 30),
        ("workspace/terminal-state", {"sessionId": SESSION}, 30),
    ]


@pytest.mark.parametrize("jobs_response,code,status", [
    (_jobs(sessionId="foreign-session"), "NATIVE_STATE_RECEIPT_INVALID", 502),
    (_jobs(observedAt=NOW - 60_000), "NATIVE_STATE_RECEIPT_INVALID", 502),
    ({"schema": "workspace-jobs-state/v1"}, "NATIVE_STATE_RECEIPT_INVALID", 502),
    (RuntimeError("Invalid jobs projection"), "NATIVE_STATE_RECEIPT_INVALID", 502),
    (_jobs(available=False), "NATIVE_STATE_UNAVAILABLE", 503),
    (RuntimeError("transport closed"), "NATIVE_STATE_UNAVAILABLE", 503),
])
def test_runtime_native_state_maps_untrusted_receipts_explicitly(
        jobs_response, code, status):
    runtime = _bare_runtime({
        "workspace/jobs-state": jobs_response,
        "workspace/terminal-state": _terminals(),
    })
    with pytest.raises(AppError) as error:
        asyncio.run(runtime.native_state())
    assert error.value.status == status
    assert error.value.code == code


def test_runtime_native_state_refuses_non_idle_disabled_or_missing_client():
    runtime = _bare_runtime({})
    runtime.subagent_child_id = "child"
    with pytest.raises(AppError) as error:
        asyncio.run(runtime.native_state())
    assert error.value.status == 409 and error.value.code == "NATIVE_STATE_SESSION_BUSY"
    assert runtime.client.calls == []

    runtime = _bare_runtime({})
    runtime.service.settings.harness_native_state_enabled = False
    with pytest.raises(AppError) as error:
        asyncio.run(runtime.native_state())
    assert error.value.status == 409 and error.value.code == "NATIVE_STATE_SESSION_BUSY"
    assert runtime.client.calls == []

    runtime = _bare_runtime({})
    runtime.client = None
    with pytest.raises(AppError) as error:
        asyncio.run(runtime.native_state())
    assert error.value.status == 503 and error.value.code == "NATIVE_STATE_RUNTIME_UNAVAILABLE"


# ---------------------------------------------------------------------------
# Product API through the existing session actor reservation.
# ---------------------------------------------------------------------------

class NativeStateRuntime(FakeRuntime):
    """Fake Node seam returning a validated status projection; never a model."""

    failure = None
    session_override = None
    # Runs inside the native read, like a concurrent archive/session rotation.
    mutator = None
    # Simulates a process that client.close() could not prove exited.
    reap_failure = None
    # Scope a simulated failure to one conversation when other runtimes must
    # stay healthy (for example during idle-actor eviction).
    failure_conversation = None
    # Simulates a close that raises before the process can be handed back.
    close_failure = None
    # Only an explicitly exited exact process may release a host fence.
    process_exited = True
    constructed = 0
    value = {
        "schema": "harness-native-state/v1", "source_commit": PINNED_COMMIT,
        "session_id": SESSION, "observed_at": NOW, "available": True,
        "live_only": True, "completion_evidence": "none",
        "jobs": [{k: v for k, v in JOB.items()}], "terminals": [],
        "live_jobs": 1, "live_terminals": 0, "execution_enabled": False,
    }

    def __init__(self, service, conversation_id, config, approve, emit):
        type(self).constructed += 1
        super().__init__(service, conversation_id, config, approve, emit)
        self.session_id = type(self).session_override or config.get("native_session_id")
        # Exact process identity captured by the host fence.  Each runtime gets
        # a distinct token so a replacement cannot inherit an exit proof.
        self.owned_process = object()

    async def close(self):
        if type(self).close_failure is not None:
            raise type(self).close_failure

    async def native_state(self):
        if type(self).failure is not None:
            raise type(self).failure
        if type(self).mutator is not None:
            type(self).mutator(self.service, self.conversation_id)
        return dict(type(self).value)

    def require_process_reaped(self):
        # A live executor must surface as an explicit unavailability; the actor
        # must never convert an unproven close into a successful state read.
        scoped = type(self).failure_conversation
        if scoped is not None and scoped != self.conversation_id:
            return
        if not type(self).process_exited:
            raise AppError(409, "MEMORY_EXECUTOR_STILL_RUNNING",
                           "执行进程尚未确认退出，记忆未提交")
        if type(self).reap_failure is not None:
            raise type(self).reap_failure


def _settings(tmp_path):
    return Settings(data_dir=tmp_path, provider_settings="",
                    origins=("http://testserver",),
                    mcp_hosts=("localhost", "127.0.0.1"),
                    idle_seconds=60, approval_seconds=3,
                    runtime_type="harness", harness_native_state_enabled=True)


@pytest.fixture
def native_env(tmp_path):
    NativeStateRuntime.failure = None
    NativeStateRuntime.session_override = None
    NativeStateRuntime.mutator = None
    NativeStateRuntime.reap_failure = None
    NativeStateRuntime.failure_conversation = None
    NativeStateRuntime.close_failure = None
    NativeStateRuntime.process_exited = True
    NativeStateRuntime.constructed = 0
    app = create_app(_settings(tmp_path), runtime_factory=NativeStateRuntime)
    with TestClient(app) as client:
        service = app.state.service
        service.create_user({"username": "admin", "display_name": "admin",
                             "password": PASSWORD, "role": "admin"})
        login(client)
        yield client, service


def _bind_session(service, cid) -> None:
    """Bind a seeded native session the way every product path does.

    A resumable session id only exists after a successful Harness turn, and the
    conversation's persistent memory snapshot is initialized before that turn
    (``conversation_fork`` does the same before binding a forked session). The
    legacy snapshot migration deliberately rotates and clears any older native
    session, so seeding the id onto an uninitialized scope would make the first
    runtime configuration mutate the conversation and invalidate the very
    session the caller seeded -- a state the product never produces.
    """
    owner = service.require("conversations", cid)["user_id"]
    service.memory.initialize(owner, cid)
    service.db.execute("UPDATE conversations SET harness_session_id=? WHERE id=?",
                       (SESSION, cid))


def _seed_session(client, service) -> str:
    cid = conversation(client)["id"]
    _bind_session(service, cid)
    return cid


def _path(cid: str) -> str:
    return f"/api/v1/conversations/{cid}/native-state"


def test_native_state_is_disabled_by_default(client):
    cid = conversation(client)["id"]
    assert client.get(_path(cid)).status_code == 404


def test_native_state_requires_owner_exact_session_and_idle_conversation(native_env):
    client, service = native_env
    cid = conversation(client)["id"]
    not_ready = client.get(_path(cid))
    assert not_ready.status_code == 409
    assert _error(not_ready) == "NATIVE_STATE_SESSION_NOT_READY"

    _bind_session(service, cid)
    response = client.get(_path(cid))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["session_id"] == SESSION and body["available"] is True
    assert body["completion_evidence"] == "none"
    assert body["live_jobs"] == 1 and body["live_terminals"] == 0
    assert response.headers["cache-control"] == "no-store"
    # A healthy close/reap leaves no host-level fence behind.
    assert cid not in service.manager.native_runtime_fences

    service.create_user({"username": "other", "display_name": "other",
                         "password": PASSWORD, "role": "member"})
    login(client, "other")
    assert client.get(_path(cid)).status_code == 404
    login(client)

    service.db.execute("UPDATE conversations SET archived=1 WHERE id=?", (cid,))
    busy = client.get(_path(cid))
    assert busy.status_code == 409
    assert _error(busy) == "NATIVE_STATE_SESSION_BUSY"


def test_native_state_shares_the_existing_maintenance_reservation(native_env):
    client, service = native_env
    cid = _seed_session(client, service)
    # This is the same slot used by Goal/Team state maintenance and fenced by
    # archive/memory/run changes. Presence alone must reject a second reader.
    service.manager.goal_requests[cid] = object()
    try:
        busy = client.get(_path(cid))
        assert busy.status_code == 409
        assert _error(busy) == "NATIVE_STATE_BUSY"
    finally:
        service.manager.goal_requests.pop(cid, None)
    assert client.get(_path(cid)).status_code == 200


def test_native_state_reports_unavailable_and_runtime_mismatch(native_env):
    client, service = native_env
    cid = _seed_session(client, service)
    NativeStateRuntime.failure = AppError(
        503, "NATIVE_STATE_UNAVAILABLE", "native state unavailable")
    unavailable = client.get(_path(cid))
    assert unavailable.status_code == 503
    assert _error(unavailable) == "NATIVE_STATE_UNAVAILABLE"

    NativeStateRuntime.failure = AppError(
        502, "NATIVE_STATE_RECEIPT_INVALID", "native state receipt invalid")
    invalid = client.get(_path(cid))
    assert invalid.status_code == 502
    assert _error(invalid) == "NATIVE_STATE_RECEIPT_INVALID"

    NativeStateRuntime.failure = None
    NativeStateRuntime.session_override = "workspace-foreign"
    mismatch = client.get(_path(cid))
    assert mismatch.status_code == 503
    assert _error(mismatch) == "NATIVE_STATE_RUNTIME_UNAVAILABLE"
    NativeStateRuntime.session_override = None


def test_native_state_requires_usable_memory_and_assistant(native_env):
    client, service = native_env
    cid = _seed_session(client, service)
    assistant_id = service.require("conversations", cid)["assistant_id"]
    # A pending memory mutation fences the read before any runtime is opened.
    service.db.execute(
        "UPDATE conversation_memory_scopes SET mutation_id='mutation-1' "
        "WHERE conversation_id=?", (cid,))
    try:
        memory_busy = client.get(_path(cid))
        assert memory_busy.status_code == 409
        assert _error(memory_busy) == "MEMORY_BUSY"
    finally:
        service.db.execute(
            "UPDATE conversation_memory_scopes SET mutation_id=NULL "
            "WHERE conversation_id=?", (cid,))
    # A revoked assistant is explicitly unavailable, not an empty registry.
    service.db.execute("UPDATE assistants SET enabled=0 WHERE id=?", (assistant_id,))
    revoked = client.get(_path(cid))
    assert revoked.status_code == 403
    assert _error(revoked) == "ASSISTANT_UNAVAILABLE"
    assert "jobs" not in revoked.json()
    assert NativeStateRuntime.constructed == 0
    service.db.execute("UPDATE assistants SET enabled=1 WHERE id=?", (assistant_id,))
    assert client.get(_path(cid)).status_code == 200


def test_native_state_rejects_exact_session_change_during_read(native_env):
    client, service = native_env
    cid = _seed_session(client, service)

    def rotate_session(service, conversation_id):
        # Another maintenance write changes the exact native session while the
        # read is in flight; the observation must not be returned as current.
        service.db.execute("UPDATE conversations SET harness_session_id=? WHERE id=?",
                           ("workspace-other", conversation_id))

    NativeStateRuntime.mutator = rotate_session
    changed = client.get(_path(cid))
    assert changed.status_code == 409
    assert _error(changed) == "NATIVE_STATE_SESSION_CHANGED"
    assert service.require("conversations", cid)["harness_session_id"] == "workspace-other"


def test_native_state_keeps_unproven_process_exit_explicitly_unavailable(native_env):
    client, service = native_env
    cid = _seed_session(client, service)
    NativeStateRuntime.reap_failure = AppError(
        409, "MEMORY_EXECUTOR_STILL_RUNNING", "执行进程尚未确认退出，记忆未提交")
    response = client.get(_path(cid))
    # A close/reap the host cannot prove must fail closed; it must never be
    # reported as a successful empty registry.
    assert response.status_code == 409
    assert _error(response) == "MEMORY_EXECUTOR_STILL_RUNNING"
    assert "jobs" not in response.json() and "terminals" not in response.json()


# ---------------------------------------------------------------------------
# Actual pinned dsh profile and child: no model request.
# ---------------------------------------------------------------------------

def test_real_product_native_state_reads_empty_live_registries_without_model(
        tmp_path, model_server):
    node, source = os.getenv("HARNESS_TEST_NODE"), os.getenv("HARNESS_TEST_SOURCE")
    if not node or not source:
        pytest.skip("requires pinned Node Harness")
    base, requests = model_server
    settings = image_fixture_settings(tmp_path, node, source, base)
    settings.harness_native_state_enabled = True
    app = create_app(settings)
    with TestClient(app) as client:
        service = app.state.service
        service.create_user({"username": "admin", "display_name": "admin",
                             "password": PASSWORD, "role": "admin"})
        login(client)
        cid = conversation(client)["id"]
        workspace = settings.data_dir / "workspaces" / cid
        private = settings.data_dir / "harness" / cid
        workspace.mkdir(parents=True, exist_ok=True)
        # Seed the same resumable official session the product reconnect path
        # expects; the host resumes it without sending a prompt.
        seeded = _seed_balanced_session(private / "sessions", SESSION, workspace)
        _bind_session(service, cid)

        response = client.get(_path(cid))
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["session_id"] == SESSION
        assert body["available"] is True and body["live_only"] is True
        assert body["completion_evidence"] == "none"
        assert body["jobs"] == [] and body["terminals"] == []
        assert body["live_jobs"] == 0 and body["live_terminals"] == 0
        assert body["execution_enabled"] is False
        assert len(requests) == 0
        assert sorted((private / "sessions").glob("*/*/session.v*.jsonl")) == [seeded]

    # A restart reads the same exact session again, still without a model call.
    with TestClient(create_app(settings)) as client:
        login(client)
        response = client.get(_path(cid))
        assert response.status_code == 200, response.text
        assert response.json()["session_id"] == SESSION
        assert response.json()["jobs"] == [] and response.json()["terminals"] == []
        assert len(requests) == 0

def test_controller_native_state_unproven_reap_blocks_reentry(native_env):
    client, service = native_env
    cid = _seed_session(client, service)
    NativeStateRuntime.reap_failure = AppError(409, 'MEMORY_EXECUTOR_STILL_RUNNING', 'unproven close')
    first = client.get(_path(cid))
    assert first.status_code == 409
    assert NativeStateRuntime.constructed == 1
    second = client.get(_path(cid))
    assert second.status_code == 409
    assert NativeStateRuntime.constructed == 1, 'A second runtime was constructed before prior exit was proven'


# ---------------------------------------------------------------------------
# Same-host reaping fence: no replacement process until exact exit proof.
# ---------------------------------------------------------------------------

def _install_unproven_fence(client, service) -> str:
    cid = _seed_session(client, service)
    NativeStateRuntime.reap_failure = AppError(
        409, "MEMORY_EXECUTOR_STILL_RUNNING", "unproven close")
    NativeStateRuntime.failure_conversation = cid
    first = client.get(_path(cid))
    assert first.status_code == 409
    assert NativeStateRuntime.constructed == 1
    assert cid in service.manager.native_runtime_fences
    return cid


def test_fence_blocks_normal_run_and_survives_flag_transition(native_env):
    client, service = native_env
    cid = _install_unproven_fence(client, service)

    # The read-only feature flag is not the fence. Disabling it must not admit
    # a normal run into a replacement native process.
    service.settings.harness_native_state_enabled = False
    started = send(client, cid, "after fence", request_id="fence-run-1")
    run = poll(client, started["run_id"])
    assert run["status"] == "failed"
    assert run["error_code"] == "EXECUTION_RUNTIME_UNCLEAN"
    assert NativeStateRuntime.constructed == 1

    service.settings.harness_native_state_enabled = True
    repeated = client.get(_path(cid))
    assert repeated.status_code == 409
    assert _error(repeated) == "EXECUTION_RUNTIME_UNCLEAN"
    assert NativeStateRuntime.constructed == 1


def test_fence_blocks_context_maintenance_path(native_env):
    client, service = native_env
    cid = _install_unproven_fence(client, service)
    response = client.post(f"/api/v1/conversations/{cid}/context/refresh")
    assert response.status_code == 409
    assert _error(response) == "EXECUTION_RUNTIME_UNCLEAN"
    assert NativeStateRuntime.constructed == 1


def test_fence_survives_idle_actor_removal(native_env):
    client, service = native_env
    cid = _install_unproven_fence(client, service)
    service.settings.max_active_sessions = 1

    # A second conversation forces capacity eviction of the idle actor that
    # used to own the fenced runtime; the manager-level fence must survive.
    other = _seed_session(client, service)
    assert client.get(_path(other)).status_code == 200
    assert NativeStateRuntime.constructed == 2
    assert cid not in service.manager.actors
    assert cid in service.manager.native_runtime_fences

    blocked = client.get(_path(cid))
    assert blocked.status_code == 409
    assert _error(blocked) == "EXECUTION_RUNTIME_UNCLEAN"
    assert NativeStateRuntime.constructed == 2


def test_fence_retained_when_close_failure_cannot_prove_exit(native_env):
    client, service = native_env
    cid = _seed_session(client, service)
    NativeStateRuntime.close_failure = RuntimeError("synthetic close failure")
    NativeStateRuntime.process_exited = False

    first = client.get(_path(cid))
    # A close that raises is not exit evidence; the first response stays the
    # existing explicit unavailability instead of an empty registry.
    assert first.status_code == 503
    assert _error(first) == "NATIVE_STATE_UNAVAILABLE"
    assert NativeStateRuntime.constructed == 1
    assert cid in service.manager.native_runtime_fences

    blocked = client.get(_path(cid))
    assert blocked.status_code == 409
    assert _error(blocked) == "EXECUTION_RUNTIME_UNCLEAN"
    assert NativeStateRuntime.constructed == 1

    # Only an explicit proof for the exact process releases the fence.
    NativeStateRuntime.close_failure = None
    NativeStateRuntime.process_exited = True
    cleaned = client.get(_path(cid))
    assert cleaned.status_code == 200, cleaned.text
    assert NativeStateRuntime.constructed == 2
    assert cid not in service.manager.native_runtime_fences


def test_fence_releases_only_for_the_exact_fenced_process(native_env):
    client, service = native_env
    cid = _install_unproven_fence(client, service)
    fence = service.manager.native_runtime_fences[cid]
    original = fence.runtime

    # The runtime's own reap check now passes, but a different process object
    # must not inherit that proof.
    NativeStateRuntime.reap_failure = None
    NativeStateRuntime.failure_conversation = None
    original.owned_process = object()
    changed = client.get(_path(cid))
    assert changed.status_code == 409
    assert _error(changed) == "EXECUTION_RUNTIME_UNCLEAN"
    assert NativeStateRuntime.constructed == 1

    # Restoring the exact captured process object lets the proof succeed and
    # admits a fresh runtime for the next read.
    original.owned_process = fence.process
    cleaned = client.get(_path(cid))
    assert cleaned.status_code == 200, cleaned.text
    assert NativeStateRuntime.constructed == 2
    assert cid not in service.manager.native_runtime_fences


# ---------------------------------------------------------------------------
# Ordinary close paths must also prove an actually spawned native process.
# These cases use only lightweight fakes: no Node child, model, job or PTY.
# ---------------------------------------------------------------------------

class _FenceRecorder:
    """Minimal manager surface used by ``SessionActor._close_runtime``."""

    def __init__(self):
        self.fenced = []

    def fence_native_runtime(self, conversation_id, runtime):
        self.fenced.append((conversation_id, runtime))


def _close_actor(manager, runtime) -> SessionActor:
    actor = object.__new__(SessionActor)
    actor.manager, actor.conversation_id, actor.runtime = (
        manager, "conversation", runtime)
    # This synthetic actor bypasses __init__; mirror its default claim state.
    actor.durable_claim = None
    actor.durable_runtime = None
    return actor


class _SpawnedRuntime:
    """A native runtime that published one exact child process identity."""

    def __init__(self, process, *, reap_error=None, reap_result=None,
                 close_error=None, replacement=None):
        self.owned_process = process
        self.reap_error, self.reap_result = reap_error, reap_result
        self.close_error, self.replacement = close_error, replacement
        self.reap_calls = 0

    async def close(self):
        if self.replacement is not None:
            self.owned_process = self.replacement
        if self.close_error is not None:
            raise self.close_error

    def require_process_reaped(self):
        self.reap_calls += 1
        if self.reap_error is not None:
            raise self.reap_error
        return self.reap_result


def test_ordinary_close_fences_spawned_process_without_exit_proof():
    # The controller counterexample: require_reaped=False must not discard a
    # previously spawned native process after close() merely returns.
    runtime = _SpawnedRuntime(object(), reap_error=AppError(
        409, "MEMORY_EXECUTOR_STILL_RUNNING", "synthetic live process"))
    manager = _FenceRecorder()
    actor = _close_actor(manager, runtime)
    with pytest.raises(AppError) as error:
        asyncio.run(actor._close_runtime(require_reaped=False))
    assert error.value.code == "MEMORY_EXECUTOR_STILL_RUNNING"
    assert manager.fenced == [("conversation", runtime)]
    assert runtime.reap_calls == 1
    assert actor.runtime is None


@pytest.mark.parametrize("require_reaped", [False, True])
def test_spawned_process_with_exit_proof_closes_without_fence(require_reaped):
    runtime = _SpawnedRuntime(object())
    manager = _FenceRecorder()
    actor = _close_actor(manager, runtime)
    asyncio.run(actor._close_runtime(require_reaped=require_reaped))
    assert runtime.reap_calls == 1
    assert manager.fenced == []
    assert actor.runtime is None


def test_spawned_process_with_missing_reap_check_is_fenced():
    class Runtime:
        owned_process = object()

        async def close(self):
            pass

    runtime = Runtime()
    manager = _FenceRecorder()
    with pytest.raises(AppError) as error:
        asyncio.run(_close_actor(manager, runtime)._close_runtime(
            require_reaped=False))
    assert error.value.code == "EXECUTION_RUNTIME_UNCLEAN"
    assert manager.fenced == [("conversation", runtime)]


def test_spawned_process_with_false_reap_result_is_fenced():
    runtime = _SpawnedRuntime(object(), reap_result=False)
    manager = _FenceRecorder()
    with pytest.raises(AppError) as error:
        asyncio.run(_close_actor(manager, runtime)._close_runtime(
            require_reaped=False))
    assert error.value.code == "EXECUTION_RUNTIME_UNCLEAN"
    assert manager.fenced == [("conversation", runtime)]


def test_async_reap_check_is_not_accepted_as_proof():
    class Runtime:
        owned_process = object()

        async def close(self):
            pass

        def require_process_reaped(self):
            return asyncio.sleep(0)

    runtime = Runtime()
    manager = _FenceRecorder()
    with pytest.raises(AppError) as error:
        asyncio.run(_close_actor(manager, runtime)._close_runtime(
            require_reaped=False))
    assert error.value.code == "EXECUTION_RUNTIME_UNCLEAN"
    assert manager.fenced == [("conversation", runtime)]


def test_spawned_process_close_error_is_fenced():
    runtime = _SpawnedRuntime(
        object(), close_error=RuntimeError("synthetic close failure"))
    manager = _FenceRecorder()
    with pytest.raises(RuntimeError):
        asyncio.run(_close_actor(manager, runtime)._close_runtime(
            require_reaped=False))
    assert manager.fenced == [("conversation", runtime)]


@pytest.mark.parametrize("require_reaped", [False, True])
def test_runtime_that_never_spawned_is_not_fenced_or_given_a_receipt(
        require_reaped):
    class Runtime:
        owned_process = None

        def __init__(self):
            self.reap_calls = 0

        async def close(self):
            pass

        def require_process_reaped(self):
            self.reap_calls += 1
            raise AppError(409, "MEMORY_EXECUTOR_STILL_RUNNING",
                           "must not be consulted for a no-spawn runtime")

    runtime = Runtime()
    manager = _FenceRecorder()
    asyncio.run(_close_actor(manager, runtime)._close_runtime(
        require_reaped=require_reaped))
    assert runtime.reap_calls == 0
    assert manager.fenced == []


def test_no_spawn_close_failure_is_not_fenced():
    class Runtime:
        owned_process = None

        async def close(self):
            raise RuntimeError("synthetic close failure")

        def require_process_reaped(self):
            raise AssertionError("no process receipt may be invented")

    manager = _FenceRecorder()
    with pytest.raises(RuntimeError):
        asyncio.run(_close_actor(manager, Runtime())._close_runtime(
            require_reaped=False))
    assert manager.fenced == []


def test_legacy_sdk_close_keeps_previous_behavior():
    class Legacy:
        async def close(self):
            pass

    manager = _FenceRecorder()
    asyncio.run(_close_actor(manager, Legacy())._close_runtime(
        require_reaped=False))
    assert manager.fenced == []

    class BrokenLegacy:
        async def close(self):
            raise RuntimeError("legacy close failure")

    with pytest.raises(RuntimeError):
        asyncio.run(_close_actor(manager, BrokenLegacy())._close_runtime(
            require_reaped=False))
    assert manager.fenced == []


def test_ordinary_close_rejects_process_replacement_and_keeps_identity():
    process, replacement = object(), object()
    # close() succeeds and even publishes a different process; a passing check
    # for the replacement must not transfer proof to it.
    runtime = _SpawnedRuntime(process, replacement=replacement)
    manager = RunManager(SimpleNamespace())
    with pytest.raises(AppError) as error:
        asyncio.run(_close_actor(manager, runtime)._close_runtime(
            require_reaped=False))
    assert error.value.code == "EXECUTION_RUNTIME_UNCLEAN"
    fence = manager.native_runtime_fences["conversation"]
    assert fence.runtime is runtime
    assert fence.process is process


def test_fence_releases_only_for_the_exact_fenced_process():
    process = object()
    runtime = _SpawnedRuntime(process, reap_error=AppError(
        409, "MEMORY_EXECUTOR_STILL_RUNNING", "synthetic live process"))
    manager = RunManager(SimpleNamespace())
    manager.fence_native_runtime("conversation", runtime)

    with pytest.raises(AppError) as blocked:
        manager.require_native_runtime_clear("conversation")
    assert blocked.value.code == "EXECUTION_RUNTIME_UNCLEAN"

    # The check now passes, but a replacement process must not inherit proof.
    runtime.reap_error = None
    runtime.owned_process = object()
    with pytest.raises(AppError) as changed:
        manager.require_native_runtime_clear("conversation")
    assert changed.value.code == "EXECUTION_RUNTIME_UNCLEAN"

    runtime.owned_process = process
    manager.require_native_runtime_clear("conversation")
    assert "conversation" not in manager.native_runtime_fences


@pytest.mark.parametrize("receipt", [False, 0, 1, "yes", {}])
def test_fence_recovery_rejects_non_receipt_result(receipt):
    process = object()
    runtime = _SpawnedRuntime(process, reap_result=receipt)
    manager = RunManager(SimpleNamespace())
    manager.fence_native_runtime("conversation", runtime)
    with pytest.raises(AppError):
        manager.require_native_runtime_clear("conversation")
    assert manager.native_runtime_fences["conversation"].process is process
    runtime.reap_result = None
    manager.require_native_runtime_clear("conversation")


def test_fence_recovery_rejects_identity_changed_during_check():
    process = object()
    runtime = _SpawnedRuntime(process)
    manager = RunManager(SimpleNamespace())
    manager.fence_native_runtime("conversation", runtime)
    def replace_during_check():
        runtime.owned_process = object()
    runtime.require_process_reaped = replace_during_check
    with pytest.raises(AppError):
        manager.require_native_runtime_clear("conversation")
    assert manager.native_runtime_fences["conversation"].process is process


def test_fence_recovery_rejects_future_receipt():
    async def check():
        runtime = _SpawnedRuntime(object())
        manager = RunManager(SimpleNamespace())
        manager.fence_native_runtime("conversation", runtime)
        future = asyncio.get_running_loop().create_future()
        runtime.reap_result = future
        with pytest.raises(AppError):
            manager.require_native_runtime_clear("conversation")
        assert "conversation" in manager.native_runtime_fences
        future.cancel()
    asyncio.run(check())
