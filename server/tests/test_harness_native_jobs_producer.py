"""P2-003af: real official Jobs producer on an isolated product Harness host.

This test starts the actual product application, the actual ``SessionActor`` /
``HarnessRuntime`` and the pinned official Node Harness.  A test-only Cordis
plugin is appended to the generated product profile; it uses the official
owner-scoped ``jobs-local`` registry (``ctx.jobs``) to start exactly one
bounded native child.  The product's real ``workspace/jobs-state`` RPC is then
read through the native-state runtime method and, where the test needs the
product maintenance wrapper, through the real HTTP endpoint.

The test-only producer is unavailable by default: production
``write_profile`` never mounts it, the plugin validates an exact config, and it
spawns only the fixed, token-carrying fixture child with a bounded lifetime.  It
does not expose an RPC or tool, start a shell/PTY, call a model or network, or
release a durable writer claim from job status.

Exact entrypoint::

    cd server
    TMPDIR=/media/data3/dengkw/acceptance/kaiwu-parity-jobs-actual-producer-20261201/pytest \
    HARNESS_TEST_NODE=/media/data3/dengkw/projects/open-claude-code/.runtime/harness-toolchain/node-v24.9.0-linux-x64/bin/node \
    HARNESS_TEST_SOURCE=/media/data3/dengkw/projects/open-claude-code/.runtime/third_party/deepseek-harness \
    python -m pytest tests/test_harness_native_jobs_producer.py -q

Evidence limits are recorded in
``docs/evidence/KAIWU_JOBS_ACTUAL_PRODUCER_2026-12-01.md``.
"""
from __future__ import annotations

import inspect
import json
import os
import secrets
import sys
import time
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import harness.profile as profile_module
from app.harness_native_state import JobsStateReceipt
from app.main import create_app
from app.native_jobs_admission import TABLE
from app.native_jobs_deployment_mode import (
    MigrationApproval,
    NativeJobsDeploymentMode,
    initialize_schema,
)
from supervisor_exit_evidence import (
    IdentityError,
    NotOwnedError,
    ObservedState,
    ProcessIdentity,
    capture_identity,
    child_subreaper,
    evaluate_stop_proof,
    observe,
    terminate_owned,
)
from test_api import PASSWORD, conversation, login
from test_harness_jobs_terminal_runtime import SESSION, _bind_session, _path
from test_harness_native_state_child import _seed_balanced_session
from test_harness_real_runtime import image_fixture_settings, model_server  # noqa: F401

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="exact /proc process identity evidence is Linux-only",
)

TESTS = Path(__file__).resolve().parent
FIXTURES = TESTS / "fixtures"
CHILD = FIXTURES / "native_jobs_child_fixture.py"
PRODUCER = FIXTURES / "p2_003af_jobs_producer_fixture.mts"
PRODUCER_ID = "p2-003af-test-only-jobs-producer"
FIXTURE_LABEL = "p2-003af bounded fixture job"


def _pinned():
    node, source = os.environ.get("HARNESS_TEST_NODE"), os.environ.get("HARNESS_TEST_SOURCE")
    if not node or not source:
        pytest.skip("requires pinned Node Harness")
    return node, source


def _entry(control: Path, mode: str, lifetime: float, token: str) -> dict:
    return {
        "id": PRODUCER_ID,
        "name": str(PRODUCER),
        "config": {
            "cancelDelayMs": 1000,
            "childScript": str(CHILD),
            "controlDir": str(control),
            "label": FIXTURE_LABEL,
            "lifetimeSeconds": lifetime,
            "mode": mode,
            "python": str(Path(sys.executable).resolve()),
            "sessionId": SESSION,
            "token": token,
        },
    }


def _install_profile_hook(monkeypatch, state: dict) -> None:
    """Append the test-only entry after production ``write_profile`` succeeds.

    The production function is unchanged and never references this entry.
    """
    original = profile_module.write_profile

    def wrapper(**kwargs):
        result = original(**kwargs)
        if (not state["inject"] or kwargs.get("jobs_state") is not True
                or kwargs.get("session_id") != SESSION):
            return result
        profile = (Path(kwargs["profile_root"]) / "profiles" / "workspace"
                   / "cordis.patch.yml")
        operations = json.loads(profile.read_text(encoding="utf-8"))
        if (not isinstance(operations, list) or len(operations) != 1
                or not isinstance(operations[0], dict)
                or not isinstance(operations[0].get("insert"), list)):
            raise RuntimeError("unexpected generated profile shape")
        entries = operations[0]["insert"]
        if any(entry.get("id") == PRODUCER_ID for entry in entries):
            raise RuntimeError("production profile unexpectedly mounts the test-only producer")
        startup = next(i for i, entry in enumerate(entries) if entry.get("id") == "sdk-app-startup")
        entries.insert(startup, state["entry"])
        temporary = profile.with_name("cordis.patch.yml.p2-003af")
        temporary.write_text(json.dumps(operations), encoding="utf-8")
        os.chmod(temporary, 0o600)
        os.replace(temporary, profile)
        return result

    monkeypatch.setattr(profile_module, "write_profile", wrapper)


@contextmanager
def _product_host(tmp_path, monkeypatch, model_server_value, *, mode, lifetime,
                  durable=False):
    node, source = _pinned()
    base, requests = model_server_value
    control = tmp_path / "producer"
    token = secrets.token_hex(16)
    state = {"inject": True, "entry": _entry(control, mode, lifetime, token)}
    _install_profile_hook(monkeypatch, state)
    settings = image_fixture_settings(tmp_path, node, source, base)
    settings.harness_native_state_enabled = True
    if durable:
        settings.native_jobs_deployment_mode = "durable"
    app = create_app(settings)
    created = []
    with TestClient(app) as client:
        service = app.state.service
        original_factory = service.manager.runtime_factory

        def factory(*args, **kwargs):
            runtime = original_factory(*args, **kwargs)
            created.append(runtime)
            return runtime

        service.manager.runtime_factory = factory
        service.create_user({"username": "admin", "display_name": "admin",
                             "password": PASSWORD, "role": "admin"})
        login(client)
        cid = conversation(client)["id"]
        workspace = settings.data_dir / "workspaces" / cid
        private = settings.data_dir / "harness" / cid
        workspace.mkdir(parents=True, exist_ok=True)
        _seed_balanced_session(private / "sessions", SESSION, workspace)
        _bind_session(service, cid)
        if durable:
            initialize_schema(service.db)
            deployment = NativeJobsDeploymentMode(service.db, enabled=True)
            deployment.bootstrap_legacy(MigrationApproval(
                operator="test", evidence="isolated",
                legacy_runtime_creation_fenced=True))
            deployment.migrate_to_durable(MigrationApproval(
                operator="test", evidence="isolated", expected_revision=1,
                legacy_runtime_creation_fenced=True))
        yield SimpleNamespace(
            client=client, service=service, cid=cid, control=control,
            state=state, created=created, requests=requests, token=token,
            settings=settings)


@pytest.fixture(autouse=True)
def owned_children(tmp_path):
    """Make the test process the subreaper and prove its owned children stop."""
    identities: list[ProcessIdentity] = []
    with child_subreaper():
        yield identities
        # Recover any identity a failed assertion had not captured yet.  Stay
        # inside the subreaper window so a reparented child is reaped by this
        # exact PID rather than an unrelated PID 1.  ``child.json`` is
        # published synchronously at spawn time, before registration could fail.
        controls = sorted(
            [*tmp_path.rglob("started.json"), *tmp_path.rglob("child.json")])
        for started in controls:
            try:
                payload = json.loads(started.read_text(encoding="utf-8"))
                if payload.get("childPid") is None:
                    continue
                identity = capture_identity(payload["childPid"], payload["token"])
            except (OSError, ValueError, KeyError, TypeError, IdentityError,
                    NotOwnedError):
                continue
            if identity not in identities:
                identities.append(identity)
        for identity in identities:
            try:
                terminate_owned(identity)
            except NotOwnedError:
                pass
        if identities:
            proof = evaluate_stop_proof(identities)
            assert proof.proven, proof.reasons


def _wait_started(control: Path, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            payload = json.loads((control / "started.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            failed = control / "failed.json"
            if failed.exists():
                pytest.fail(f"test-only producer failed: {failed.read_text(encoding='utf-8')}")
            time.sleep(0.02)
            continue
        if payload.get("jobId") is None or payload.get("childPid") is None:
            pytest.fail(f"test-only producer published no exact child: {payload}")
        return payload
    pytest.fail("test-only producer did not start a job")


def _wait_json(path: Path, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            time.sleep(0.02)
    pytest.fail(f"fixture control file was not published: {path}")


def _capture(started: dict, owned: list[ProcessIdentity]) -> ProcessIdentity:
    identity = capture_identity(started["childPid"], started["token"])
    assert observe(identity).state is ObservedState.ALIVE
    owned.append(identity)
    return identity


def _ensure(client, service, cid):
    actor = client.portal.call(service.manager.actor_for, cid)
    client.portal.call(actor.ensure_runtime)
    return actor


def _native_state(client, actor):
    return client.portal.call(actor.runtime.native_state)


def _wait_job(client, actor, statuses, timeout: float = 25.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = _native_state(client, actor)
        jobs = last.get("jobs", [])
        if len(jobs) == 1 and jobs[0].get("status") in statuses:
            return last
        time.sleep(0.05)
    pytest.fail(f"job did not reach {sorted(statuses)}; last={last}")


def _close(client, actor) -> None:
    client.portal.call(partial(actor._close_runtime, require_reaped=True))


def test_product_endpoint_reads_a_live_owner_job_then_an_empty_registry_is_not_process_exit(
        tmp_path, model_server, monkeypatch, owned_children):
    with _product_host(tmp_path, monkeypatch, model_server, mode="live",
                       lifetime=60.0) as host:
        actor = _ensure(host.client, host.service, host.cid)
        started = _wait_started(host.control)
        identity = _capture(started, owned_children)

        # Pre-warm the product actor so the real HTTP read deterministically sees
        # the officially started job.  The endpoint still performs its own
        # authorization, ensure and close.
        first = host.client.get(_path(host.cid))
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["available"] is True and body["live_only"] is True
        assert body["completion_evidence"] == "none"
        assert body["execution_enabled"] is False
        assert body["live_jobs"] == 1
        assert len(body["jobs"]) == 1
        job = body["jobs"][0]
        assert job["id"] == started["jobId"]
        assert job["kind"] == "p2-003af"
        assert job["label"] == FIXTURE_LABEL
        assert job["status"] == "running"
        assert job["startedAt"] >= 0
        assert job["output"] == {"total": 0, "earliest": 0}
        assert set(job) == {"id", "kind", "label", "status", "startedAt", "output"}

        authorization = _wait_json(host.control / "authorization.json")
        assert "belongs to another session" in authorization["foreignError"]
        assert authorization["foreignListLength"] == 0
        assert authorization["ownedListLength"] == 1
        assert len(host.created) == 1
        # The host Popen is reaped, but the detached job child is still ALIVE.
        assert host.created[0].require_process_reaped() is None
        assert observe(identity).state is ObservedState.ALIVE
        live_proof = evaluate_stop_proof([identity])
        assert live_proof.proven is False
        assert f"STILL_LIVE:{identity.pid}" in live_proof.reasons
        assert live_proof.scope == "sampled-owned-fixture-processes"
        assert live_proof.covers_all_writers is False
        assert _wait_json(host.control / "teardown.json")["teardown"] is True

        # A fresh product host with no test-only producer returns an empty live
        # registry while the exact prior child incarnation is still ALIVE.
        host.state["inject"] = False
        second = host.client.get(_path(host.cid))
        assert second.status_code == 200, second.text
        empty = second.json()
        assert empty["jobs"] == [] and empty["live_jobs"] == 0
        assert empty["completion_evidence"] == "none"
        assert len(host.created) == 2
        assert host.created[1].require_process_reaped() is None
        assert observe(identity).state is ObservedState.ALIVE
        assert evaluate_stop_proof([identity]).proven is False

        # A foreign user cannot read the owner's native state at all.
        host.service.create_user({"username": "other", "display_name": "other",
                                  "password": PASSWORD, "role": "user"})
        login(host.client, "other")
        foreign = host.client.get(_path(host.cid))
        assert foreign.status_code == 404, foreign.text
        assert foreign.json()["error"]["code"] == "NOT_FOUND"
        assert len(host.requests) == 0

    # Outside both hosts, the exact child remains the only live incarnation and
    # the product registry states are gone.
    assert observe(identity).state is ObservedState.ALIVE
    surviving = evaluate_stop_proof([identity])
    assert surviving.proven is False
    assert f"STILL_LIVE:{identity.pid}" in surviving.reasons
    assert terminate_owned(identity).state in (
        ObservedState.EXITED, ObservedState.PID_REUSED)
    proof = evaluate_stop_proof([identity])
    assert proof.proven is True
    assert proof.scope == "sampled-owned-fixture-processes"
    assert proof.covers_all_writers is False


def test_official_completion_and_registry_status_are_not_exact_process_exit(
        tmp_path, model_server, monkeypatch, owned_children):
    with _product_host(tmp_path, monkeypatch, model_server, mode="complete",
                       lifetime=6.0) as host:
        actor = _ensure(host.client, host.service, host.cid)
        started = _wait_started(host.control)
        identity = _capture(started, owned_children)
        view = _wait_job(host.client, actor, {"completed"})
        job = view["jobs"][0]
        assert job["status"] == "completed"
        assert job["finishedAt"] >= job["startedAt"]
        assert "fixture exit 0" in job["detail"]
        # The official completion is a registry status; the product view keeps
        # completion_evidence="none" and the test independently observes /proc.
        assert view["completion_evidence"] == "none"
        assert view["execution_enabled"] is False
        assert observe(identity).state is ObservedState.EXITED
        assert len(host.requests) == 0
        _close(host.client, actor)
        assert host.created[0].require_process_reaped() is None
    assert evaluate_stop_proof([identity]).proven is True


def test_official_registry_kill_settles_after_exact_child_stop(
        tmp_path, model_server, monkeypatch, owned_children):
    with _product_host(tmp_path, monkeypatch, model_server, mode="live",
                       lifetime=60.0) as host:
        actor = _ensure(host.client, host.service, host.cid)
        started = _wait_started(host.control)
        identity = _capture(started, owned_children)
        _wait_job(host.client, actor, {"running"})

        (host.control / "cancel").write_text("requested", encoding="utf-8")
        stopping = _wait_job(host.client, actor, {"stopping"})
        assert stopping["jobs"][0]["status"] == "stopping"
        assert "finishedAt" not in stopping["jobs"][0]
        assert "detail" not in stopping["jobs"][0]

        killed = _wait_job(host.client, actor, {"killed"})
        job = killed["jobs"][0]
        assert job["status"] == "killed"
        assert job["finishedAt"] >= job["startedAt"]
        assert "p2-003af-test-cancel" in job["detail"]
        assert killed["completion_evidence"] == "none"
        assert observe(identity).state is ObservedState.EXITED
        cancellation = _wait_json(host.control / "cancellation.json")
        assert cancellation["result"] == "requested"
        assert len(host.requests) == 0
        _close(host.client, actor)
        assert host.created[0].require_process_reaped() is None
    assert evaluate_stop_proof([identity]).proven is True


def test_job_status_does_not_release_the_durable_writer_claim(
        tmp_path, model_server, monkeypatch, owned_children):
    with _product_host(tmp_path, monkeypatch, model_server, mode="complete",
                       lifetime=6.0, durable=True) as host:
        actor = _ensure(host.client, host.service, host.cid)
        started = _wait_started(host.control)
        identity = _capture(started, owned_children)
        assert actor.durable_claim is not None
        active = host.service.db.one(
            f"SELECT generation,state FROM {TABLE} WHERE conversation_id=?",
            (host.cid,))
        assert active["state"] == "active", dict(active)

        view = _wait_job(host.client, actor, {"completed"})
        assert view["jobs"][0]["status"] == "completed"
        # The job has completed and the exact child has exited, but neither job
        # status nor the child's exit releases the durable runtime claim.
        assert observe(identity).state is ObservedState.EXITED
        still_active = host.service.db.one(
            f"SELECT generation,state FROM {TABLE} WHERE conversation_id=?",
            (host.cid,))
        assert still_active["state"] == "active", dict(still_active)
        assert actor.durable_claim is not None

        _close(host.client, actor)
        released = host.service.db.one(
            f"SELECT generation,state FROM {TABLE} WHERE conversation_id=?",
            (host.cid,))
        assert released["state"] == "released", dict(released)
        assert released["generation"] == active["generation"]
        assert actor.durable_claim is None
        assert host.created[0].require_process_reaped() is None
        assert len(host.requests) == 0
    assert evaluate_stop_proof([identity]).proven is True


def test_test_only_producer_is_explicit_isolated_and_unavailable_by_default():
    production = inspect.getsource(profile_module.write_profile)
    assert PRODUCER_ID not in production
    assert "p2_003af_jobs_producer_fixture" not in production
    assert "native_jobs_child_fixture" not in production
    assert '"tool-jobs"' not in production
    assert '"terminal-bash"' not in production
    # The production modules still mount only read-only registry services.
    assert '"jobs-local"' in production
    assert '"jobs/jobs-local"' in production
    assert '"terminal"' in production
    assert '"terminal/terminal"' in production

    source = PRODUCER.read_text(encoding="utf-8")
    assert "ctx.jobs.attachController" in source
    assert "ctx.jobs.start" in source
    assert "ctx.jobs.kill" in source
    assert "Object.keys(config).sort()" in source
    assert "TOKEN.test(config.token)" in source
    assert "basename(config.childScript) !== CHILD_NAME" in source
    assert "shell: false" in source
    for forbidden in (
        "ctx.tools.register", "server.handleRequest", "from 'node:http'",
        "from 'node:net'", "fetch(", "exec(", "execSync(", "shell: true",
        "native_jobs_writer", "NativeJobsWriterAdmission",
        "release_durable_claim",
    ):
        assert forbidden not in source

    child = CHILD.read_text(encoding="utf-8")
    for forbidden in (
        "import socket", "import urllib", "import subprocess", "os.system",
        "os.exec", "open(",
    ):
        assert forbidden not in child

    # The strict receipt model accepts the real product projection and rejects
    # a malformed lifecycle or a floating observation timestamp.
    jobs = JobsStateReceipt.model_validate({
        "schema": "workspace-jobs-state/v1",
        "sourceCommit": "fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159",
        "sessionId": SESSION, "liveOnly": True, "observedAt": 1,
        "available": True,
        "jobs": [{"id": "p2-003af-0123456789abcdef", "kind": "p2-003af",
                  "label": FIXTURE_LABEL, "status": "running", "startedAt": 1,
                  "output": {"total": 0, "earliest": 0}}],
    })
    assert len(jobs.jobs) == 1
    with pytest.raises(ValueError):
        JobsStateReceipt.model_validate({
            "schema": "workspace-jobs-state/v1",
            "sourceCommit": "fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159",
            "sessionId": SESSION, "liveOnly": True, "observedAt": 1,
            "available": True,
            "jobs": [{"id": "p2-003af-0123456789abcdef", "kind": "p2-003af",
                      "label": FIXTURE_LABEL, "status": "running",
                      "startedAt": 1, "finishedAt": 2,
                      "output": {"total": 0, "earliest": 0}}],
        })
