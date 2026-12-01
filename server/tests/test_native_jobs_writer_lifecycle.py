"""P2-003ad: parent SessionActor durable native Jobs writer lifecycle.

These tests use the real SQLite ``Database`` (WAL, ``BEGIN IMMEDIATE`` and
separate connections) and an injected runtime.  They never boot the Harness,
spawn a process or PTY, open a shell, call a model or touch customer data.  The
only state is a synthetic conversation id, marker/admission rows inside
``tmp_path`` and in-process sentinel objects used as the exact process identity.
"""
from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from app import native_jobs_admission as admission
from app import native_jobs_writer_lifecycle as lifecycle
from app.db import Database
from app.native_jobs_deployment_mode import (
    MODE_DURABLE,
    MODE_LEGACY,
    TABLE as MODE_TABLE,
    MigrationApproval,
    MigrationBlocked,
    NativeJobsDeploymentMode,
    initialize_schema,
    require_current_mode,
)
from app.native_jobs_runtime_gate import (
    ERROR_DURABLE_UNWIRED,
    ERROR_MISSING as GATE_MISSING,
)
from app.native_jobs_writer_lifecycle import (
    ERROR_CONFLICT,
    ERROR_MODE,
    ERROR_SCHEMA,
    ERROR_UNRESOLVED,
    acquire_durable_claim,
    release_durable_claim,
)
from app.runtime import RunManager, SessionActor
from app.security import AppError

CONVERSATION = "conversation-lifecycle"


class _Process:
    """Opaque exact process identity; no PID, handle or registry is used."""


class FakeRuntime:
    """Injected runtime with an explicit owned-process identity and proof."""

    def __init__(self, calls, *, owns_process=True, prove=True,
                 prove_result=None, connect_error=None, close_error=None):
        self.calls = calls
        self.owns_process = owns_process
        self.prove = prove
        self.prove_result = prove_result
        self.connect_error = connect_error
        self.close_error = close_error
        # Captured before close by the actor; close must not replace it.
        self.owned_process = _Process() if owns_process else None

    async def connect(self):
        self.calls.append("connect")
        if self.connect_error is not None:
            raise self.connect_error

    async def close(self):
        self.calls.append("close")
        if self.close_error is not None:
            raise self.close_error

    def require_process_reaped(self):
        self.calls.append("reaped")
        if not self.prove:
            raise AppError(409, "EXECUTION_RUNTIME_UNCLEAN",
                           "执行进程尚未确认退出")
        return self.prove_result


def open_database(path):
    # NORMAL keeps WAL, foreign-key and BEGIN IMMEDIATE semantics; these tests
    # exercise cross-connection atomicity, not power-loss fsync behaviour.
    return Database(path, synchronous="NORMAL")


def settings(mode=""):
    return SimpleNamespace(
        native_jobs_deployment_mode=mode,
        idle_seconds=60,
        max_active_sessions=4,
    )


def approval(expected_revision=None):
    return MigrationApproval(
        operator="lifecycle-operator",
        evidence="lifecycle-change-ticket",
        expected_revision=expected_revision,
        legacy_runtime_creation_fenced=True,
        durable_writer_creation_fenced=True,
    )


def bootstrap(db, mode=MODE_LEGACY):
    initialize_schema(db)
    store = NativeJobsDeploymentMode(db, enabled=True)
    store.bootstrap_legacy(approval())
    if mode == MODE_DURABLE:
        store.migrate_to_durable(approval(1))
    return store


def service_for(db, mode="", runtime_type="harness"):
    config = {
        "runtime_type": runtime_type,
        "fingerprint": "lifecycle-fingerprint",
        "mcp_inventory": [],
    }
    return SimpleNamespace(
        db=db,
        settings=settings(mode),
        runtime_config=lambda _conversation_id: dict(config),
    )


def raw_marker(db):
    return db.one(f"SELECT * FROM {MODE_TABLE} WHERE id=1")


def raw_admission(db, conversation_id=CONVERSATION):
    return db.one(
        f"SELECT conversation_id,generation,owner_token,host_instance,state,"
        f"created_at,updated_at,released_at FROM {admission.TABLE} "
        "WHERE conversation_id=?",
        (conversation_id,),
    )


def table_exists(db, name):
    return bool(db.all(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ))


def make_actor(db, mode, factory, conversation_id=CONVERSATION,
               runtime_type="harness"):
    manager = RunManager(
        service_for(db, mode, runtime_type), runtime_factory=factory)
    return SessionActor(manager, conversation_id)


async def stop_actor(actor):
    actor.queue.put_nowait(None)
    await asyncio.gather(actor.task, return_exceptions=True)


def test_durable_parent_claims_before_factory_and_releases_only_after_proof(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls, seen = [], []

        def factory(*_args):
            row = raw_admission(db)
            seen.append(None if row is None else (row["state"], row["generation"]))
            calls.append("factory")
            return FakeRuntime(calls)

        async def scenario():
            actor = make_actor(db, MODE_DURABLE, factory)
            try:
                await actor.ensure_runtime()
                assert seen == [("active", 1)]
                assert calls[:2] == ["factory", "connect"]

                await actor._close_runtime(require_reaped=False)
                assert calls[-1] == "reaped"
                row = raw_admission(db)
                assert row["state"] == "released"
                assert row["generation"] == 1

                # Reopening the conversation claims the next generation and
                # only then builds a second runtime.
                await actor.ensure_runtime()
                assert seen == [("active", 1), ("active", 2)]
                assert calls.count("factory") == 2
                assert calls.count("connect") == 2

                await actor._close_runtime(require_reaped=False)
                row = raw_admission(db)
                assert row["state"] == "released"
                assert row["generation"] == 2
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
    finally:
        db.close()


def test_unproven_exit_keeps_the_claim_and_blocks_every_retry(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []

        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls, prove=False)

        async def scenario():
            actor = make_actor(db, MODE_DURABLE, factory)
            try:
                await actor.ensure_runtime()
                with pytest.raises(AppError) as error:
                    await actor._close_runtime(require_reaped=False)
                assert error.value.code == "EXECUTION_RUNTIME_UNCLEAN"
                assert raw_admission(db)["state"] == "active"

                # The manager fence from the unproven close precedes the gate
                # and the factory on every later attempt.
                with pytest.raises(AppError) as blocked:
                    await actor.ensure_runtime()
                assert blocked.value.code == "EXECUTION_RUNTIME_UNCLEAN"
                assert calls.count("factory") == 1
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
    finally:
        db.close()


def test_factory_failure_never_releases_and_a_restart_is_refused(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []

        def factory(*_args):
            calls.append("factory")
            raise RuntimeError("factory boom")

        async def scenario():
            actor = make_actor(db, MODE_DURABLE, factory)
            try:
                with pytest.raises(RuntimeError):
                    await actor.ensure_runtime()
                assert raw_admission(db)["state"] == "active"

                # The same actor still holds the unadopted claim object.
                with pytest.raises(AppError) as blocked:
                    await actor.ensure_runtime()
                assert blocked.value.code == ERROR_UNRESOLVED
                assert calls.count("factory") == 1
            finally:
                await stop_actor(actor)

            # A new actor/manager has no in-memory state.  The durable active
            # row alone must refuse the retry before the factory (restart
            # semantics).
            restarted = make_actor(db, MODE_DURABLE, factory)
            try:
                with pytest.raises(AppError) as blocked:
                    await restarted.ensure_runtime()
                assert blocked.value.code == ERROR_CONFLICT
                assert calls.count("factory") == 1
            finally:
                await stop_actor(restarted)

        asyncio.run(scenario())
    finally:
        db.close()


def test_release_is_bound_to_the_exact_runtime_object(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        service = service_for(db, MODE_DURABLE)

        async def scenario():
            actor = make_actor(
                db, MODE_DURABLE, lambda *_args: FakeRuntime([]))
            try:
                claim = acquire_durable_claim(service, CONVERSATION, fence=2)
                actor.durable_claim = claim
                actor.durable_runtime = object()

                # A different runtime object cannot inherit the claim.
                await actor._release_durable_claim(object())
                assert raw_admission(db)["state"] == "active"

                await actor._release_durable_claim(actor.durable_runtime)
                assert raw_admission(db)["state"] == "released"
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
    finally:
        db.close()


def test_connect_failure_without_a_process_keeps_the_claim(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []

        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls, owns_process=False,
                               connect_error=AppError(503, "CONNECT", "connect"))

        async def scenario():
            actor = make_actor(db, MODE_DURABLE, factory)
            try:
                with pytest.raises(AppError):
                    await actor.ensure_runtime()
                assert raw_admission(db)["state"] == "active"

                # No owned process was ever observed, so a later close has no
                # exit proof and must not release the claim.
                await actor._close_runtime(require_reaped=False)
                assert raw_admission(db)["state"] == "active"
                assert "reaped" not in calls

                with pytest.raises(AppError) as blocked:
                    await actor.ensure_runtime()
                assert blocked.value.code == ERROR_UNRESOLVED
                assert calls.count("factory") == 1
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
    finally:
        db.close()


def test_connect_failure_with_a_known_proven_process_releases(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []

        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls, connect_error=AppError(503, "CONNECT", "connect"))

        async def scenario():
            actor = make_actor(db, MODE_DURABLE, factory)
            try:
                with pytest.raises(AppError):
                    await actor.ensure_runtime()
                assert raw_admission(db)["state"] == "active"

                # The exact process object is known and its own proof passes:
                # release is allowed even though connect failed.
                await actor._close_runtime(require_reaped=False)
                assert calls[-2:] == ["close", "reaped"]
                assert raw_admission(db)["state"] == "released"
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
    finally:
        db.close()


def test_release_failure_leaves_the_row_active_and_blocks_reuse(tmp_path, monkeypatch):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []

        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls)

        def fail_release(*_args):
            raise AppError(503, "RELEASE_FAILED", "release failed")

        async def scenario():
            actor = make_actor(db, MODE_DURABLE, factory)
            try:
                await actor.ensure_runtime()
                monkeypatch.setattr(
                    lifecycle, "release_durable_claim", fail_release)
                await actor._close_runtime(require_reaped=False)
                assert raw_admission(db)["state"] == "active"
                assert actor.durable_claim is not None

                with pytest.raises(AppError) as blocked:
                    await actor.ensure_runtime()
                assert blocked.value.code == ERROR_UNRESOLVED
                assert calls.count("factory") == 1
            finally:
                await stop_actor(actor)

            # A fresh actor is refused by the durable row alone.
            restarted = make_actor(db, MODE_DURABLE, factory)
            try:
                with pytest.raises(AppError) as blocked:
                    await restarted.ensure_runtime()
                assert blocked.value.code == ERROR_CONFLICT
                assert calls.count("factory") == 1
            finally:
                await stop_actor(restarted)

        asyncio.run(scenario())
    finally:
        db.close()


def test_cancellation_after_commit_retains_the_claim_and_blocks_a_second_process(
        tmp_path, monkeypatch):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []

        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls)

        async def scenario():
            actor = make_actor(db, MODE_DURABLE, factory)
            try:
                real = lifecycle.acquire_durable_claim

                def commit_then_cancel(*args, **kwargs):
                    real(*args, **kwargs)
                    raise asyncio.CancelledError()

                monkeypatch.setattr(
                    lifecycle, "acquire_durable_claim", commit_then_cancel)
                with pytest.raises(asyncio.CancelledError):
                    await actor._acquire_durable_claim(SimpleNamespace(fence=2))

                # The transaction committed, but this actor never adopted the
                # claim.  It stays active and is not released from the
                # cancellation path.
                assert raw_admission(db)["state"] == "active"
                assert actor.durable_claim is None

                monkeypatch.setattr(
                    lifecycle, "acquire_durable_claim", real)
                with pytest.raises(AppError) as blocked:
                    await actor.ensure_runtime()
                assert blocked.value.code == ERROR_CONFLICT
                assert calls == []
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
    finally:
        db.close()


def test_authorize_runs_inside_the_claim_transaction_and_rolls_back_on_refusal(
        tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        store = admission.NativeJobsWriterAdmission(
            db, enabled=True, host_instance="host-probe")
        seen = []

        def authorize():
            seen.append(db.conn.in_transaction)
            require_current_mode(db, MODE_DURABLE, fence=2)

        claim = store.admit("conversation-probe", authorize=authorize)
        assert seen == [True]
        assert store.release(claim).released is True

        def refuse():
            raise admission.AdmissionModeRefused("refused", reason="probe")

        with pytest.raises(admission.AdmissionModeRefused):
            store.admit("conversation-refused", authorize=refuse)
        assert db.one(
            f"SELECT conversation_id FROM {admission.TABLE} "
            "WHERE conversation_id=?", ("conversation-refused",)) is None

        with pytest.raises(TypeError):
            store.admit("conversation-probe", authorize=object())
    finally:
        db.close()


def test_stale_fence_is_refused_inside_the_claim_transaction(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        store = NativeJobsDeploymentMode(db, enabled=True)
        assert store.rollback_to_legacy(approval(2)).outcome == "rolled_back"
        assert store.migrate_to_durable(approval(3)).outcome == "activated"
        assert raw_marker(db)["fence"] == 4

        with pytest.raises(AppError) as error:
            acquire_durable_claim(
                service_for(db, MODE_DURABLE), "conversation-stale", fence=2)
        assert error.value.code == ERROR_MODE
        assert raw_admission(db, "conversation-stale") is None
    finally:
        db.close()


def test_active_claim_blocks_rollback_and_release_unblocks_it(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []

        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls)

        async def scenario():
            actor = make_actor(db, MODE_DURABLE, factory)
            try:
                await actor.ensure_runtime()
                store = NativeJobsDeploymentMode(db, enabled=True)
                with pytest.raises(MigrationBlocked) as blocked:
                    store.rollback_to_legacy(approval(2))
                assert blocked.value.reason == "unresolved_admissions"
                assert raw_marker(db)["mode"] == MODE_DURABLE

                await actor._close_runtime(require_reaped=False)
                assert raw_admission(db)["state"] == "released"
                assert store.rollback_to_legacy(approval(2)).outcome == "rolled_back"
                assert raw_marker(db)["mode"] == MODE_LEGACY
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
    finally:
        db.close()


def test_mode_transition_and_claim_are_one_serialized_decision(tmp_path):
    path = tmp_path / "app.sqlite3"
    left_db = open_database(path)
    right_db = open_database(path)
    try:
        bootstrap(left_db, MODE_DURABLE)
        mode_store = NativeJobsDeploymentMode(left_db, enabled=True)
        service = service_for(right_db, MODE_DURABLE)

        barrier = threading.Barrier(2)
        guard = threading.Lock()
        results = []
        failures = []

        def claim_attempt():
            barrier.wait(timeout=10)
            try:
                claim = acquire_durable_claim(
                    service, "conversation-race", fence=2)
            except AppError as exc:
                with guard:
                    results.append(("refused", exc.code))
            except BaseException as exc:
                with guard:
                    failures.append(exc)
            else:
                with guard:
                    results.append(("claimed", claim))

        def rollback_attempt():
            barrier.wait(timeout=10)
            try:
                result = mode_store.rollback_to_legacy(approval(2))
            except MigrationBlocked as exc:
                with guard:
                    results.append(("blocked", exc.reason))
            except BaseException as exc:
                with guard:
                    failures.append(exc)
            else:
                with guard:
                    results.append(("rolled_back", result))

        threads = [
            threading.Thread(target=claim_attempt),
            threading.Thread(target=rollback_attempt),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)

        assert not failures, failures
        assert len(results) == 2, results
        claimed = [value for kind, value in results if kind == "claimed"]
        if claimed:
            # The claim won; the migration must have been blocked by the active
            # row, and the marker is still durable.
            assert any(kind == "blocked" for kind, _ in results), results
            assert raw_marker(left_db)["mode"] == MODE_DURABLE
            row = raw_admission(left_db, "conversation-race")
            assert row["state"] == "active"
            release_durable_claim(service, claimed[0])
            assert raw_admission(left_db, "conversation-race")["state"] == "released"
        else:
            # The rollback won; every claim attempt was refused and no row was
            # written under the new legacy marker.
            assert any(kind == "refused" for kind, _ in results), results
            assert any(kind == "rolled_back" for kind, _ in results), results
            assert raw_marker(left_db)["mode"] == MODE_LEGACY
            assert raw_admission(left_db, "conversation-race") is None
    finally:
        left_db.close()
        right_db.close()


def test_default_sdk_and_legacy_paths_do_not_claim(tmp_path):
    # Unmigrated database with the default configuration: legacy behavior and
    # no schema is created by the runtime path.
    db = open_database(tmp_path / "unmigrated.sqlite3")
    calls = []
    try:
        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls)

        async def scenario():
            actor = make_actor(db, "", factory)
            try:
                await actor.ensure_runtime()
                assert calls[:2] == ["factory", "connect"]
                assert actor.durable_claim is None
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
        assert not table_exists(db, MODE_TABLE)
        assert not table_exists(db, admission.TABLE)
    finally:
        db.close()

    # Legacy marker with the default or explicit legacy configuration: the
    # existing native path runs and no admission row is written.
    db = open_database(tmp_path / "legacy.sqlite3")
    calls = []
    try:
        bootstrap(db, MODE_LEGACY)

        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls)

        for mode in ("", MODE_LEGACY):
            calls.clear()

            async def scenario():
                actor = make_actor(db, mode, factory)
                try:
                    await actor.ensure_runtime()
                    assert calls[:2] == ["factory", "connect"]
                    assert actor.durable_claim is None
                finally:
                    await stop_actor(actor)

            asyncio.run(scenario())
        assert db.all(f"SELECT * FROM {admission.TABLE}") == []
    finally:
        db.close()

    # SDK/other executor with a durable marker: no claim and no gate.
    db = open_database(tmp_path / "sdk-durable.sqlite3")
    calls = []
    try:
        bootstrap(db, MODE_DURABLE)

        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls)

        async def scenario():
            actor = make_actor(db, MODE_DURABLE, factory, runtime_type="claude")
            try:
                await actor.ensure_runtime()
                assert calls[:2] == ["factory", "connect"]
                assert actor.durable_claim is None
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
        assert db.all(f"SELECT * FROM {admission.TABLE}") == []
    finally:
        db.close()


def test_durable_marker_refuses_a_default_host_before_factory(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls = []

        def factory(*_args):
            calls.append("factory")
            return FakeRuntime(calls)

        async def scenario():
            actor = make_actor(db, "", factory)
            try:
                with pytest.raises(AppError) as error:
                    await actor.ensure_runtime()
                assert error.value.code == "NATIVE_JOBS_DEPLOYMENT_GATE_MISMATCH"
                assert calls == []
                assert raw_admission(db) is None
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
    finally:
        db.close()


def test_durable_marker_without_admission_schema_fails_without_ddl(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    calls = []

    def factory(*_args):
        calls.append("factory")
        return FakeRuntime(calls)

    try:
        bootstrap(db, MODE_DURABLE)
        db.execute(f"DROP TABLE {admission.TABLE}")

        async def scenario():
            actor = make_actor(db, MODE_DURABLE, factory)
            try:
                with pytest.raises(AppError) as error:
                    await actor.ensure_runtime()
                assert error.value.code == ERROR_SCHEMA
                assert calls == []
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
        # The runtime path never recreates the missing reusable table.
        assert not table_exists(db, admission.TABLE)
        assert raw_marker(db)["mode"] == MODE_DURABLE
    finally:
        db.close()


def test_explicit_durable_without_schema_fails_without_creating_it(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    calls = []

    def factory(*_args):
        calls.append("factory")
        return FakeRuntime(calls)

    async def scenario():
        actor = make_actor(db, MODE_DURABLE, factory)
        try:
            with pytest.raises(AppError) as error:
                await actor.ensure_runtime()
            assert error.value.code == GATE_MISSING
            assert calls == []
        finally:
            await stop_actor(actor)

    try:
        asyncio.run(scenario())
        assert not table_exists(db, MODE_TABLE)
        assert not table_exists(db, admission.TABLE)
    finally:
        db.close()


def test_a_second_connection_cannot_spawn_while_the_claim_is_active(tmp_path):
    path = tmp_path / "app.sqlite3"
    left_db = open_database(path)
    right_db = open_database(path)
    calls_left, calls_right = [], []
    try:
        bootstrap(left_db, MODE_DURABLE)

        def left_factory(*_args):
            calls_left.append("factory")
            return FakeRuntime(calls_left)

        def right_factory(*_args):
            calls_right.append("factory")
            return FakeRuntime(calls_right)

        async def scenario():
            left = make_actor(left_db, MODE_DURABLE, left_factory)
            right = make_actor(right_db, MODE_DURABLE, right_factory)
            try:
                await left.ensure_runtime()
                with pytest.raises(AppError) as blocked:
                    await right.ensure_runtime()
                assert blocked.value.code == ERROR_CONFLICT
                assert calls_right == []

                await left._close_runtime(require_reaped=False)
                assert raw_admission(left_db)["state"] == "released"

                # Only after the exact owner released with proof may the second
                # connection claim (the next generation) and spawn.
                await right.ensure_runtime()
                assert calls_right[:2] == ["factory", "connect"]
                assert raw_admission(right_db)["generation"] == 2
                assert raw_admission(right_db)["state"] == "active"
                await right._close_runtime(require_reaped=False)
            finally:
                await stop_actor(left)
                await stop_actor(right)

        asyncio.run(scenario())
    finally:
        left_db.close()
        right_db.close()


def test_two_host_identities_cannot_share_the_active_claim(tmp_path):
    path = tmp_path / "app.sqlite3"
    left_db = open_database(path)
    right_db = open_database(path)
    try:
        bootstrap(left_db, MODE_DURABLE)
        left_service = service_for(left_db, MODE_DURABLE)
        right_service = service_for(right_db, MODE_DURABLE)

        left_claim = acquire_durable_claim(
            left_service, CONVERSATION, fence=2, host_instance="host-left")
        assert raw_admission(right_db)["host_instance"] == "host-left"
        assert raw_admission(right_db)["state"] == "active"

        # A second host on its own connection sees the active row and must be
        # refused before any factory; it cannot advance the generation.
        with pytest.raises(AppError) as blocked:
            acquire_durable_claim(
                right_service, CONVERSATION, fence=2,
                host_instance="host-right")
        assert blocked.value.code == ERROR_CONFLICT
        assert raw_admission(left_db)["state"] == "active"
        assert raw_admission(left_db)["generation"] == 1

        # A forged claim from the other host is foreign: it changes nothing.
        # Only the exact owner token/statement capability may release.
        forged = admission.WriterClaim(
            conversation_id=CONVERSATION,
            generation=left_claim.generation,
            owner_token="forged-owner",
            host_instance="host-right",
        )
        assert release_durable_claim(
            right_service, forged).outcome == "foreign"
        assert raw_admission(left_db)["state"] == "active"

        # The exact owner releases; the other host may then claim the next
        # generation and its own host identity is what the row records.
        assert release_durable_claim(left_service, left_claim).released is True
        right_claim = acquire_durable_claim(
            right_service, CONVERSATION, fence=2, host_instance="host-right")
        assert right_claim.generation == 2
        assert raw_admission(left_db)["host_instance"] == "host-right"
        assert raw_admission(left_db)["generation"] == 2
        assert release_durable_claim(right_service, right_claim).released is True
    finally:
        left_db.close()
        right_db.close()


def test_durable_child_creation_is_refused(tmp_path, monkeypatch):
    from app.harness_child import execute_harness_child

    db = open_database(tmp_path / "app.sqlite3")
    calls = []
    try:
        bootstrap(db, MODE_DURABLE)
        service = service_for(db, MODE_DURABLE)
        service.require = lambda *_args: {}
        runtime = SimpleNamespace(config={"runtime_type": "harness"})
        service.subagents = SimpleNamespace(
            harness_parent=lambda *_args: (None, runtime))

        class Worker:
            async def complete(self, *_args):
                calls.append("complete")
                return "ok"

        def factory(*_args):
            calls.append("factory")
            return Worker()

        monkeypatch.setattr("app.harness_child.HarnessChild", factory)
        with pytest.raises(AppError) as error:
            asyncio.run(execute_harness_child(
                service, {"parent_run_id": "parent"}, {"task": "probe"}, 1))
        assert error.value.code == ERROR_DURABLE_UNWIRED
        assert calls == []
        assert raw_admission(db) is None
    finally:
        db.close()


def test_sdk_switch_cannot_inherit_unresolved_native_claim(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)

        async def scenario():
            calls = []
            actor = make_actor(db, MODE_DURABLE,
                               lambda *_: FakeRuntime(calls, owns_process=False))
            try:
                await actor.ensure_runtime()
                original_runtime = actor.runtime
                await actor._close_runtime(require_reaped=False)
                assert raw_admission(db)["state"] == "active"
                actor.service.runtime_config = lambda _: {
                    "runtime_type": "claude", "fingerprint": "sdk", "mcp_inventory": []}
                actor.manager.runtime_factory = lambda *_: FakeRuntime(calls)
                await actor.ensure_runtime()
                assert actor.durable_runtime is original_runtime
                await actor._close_runtime(require_reaped=False)
                assert raw_admission(db)["state"] == "active"
            finally:
                await stop_actor(actor)

        asyncio.run(scenario())
    finally:
        db.close()
