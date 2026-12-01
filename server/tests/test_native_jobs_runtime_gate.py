"""P2-003ac: fail-closed product gate before native Harness runtime creation.

These tests use the real SQLite ``Database`` and the real deployment-mode
contract.  They never boot the Harness, spawn a process or PTY, call a model,
open a shell, or touch customer data.  The only state is a synthetic
conversation id and marker/admission rows created inside ``tmp_path``.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app import native_jobs_admission as admission
from app.config import Settings
from app.db import Database
from app.native_jobs_deployment_mode import (
    MODE_DURABLE,
    MODE_LEGACY,
    TABLE,
    MigrationApproval,
    NativeJobsDeploymentMode,
    initialize_schema,
)
from app.native_jobs_runtime_gate import (
    ERROR_DURABLE_UNWIRED,
    ERROR_INVALID,
    ERROR_MISMATCH,
    ERROR_MISSING,
    require_native_jobs_runtime_allowed,
)
from app.runtime import RunManager, SessionActor
from app.security import AppError


def open_database(path):
    # NORMAL keeps the same WAL, foreign-key and BEGIN IMMEDIATE semantics.
    # These reads do not test power loss, so the diagnostic mode is sufficient.
    return Database(path, synchronous="NORMAL")


def settings(mode=""):
    return SimpleNamespace(
        native_jobs_deployment_mode=mode,
        idle_seconds=60,
        max_active_sessions=4,
    )


def service_for(db, mode="", runtime_type="harness"):
    config = {
        "runtime_type": runtime_type,
        "fingerprint": "gate-fingerprint",
        "mcp_inventory": [],
    }
    return SimpleNamespace(
        db=db,
        settings=settings(mode),
        runtime_config=lambda _conversation_id: dict(config),
    )


def approval(expected_revision=None):
    return MigrationApproval(
        operator="gate-operator",
        evidence="gate-change-ticket",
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


def marker_row(db):
    return db.one(f"SELECT * FROM {TABLE} WHERE id=1")


def marker_table_exists(db):
    return bool(db.all(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
        (TABLE,),
    ))


def admission_table_exists(db):
    return bool(db.all(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
        (admission.TABLE,),
    ))


def gate(db, mode="", runtime_type="harness"):
    return require_native_jobs_runtime_allowed(
        service_for(db, mode, runtime_type),
        {"runtime_type": runtime_type},
    )


def ensure_runtime(db, mode="", runtime_type="harness", probe=None):
    """Run one real actor path and record factory/connect calls."""

    async def scenario():
        calls = []

        class Runtime:
            async def connect(self):
                calls.append("connect")

            async def close(self):
                calls.append("close")

        def factory(*_args, **_kwargs):
            calls.append("factory")
            if probe is not None:
                probe()
            return Runtime()

        manager = RunManager(service_for(db, mode, runtime_type),
                             runtime_factory=factory)
        actor = SessionActor(manager, "conversation-gate")
        try:
            await actor.ensure_runtime()
            return calls, None
        except AppError as error:
            return calls, error
        finally:
            actor.queue.put_nowait(None)
            await asyncio.gather(actor.task, return_exceptions=True)

    return asyncio.run(scenario())


def test_settings_default_is_unset_and_explicit_values_are_strict(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_NATIVE_JOBS_DEPLOYMENT_MODE", raising=False)
    assert Settings(
        data_dir=tmp_path, provider_settings=""
    ).native_jobs_deployment_mode == ""
    for mode in (MODE_LEGACY, MODE_DURABLE, " LEGACY "):
        assert Settings(
            data_dir=tmp_path, provider_settings="",
            native_jobs_deployment_mode=mode,
        ).native_jobs_deployment_mode == mode.strip().lower()
    with pytest.raises(ValueError):
        Settings(data_dir=tmp_path, provider_settings="",
                 native_jobs_deployment_mode="turbo")
    with pytest.raises(ValueError):
        Settings(data_dir=tmp_path, provider_settings="",
                 native_jobs_deployment_mode=None)


def test_unmigrated_database_default_keeps_legacy_without_ddl(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        assert gate(db) is None
        assert not marker_table_exists(db)
        assert not admission_table_exists(db)
    finally:
        db.close()


@pytest.mark.parametrize("mode", [MODE_LEGACY, MODE_DURABLE])
def test_explicit_mode_requires_an_initialized_marker(tmp_path, mode):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        with pytest.raises(AppError) as error:
            gate(db, mode)
        assert error.value.code == ERROR_MISSING
        assert not marker_table_exists(db)
        assert not admission_table_exists(db)
    finally:
        db.close()


def test_marker_table_without_a_record_fails_closed(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        initialize_schema(db)
        for mode in ("", MODE_LEGACY):
            with pytest.raises(AppError) as error:
                gate(db, mode)
            assert error.value.code == ERROR_MISSING
        assert marker_row(db) is None
    finally:
        db.close()


def test_partial_marker_table_fails_closed_without_repair(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        db.execute(f"CREATE TABLE {TABLE}(id INTEGER PRIMARY KEY)")
        with pytest.raises(AppError) as error:
            gate(db)
        assert error.value.code == ERROR_INVALID
        columns = {row["name"] for row in db.all(f"PRAGMA table_info({TABLE})")}
        assert columns == {"id"}
        assert not admission_table_exists(db)
    finally:
        db.close()


def test_non_table_object_with_marker_name_fails_closed(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        db.execute(f"CREATE VIEW {TABLE} AS SELECT 1 AS id")
        for mode in ("", MODE_LEGACY):
            with pytest.raises(AppError) as error:
                gate(db, mode)
            assert error.value.code == ERROR_INVALID
        assert not admission_table_exists(db)
    finally:
        db.close()


def test_invalid_marker_record_fails_closed(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        db.execute(
            f"CREATE TABLE {TABLE}("
            "id INTEGER PRIMARY KEY, mode TEXT, revision INTEGER, "
            "fence INTEGER, transition TEXT, updated_at TEXT, "
            "updated_by TEXT, evidence TEXT)"
        )
        db.execute(
            f"INSERT INTO {TABLE} VALUES(1,?,?,?,?,?,?,?)",
            ("turbo", 1, 1, "bootstrap", "2026-12-01T00:00:00+00:00",
             "operator-a", "ticket"),
        )
        for mode in ("", MODE_LEGACY, MODE_DURABLE):
            with pytest.raises(AppError) as error:
                gate(db, mode)
            assert error.value.code == ERROR_INVALID
        assert marker_row(db)["mode"] == "turbo"
    finally:
        db.close()


def test_explicit_mode_mismatch_fails_closed(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_LEGACY)
        with pytest.raises(AppError) as error:
            gate(db, MODE_DURABLE)
        assert error.value.code == ERROR_MISMATCH

        NativeJobsDeploymentMode(db, enabled=True).migrate_to_durable(approval(1))
        with pytest.raises(AppError) as error:
            gate(db, MODE_LEGACY)
        assert error.value.code == ERROR_MISMATCH
    finally:
        db.close()


def test_durable_marker_denies_default_and_legacy_hosts(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        before = marker_row(db)
        for mode in ("", MODE_LEGACY):
            with pytest.raises(AppError) as error:
                gate(db, mode)
            assert error.value.code == ERROR_MISMATCH
        assert marker_row(db) == before
    finally:
        db.close()


def test_non_parent_paths_are_refused_under_a_matching_durable_marker(tmp_path):
    """The gate's default (child/producer) path never spawns under durable."""
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        before = marker_row(db)
        before_admissions = db.all(
            f"SELECT * FROM {admission.TABLE} ORDER BY conversation_id")
        with pytest.raises(AppError) as error:
            gate(db, MODE_DURABLE)
        assert error.value.code == ERROR_DURABLE_UNWIRED
        assert marker_row(db) == before
        assert db.all(
            f"SELECT * FROM {admission.TABLE} ORDER BY conversation_id"
        ) == before_admissions
    finally:
        db.close()


def test_matching_legacy_marker_admits_the_native_runtime(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_LEGACY)
        before = marker_row(db)
        for mode in ("", MODE_LEGACY):
            record = gate(db, mode)
            assert record.mode == MODE_LEGACY
        assert marker_row(db) == before
        assert db.all(
            f"SELECT * FROM {admission.TABLE} ORDER BY conversation_id") == []
    finally:
        db.close()


@pytest.mark.parametrize("runtime_type", ["claude", "unreviewed"])
def test_other_executors_bypass_the_gate(tmp_path, runtime_type):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        assert gate(db, MODE_LEGACY, runtime_type) is None
        assert gate(db, MODE_DURABLE, runtime_type) is None
    finally:
        db.close()


def test_rejection_happens_before_the_runtime_factory_and_connect(tmp_path):
    path = tmp_path / "app.sqlite3"

    # Explicit mode against an unmigrated database.
    db = open_database(path)
    try:
        calls, error = ensure_runtime(db, MODE_LEGACY)
        assert error is not None and error.code == ERROR_MISSING
        assert calls == []
        assert not marker_table_exists(db)
        assert not admission_table_exists(db)
    finally:
        db.close()

    # Durable marker must deny a default/legacy host, even though the marker
    # itself is valid.
    db = open_database(path)
    try:
        bootstrap(db, MODE_DURABLE)
        before = marker_row(db)
        before_admissions = db.all(
            f"SELECT * FROM {admission.TABLE} ORDER BY conversation_id")
        calls, error = ensure_runtime(db, "")
        assert error is not None and error.code == ERROR_MISMATCH
        assert calls == []
        assert marker_row(db) == before
        assert db.all(
            f"SELECT * FROM {admission.TABLE} ORDER BY conversation_id"
        ) == before_admissions
    finally:
        db.close()


def test_matching_durable_host_claims_before_factory_and_connect(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        seen = []

        def probe():
            row = db.one(
                f"SELECT state,generation FROM {admission.TABLE} "
                "WHERE conversation_id=?", ("conversation-gate",))
            seen.append(None if row is None else (row["state"], row["generation"]))

        calls, error = ensure_runtime(db, MODE_DURABLE, probe=probe)
        assert error is None
        # The committed claim row is already active when the factory runs,
        # i.e. before construction and before connect.
        assert seen == [("active", 1)]
        assert "factory" in calls
        assert "connect" in calls
        row = db.one(
            f"SELECT state FROM {admission.TABLE} WHERE conversation_id=?",
            ("conversation-gate",))
        # The injected runtime never publishes an owned process, so the close
        # path has no exit proof and must leave the claim active.
        assert row["state"] == "active"
    finally:
        db.close()


def test_legacy_marker_constructs_and_connects_the_native_runtime(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_LEGACY)
        calls, error = ensure_runtime(db, "")
        assert error is None
        assert "factory" in calls
        assert "connect" in calls
    finally:
        db.close()


def test_sdk_executor_still_constructs_and_connects_with_a_durable_marker(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        calls, error = ensure_runtime(db, MODE_LEGACY, runtime_type="claude")
        assert error is None
        assert "factory" in calls
        assert "connect" in calls
    finally:
        db.close()


def test_existing_native_runtime_fence_precedes_the_gate_and_factory(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        calls = []

        def factory(*_args, **_kwargs):
            calls.append("factory")
            raise AssertionError("a fenced conversation must not build a runtime")

        manager = RunManager(service_for(db), runtime_factory=factory)
        manager.native_runtime_fences["conversation-gate"] = SimpleNamespace(
            proven_exited=lambda: False)

        async def scenario():
            actor = SessionActor(manager, "conversation-gate")
            try:
                with pytest.raises(AppError) as error:
                    await actor.ensure_runtime()
                assert error.value.code == "EXECUTION_RUNTIME_UNCLEAN"
            finally:
                actor.queue.put_nowait(None)
                await asyncio.gather(actor.task, return_exceptions=True)

        asyncio.run(scenario())
        assert calls == []
    finally:
        db.close()


def test_case_variant_durable_marker_is_not_absent(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db, MODE_DURABLE)
        db.execute(f"ALTER TABLE {TABLE} RENAME TO marker_case_probe")
        db.execute(f"ALTER TABLE marker_case_probe RENAME TO {TABLE.upper()}")
        calls, error = ensure_runtime(db)
        assert error is not None and error.code == ERROR_INVALID
        assert calls == []
    finally:
        db.close()


def test_orphan_admission_schema_fails_closed(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        admission.initialize_schema(db)
        calls, error = ensure_runtime(db)
        assert error is not None and error.code == ERROR_INVALID
        assert calls == []
        assert not marker_table_exists(db)
    finally:
        db.close()


def test_legacy_marker_with_unresolved_writer_fails_closed(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        bootstrap(db)
        admission.NativeJobsWriterAdmission(db, enabled=True).admit("conversation-gate")
        before = db.all(f"SELECT * FROM {admission.TABLE}")
        calls, error = ensure_runtime(db)
        assert error is not None and error.code == ERROR_INVALID
        assert calls == []
        assert db.all(f"SELECT * FROM {admission.TABLE}") == before
    finally:
        db.close()


@pytest.mark.parametrize("marker_mode", [MODE_LEGACY, MODE_DURABLE])
def test_child_creation_has_same_gate(tmp_path, monkeypatch, marker_mode):
    from app.harness_child import execute_harness_child
    db = open_database(tmp_path / "app.sqlite3")
    calls = []
    try:
        bootstrap(db, marker_mode)
        runtime = SimpleNamespace(config={"runtime_type": "harness"})
        service = service_for(db)
        service.require = lambda *_args: {}
        service.subagents = SimpleNamespace(harness_parent=lambda *_args: (None, runtime))

        class Worker:
            async def complete(self, *_args):
                calls.append("complete")
                return "ok"

        def factory(*_args):
            calls.append("factory")
            return Worker()

        monkeypatch.setattr("app.harness_child.HarnessChild", factory)
        coro = execute_harness_child(service, {"parent_run_id": "parent"}, {"task": "probe"}, 1)
        if marker_mode == MODE_DURABLE:
            with pytest.raises(AppError) as error:
                asyncio.run(coro)
            assert error.value.code == ERROR_MISMATCH
            assert calls == []
        else:
            assert asyncio.run(coro) == "ok"
            assert calls == ["factory", "complete"]
    finally:
        db.close()
