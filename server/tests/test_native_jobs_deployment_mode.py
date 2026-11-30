"""P2-003ab: durable legacy/durable deployment-mode marker.

These tests use the production ``Database`` (a real SQLite file with WAL,
``BEGIN IMMEDIATE`` and separate connections).  They never boot the Harness,
spawn a process or PTY, call a provider, open a shell, or touch customer data.
The only state is synthetic conversation ids, opaque owner tokens and marker
rows created inside ``tmp_path``.
"""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

from app import native_jobs_admission as admission
from app.db import Database
from app.native_jobs_deployment_mode import (
    MODE_DURABLE,
    MODE_LEGACY,
    NativeJobsDeploymentMode,
    MigrationApproval,
    MigrationBlocked,
    MigrationConflict,
    MigrationStale,
    ModeDisabled,
    ModeInvalid,
    ModeMismatch,
    ModeMissing,
    ModeSchemaError,
    ModeUnavailable,
    TABLE,
    TRANSITION_ACTIVATE,
    TRANSITION_BOOTSTRAP,
    TRANSITION_ROLLBACK,
    initialize_schema,
)


class _ExplodingDatabase:
    """Any database access from a disabled default is a test failure."""

    def transaction(self):
        raise AssertionError("disabled mode migration must not open a transaction")

    def all(self, *args, **kwargs):
        raise AssertionError("disabled mode migration must not read the database")

    def one(self, *args, **kwargs):
        raise AssertionError("disabled mode migration must not read the database")

    def execute(self, *args, **kwargs):
        raise AssertionError("disabled mode migration must not write the database")


def open_database(path):
    # NORMAL keeps the same WAL, foreign-key and BEGIN IMMEDIATE transaction
    # semantics.  These tests exercise cross-connection atomicity, not
    # power-loss fsync behaviour, so the faster diagnostic mode is sufficient.
    return Database(path, synchronous="NORMAL")


def approval(expected_revision=None, *, legacy_fenced=True,
             durable_fenced=True, operator="operator-a",
             evidence="change-ticket-42"):
    return MigrationApproval(
        operator=operator,
        evidence=evidence,
        expected_revision=expected_revision,
        legacy_runtime_creation_fenced=legacy_fenced,
        durable_writer_creation_fenced=durable_fenced,
    )


def open_admission(db, host_instance="host-a"):
    return admission.NativeJobsWriterAdmission(
        db, enabled=True, host_instance=host_instance)


def raw_marker(db):
    return db.one(f"SELECT * FROM {TABLE} WHERE id=1")


def raw_admission(db, conversation_id):
    return db.one(
        f"SELECT conversation_id,generation,owner_token,host_instance,state,"
        f"created_at,updated_at,released_at FROM {admission.TABLE} "
        f"WHERE conversation_id=?",
        (conversation_id,),
    )


def create_tampered_marker_table(db):
    """A table with the right columns and id primary key but no CHECKs."""
    db.execute(
        f"CREATE TABLE {TABLE}("
        "id INTEGER PRIMARY KEY, mode TEXT, revision INTEGER, fence INTEGER, "
        "transition TEXT, updated_at TEXT, updated_by TEXT, evidence TEXT)"
    )


def test_disabled_is_the_default_and_performs_no_database_access():
    store = NativeJobsDeploymentMode(_ExplodingDatabase())
    assert store.enabled is False

    with pytest.raises(ModeDisabled) as error:
        store.bootstrap_legacy(approval())
    assert error.value.code == "NATIVE_JOBS_DEPLOYMENT_MODE_DISABLED"

    with pytest.raises(ModeDisabled):
        store.migrate_to_durable(approval(1))
    with pytest.raises(ModeDisabled):
        store.rollback_to_legacy(approval(1))


def test_enabled_transition_does_not_create_its_own_schema(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    store = NativeJobsDeploymentMode(db, enabled=True)
    try:
        with pytest.raises(ModeSchemaError):
            store.bootstrap_legacy(approval())
        with pytest.raises(ModeSchemaError):
            store.migrate_to_durable(approval(1))
        with pytest.raises(ModeSchemaError):
            store.snapshot()
        assert db.all(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (TABLE,),
        ) == []
    finally:
        db.close()


def test_initialize_schema_is_additive_idempotent_and_creates_both_tables(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        before = {
            row["name"]
            for row in db.all("SELECT name FROM sqlite_master WHERE type='table'")
        }
        initialize_schema(db)
        after = {
            row["name"]
            for row in db.all("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert after - before == {TABLE, admission.TABLE}
        assert before <= after

        initialize_schema(db)
        assert {
            row["name"]
            for row in db.all("SELECT name FROM sqlite_master WHERE type='table'")
        } == after
        # Creating the schema never invents a mode: absence is ModeMissing.
        store = NativeJobsDeploymentMode(db, enabled=True)
        assert store.snapshot() is None
        with pytest.raises(ModeMissing):
            store.require_mode(MODE_LEGACY)
        assert store.unresolved_count() == 0
    finally:
        db.close()


def test_initialize_schema_retains_existing_marker_and_admission_rows(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        initialize_schema(db)
        store = NativeJobsDeploymentMode(db, enabled=True)
        store.bootstrap_legacy(approval())
        claim = open_admission(db).admit("conversation-a")

        initialize_schema(db)

        marker = raw_marker(db)
        assert marker["mode"] == MODE_LEGACY
        assert marker["revision"] == 1
        assert marker["fence"] == 1
        assert raw_admission(db, "conversation-a")["owner_token"] == claim.owner_token
        assert store.unresolved_count() == 1
    finally:
        db.close()


def test_partial_marker_schema_fails_closed_without_repair(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        db.execute(f"CREATE TABLE {TABLE}(id INTEGER PRIMARY KEY)")
        with pytest.raises(ModeSchemaError):
            initialize_schema(db)
        columns = {row["name"] for row in db.all(f"PRAGMA table_info({TABLE})")}
        assert columns == {"id"}
        assert db.all(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (admission.TABLE,),
        ) == []
        store = NativeJobsDeploymentMode(db, enabled=True)
        with pytest.raises(ModeSchemaError):
            store.snapshot()
    finally:
        db.close()


def test_table_without_single_id_primary_key_fails_closed(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        db.execute(
            f"CREATE TABLE {TABLE}("
            "id INTEGER, mode TEXT, revision INTEGER, fence INTEGER, "
            "transition TEXT, updated_at TEXT, updated_by TEXT, evidence TEXT, "
            "PRIMARY KEY(id, mode))"
        )
        with pytest.raises(ModeSchemaError):
            initialize_schema(db)
        with pytest.raises(ModeSchemaError):
            NativeJobsDeploymentMode(db, enabled=True).snapshot()
    finally:
        db.close()


def test_missing_marker_record_fails_closed_until_explicit_bootstrap(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        initialize_schema(db)
        store = NativeJobsDeploymentMode(db, enabled=True)
        assert store.snapshot() is None
        for call in (
            lambda: store.require_mode(MODE_LEGACY),
            lambda: store.migrate_to_durable(approval(1)),
            lambda: store.rollback_to_legacy(approval(1)),
        ):
            with pytest.raises(ModeMissing):
                call()
        assert raw_marker(db) is None
        assert store.unresolved_count() == 0
    finally:
        db.close()


def test_invalid_marker_records_fail_closed(tmp_path):
    cases = (
        ("turbo", 1, 1, TRANSITION_BOOTSTRAP, "operator-a", "ticket"),
        (MODE_LEGACY, 0, 1, TRANSITION_BOOTSTRAP, "operator-a", "ticket"),
        (MODE_LEGACY, 1, 0, TRANSITION_BOOTSTRAP, "operator-a", "ticket"),
        (MODE_LEGACY, 1, 2, TRANSITION_BOOTSTRAP, "operator-a", "ticket"),
        (MODE_LEGACY, 3, 3, TRANSITION_BOOTSTRAP, "operator-a", "ticket"),
        (MODE_DURABLE, 3, 3, TRANSITION_ACTIVATE, "operator-a", "ticket"),
        (MODE_LEGACY, 2, 2, TRANSITION_ROLLBACK, "operator-a", "ticket"),
        (MODE_LEGACY, 1, 1, TRANSITION_ACTIVATE, "operator-a", "ticket"),
        (MODE_LEGACY, 1, 1, TRANSITION_BOOTSTRAP, "", "ticket"),
        (MODE_LEGACY, 1, 1, TRANSITION_BOOTSTRAP, "operator-a", ""),
    )
    for index, values in enumerate(cases):
        path = tmp_path / f"app-invalid-{index}.sqlite3"
        db = open_database(path)
        try:
            create_tampered_marker_table(db)
            db.execute(
                f"INSERT INTO {TABLE} VALUES(1,?,?,?,?,?,?,?)",
                (values[0], values[1], values[2], values[3],
                 "2026-12-01T00:00:00+00:00", values[4], values[5]),
            )
            store = NativeJobsDeploymentMode(db, enabled=True)
            with pytest.raises(ModeInvalid):
                store.snapshot()
            with pytest.raises(ModeInvalid):
                store.migrate_to_durable(approval(1))
        finally:
            db.close()


def test_multiple_or_non_one_marker_records_fail_closed(tmp_path):
    path = tmp_path / "app-multiple.sqlite3"
    db = open_database(path)
    values = (MODE_LEGACY, 1, 1, TRANSITION_BOOTSTRAP,
              "2026-12-01T00:00:00+00:00", "operator-a", "ticket")
    try:
        create_tampered_marker_table(db)
        db.execute(
            f"INSERT INTO {TABLE} VALUES(1,?,?,?,?,?,?,?)", values)
        db.execute(
            f"INSERT INTO {TABLE} VALUES(2,?,?,?,?,?,?,?)", values)
        with pytest.raises(ModeInvalid):
            NativeJobsDeploymentMode(db, enabled=True).snapshot()
    finally:
        db.close()

    db = open_database(tmp_path / "app-non-one.sqlite3")
    try:
        create_tampered_marker_table(db)
        db.execute(
            f"INSERT INTO {TABLE} VALUES(2,?,?,?,?,?,?,?)", values)
        with pytest.raises(ModeInvalid):
            NativeJobsDeploymentMode(db, enabled=True).snapshot()
    finally:
        db.close()


def test_bootstrap_records_operator_evidence_and_is_idempotent(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        initialize_schema(db)
        store = NativeJobsDeploymentMode(db, enabled=True)

        first = store.bootstrap_legacy(approval())
        assert first.outcome == "bootstrapped"
        assert first.mode == MODE_LEGACY
        assert first.revision == 1
        assert first.fence == 1
        marker = raw_marker(db)
        assert marker["transition"] == TRANSITION_BOOTSTRAP
        assert marker["updated_by"] == "operator-a"
        assert marker["evidence"] == "change-ticket-42"

        second = store.bootstrap_legacy(approval(1))
        assert second.outcome == "unchanged"
        assert second.revision == 1 and second.fence == 1
        assert raw_marker(db) == marker

        with pytest.raises(MigrationStale) as stale:
            store.bootstrap_legacy(approval(7))
        assert stale.value.actual_revision == 1
        assert raw_marker(db) == marker
    finally:
        db.close()


def test_bootstrap_is_refused_after_activation(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        initialize_schema(db)
        store = NativeJobsDeploymentMode(db, enabled=True)
        store.bootstrap_legacy(approval())
        store.migrate_to_durable(approval(1))
        before = raw_marker(db)

        with pytest.raises(MigrationConflict) as conflict:
            store.bootstrap_legacy(approval(2))
        assert conflict.value.reason == "wrong_mode"
        assert conflict.value.mode == MODE_DURABLE
        assert raw_marker(db) == before
    finally:
        db.close()


def test_bootstrap_is_blocked_by_unresolved_admission_rows(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        initialize_schema(db)
        writer = open_admission(db)
        claim = writer.admit("conversation-a")
        store = NativeJobsDeploymentMode(db, enabled=True)

        with pytest.raises(MigrationBlocked) as blocked:
            store.bootstrap_legacy(approval())
        assert blocked.value.reason == "unresolved_admissions"
        assert blocked.value.active_admissions == 1
        assert raw_marker(db) is None

        assert writer.release(claim).released is True
        assert store.bootstrap_legacy(approval()).outcome == "bootstrapped"
    finally:
        db.close()


def test_two_connections_bootstrapping_have_exactly_one_writer(tmp_path):
    path = tmp_path / "app.sqlite3"
    left_db = open_database(path)
    right_db = open_database(path)
    try:
        initialize_schema(left_db)
        left = NativeJobsDeploymentMode(left_db, enabled=True)
        right = NativeJobsDeploymentMode(right_db, enabled=True)

        barrier = threading.Barrier(2)
        guard = threading.Lock()
        results = []
        failures = []

        def attempt(store):
            barrier.wait(timeout=10)
            try:
                result = store.bootstrap_legacy(approval())
            except MigrationConflict:
                with guard:
                    results.append(("conflict", None))
            except BaseException as exc:
                with guard:
                    failures.append(exc)
            else:
                with guard:
                    results.append(("bootstrapped", result))

        threads = [
            threading.Thread(target=attempt, args=(left,)),
            threading.Thread(target=attempt, args=(right,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)

        assert not failures, failures
        assert len(results) == 2
        wins = [result for outcome, result in results if outcome == "bootstrapped"]
        assert len(wins) == 1, results
        assert sum(1 for outcome, _ in results if outcome == "conflict") == 1
        marker = raw_marker(left_db)
        assert marker["mode"] == MODE_LEGACY
        assert marker["revision"] == 1
        assert marker["fence"] == 1
    finally:
        left_db.close()
        right_db.close()


def test_activation_requires_explicit_revision_and_legacy_fence_attestation(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        initialize_schema(db)
        store = NativeJobsDeploymentMode(db, enabled=True)
        store.bootstrap_legacy(approval())
        before = raw_marker(db)

        with pytest.raises(ValueError):
            store.migrate_to_durable(approval(None))

        with pytest.raises(MigrationBlocked) as blocked:
            store.migrate_to_durable(approval(1, legacy_fenced=False))
        assert blocked.value.reason == "legacy_runtime_creation_not_fenced"
        assert raw_marker(db) == before
    finally:
        db.close()


def test_activate_durable_transitions_revision_and_fence(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        initialize_schema(db)
        store = NativeJobsDeploymentMode(db, enabled=True)
        store.bootstrap_legacy(approval())

        released_claim = open_admission(db).admit("conversation-released")
        assert open_admission(db).release(released_claim).released is True
        released_before = raw_admission(db, "conversation-released")

        result = store.migrate_to_durable(
            approval(1, operator="operator-b", evidence="approval-99"))

        assert result.outcome == "activated"
        assert result.mode == MODE_DURABLE
        assert result.previous_mode == MODE_LEGACY
        assert result.revision == 2
        assert result.fence == 2
        marker = raw_marker(db)
        assert marker["mode"] == MODE_DURABLE
        assert marker["transition"] == TRANSITION_ACTIVATE
        assert marker["revision"] == 2
        assert marker["fence"] == 2
        assert marker["updated_by"] == "operator-b"
        assert marker["evidence"] == "approval-99"

        # A released row is evidence, not an unresolved writer.
        assert raw_admission(db, "conversation-released") == released_before
        assert store.unresolved_count() == 0
        assert store.require_mode(MODE_DURABLE).fence == 2
        with pytest.raises(ModeMismatch):
            store.require_mode(MODE_LEGACY)
    finally:
        db.close()


def test_activation_is_blocked_by_active_admission_and_never_auto_releases(tmp_path):
    path = tmp_path / "app.sqlite3"
    db = open_database(path)
    try:
        initialize_schema(db)
        store = NativeJobsDeploymentMode(db, enabled=True)
        store.bootstrap_legacy(approval())
        writer = open_admission(db)
        claim = writer.admit("conversation-a")
        db.execute(
            f"UPDATE {admission.TABLE} SET created_at=?, updated_at=? "
            "WHERE conversation_id=?",
            ("2000-01-01T00:00:00+00:00", "2000-01-01T00:00:00+00:00",
             "conversation-a"),
        )
        aged = raw_admission(db, "conversation-a")
        before = raw_marker(db)
    finally:
        db.close()

    # Restart: a fresh connection and a fresh store with an empty in-memory
    # registry still sees the active row and still refuses activation.
    db = open_database(path)
    try:
        store = NativeJobsDeploymentMode(db, enabled=True)
        empty_writer = open_admission(db, host_instance="host-after-restart")
        assert empty_writer.snapshot("conversation-a").state == "active"
        with pytest.raises(MigrationBlocked) as blocked:
            store.migrate_to_durable(approval(1))
        assert blocked.value.reason == "unresolved_admissions"
        assert blocked.value.active_admissions == 1
        assert raw_marker(db) == before
        assert raw_admission(db, "conversation-a") == aged

        # Only the exact owner release clears the fence; activation then runs.
        assert empty_writer.release(claim).released is True
        assert store.migrate_to_durable(approval(1)).outcome == "activated"
        assert raw_admission(db, "conversation-a")["state"] == "released"
    finally:
        db.close()


def test_activation_requires_the_reusable_admission_schema(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        initialize_schema(db)
        store = NativeJobsDeploymentMode(db, enabled=True)
        store.bootstrap_legacy(approval())
        before = raw_marker(db)
        db.execute(f"DROP TABLE {admission.TABLE}")

        with pytest.raises(MigrationBlocked) as blocked:
            store.migrate_to_durable(approval(1))
        assert blocked.value.reason == "admission_schema_missing"
        assert raw_marker(db) == before
    finally:
        db.close()


def test_stale_migration_is_refused_and_does_not_advance(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        initialize_schema(db)
        store = NativeJobsDeploymentMode(db, enabled=True)
        store.bootstrap_legacy(approval())
        before = raw_marker(db)

        for wrong in (0, 2, 99):
            with pytest.raises(MigrationStale) as stale:
                store.migrate_to_durable(approval(wrong))
            assert stale.value.actual_revision == 1
            assert raw_marker(db) == before

        assert store.migrate_to_durable(approval(1)).outcome == "activated"
        after = raw_marker(db)
        with pytest.raises(MigrationStale) as stale:
            store.migrate_to_durable(approval(1))
        assert stale.value.actual_revision == 2
        assert raw_marker(db) == after

        # Re-running at the observed revision is idempotent, not a new fence.
        unchanged = store.migrate_to_durable(approval(2))
        assert unchanged.outcome == "unchanged"
        assert raw_marker(db) == after
    finally:
        db.close()


def test_two_connections_racing_activation_have_exactly_one_transition(tmp_path):
    path = tmp_path / "app.sqlite3"
    left_db = open_database(path)
    right_db = open_database(path)
    try:
        initialize_schema(left_db)
        left = NativeJobsDeploymentMode(left_db, enabled=True)
        right = NativeJobsDeploymentMode(right_db, enabled=True)
        left.bootstrap_legacy(approval())

        barrier = threading.Barrier(2)
        guard = threading.Lock()
        results = []
        failures = []

        def attempt(store):
            barrier.wait(timeout=10)
            try:
                result = store.migrate_to_durable(approval(1))
            except MigrationStale:
                with guard:
                    results.append(("stale", None))
            except BaseException as exc:
                with guard:
                    failures.append(exc)
            else:
                with guard:
                    results.append(("activated", result))

        threads = [
            threading.Thread(target=attempt, args=(left,)),
            threading.Thread(target=attempt, args=(right,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)

        assert not failures, failures
        assert len(results) == 2
        wins = [result for outcome, result in results if outcome == "activated"]
        assert len(wins) == 1, results
        assert sum(1 for outcome, _ in results if outcome == "stale") == 1
        marker = raw_marker(left_db)
        assert marker["mode"] == MODE_DURABLE
        assert marker["revision"] == 2
        assert marker["fence"] == 2
    finally:
        left_db.close()
        right_db.close()


def test_rollback_transitions_and_retains_admission_evidence(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        initialize_schema(db)
        store = NativeJobsDeploymentMode(db, enabled=True)
        store.bootstrap_legacy(approval())
        store.migrate_to_durable(approval(1))

        writer = open_admission(db)
        released = writer.admit("conversation-released")
        assert writer.release(released).released is True
        released_before = raw_admission(db, "conversation-released")

        with pytest.raises(ValueError):
            store.rollback_to_legacy(approval(None))
        with pytest.raises(MigrationBlocked) as blocked:
            store.rollback_to_legacy(approval(2, durable_fenced=False))
        assert blocked.value.reason == "durable_writer_creation_not_fenced"
        assert raw_marker(db)["mode"] == MODE_DURABLE

        result = store.rollback_to_legacy(
            approval(2, operator="operator-c", evidence="rollback-7"))
        assert result.outcome == "rolled_back"
        assert result.mode == MODE_LEGACY
        assert result.previous_mode == MODE_DURABLE
        assert result.revision == 3
        assert result.fence == 3
        marker = raw_marker(db)
        assert marker["mode"] == MODE_LEGACY
        assert marker["transition"] == TRANSITION_ROLLBACK
        assert marker["updated_by"] == "operator-c"
        assert marker["evidence"] == "rollback-7"
        # The admission table and its released evidence are retained.
        assert raw_admission(db, "conversation-released") == released_before
        assert store.require_mode(MODE_LEGACY).fence == 3
        with pytest.raises(ModeMismatch):
            store.require_mode(MODE_DURABLE)

        unchanged = store.rollback_to_legacy(approval(3))
        assert unchanged.outcome == "unchanged"
        assert raw_marker(db) == marker
        with pytest.raises(MigrationStale):
            store.rollback_to_legacy(approval(2))
        assert raw_marker(db) == marker
    finally:
        db.close()


def test_rollback_is_blocked_by_an_active_durable_writer(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        initialize_schema(db)
        store = NativeJobsDeploymentMode(db, enabled=True)
        store.bootstrap_legacy(approval())
        store.migrate_to_durable(approval(1))

        writer = open_admission(db)
        claim = writer.admit("conversation-durable")
        durable_before = raw_marker(db)
        row_before = raw_admission(db, "conversation-durable")

        with pytest.raises(MigrationBlocked) as blocked:
            store.rollback_to_legacy(approval(2))
        assert blocked.value.reason == "unresolved_admissions"
        assert blocked.value.active_admissions == 1
        assert raw_marker(db) == durable_before
        assert raw_admission(db, "conversation-durable") == row_before

        assert writer.release(claim).released is True
        assert store.rollback_to_legacy(approval(2)).outcome == "rolled_back"
        assert raw_admission(db, "conversation-durable")["state"] == "released"
    finally:
        db.close()


def test_legacy_idempotent_rollback_refuses_unresolved_rows(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        initialize_schema(db)
        store = NativeJobsDeploymentMode(db, enabled=True)
        store.bootstrap_legacy(approval())
        store.migrate_to_durable(approval(1))
        assert store.rollback_to_legacy(approval(2)).outcome == "rolled_back"
        before = raw_marker(db)

        writer = open_admission(db)
        claim = writer.admit("conversation-after-rollback")
        with pytest.raises(MigrationBlocked) as blocked:
            store.rollback_to_legacy(approval(3))
        assert blocked.value.reason == "unresolved_admissions"
        assert raw_marker(db) == before

        assert writer.release(claim).released is True
        assert store.rollback_to_legacy(approval(3)).outcome == "unchanged"
    finally:
        db.close()


def test_mixed_mode_and_stale_fence_are_refused(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        initialize_schema(db)
        store = NativeJobsDeploymentMode(db, enabled=True)
        store.bootstrap_legacy(approval())
        assert store.require_mode(MODE_LEGACY, fence=1).fence == 1

        with pytest.raises(ModeMismatch) as wrong_mode:
            store.require_mode(MODE_DURABLE)
        assert wrong_mode.value.expected_mode == MODE_DURABLE
        assert wrong_mode.value.actual_mode == MODE_LEGACY

        with pytest.raises(ModeMismatch) as stale_fence:
            store.require_mode(MODE_LEGACY, fence=2)
        assert stale_fence.value.expected_fence == 2
        assert stale_fence.value.actual_fence == 1

        store.migrate_to_durable(approval(1))
        with pytest.raises(ModeMismatch):
            store.require_mode(MODE_DURABLE, fence=1)
        with pytest.raises(ModeMismatch):
            store.require_mode(MODE_LEGACY)
        assert store.require_mode(MODE_DURABLE, fence=2).fence == 2
        with pytest.raises(ValueError):
            store.require_mode("turbo")
    finally:
        db.close()


def test_failed_transition_rolls_back_and_retry_succeeds(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        initialize_schema(db)
        store = NativeJobsDeploymentMode(db, enabled=True)
        store.bootstrap_legacy(approval())
        before = raw_marker(db)
        original = db.execute

        def fail_update(query, values=()):
            if f"UPDATE {TABLE}" in query:
                raise RuntimeError("synthetic marker update failure")
            return original(query, values)

        db.execute = fail_update
        try:
            with pytest.raises(ModeUnavailable):
                store.migrate_to_durable(approval(1))
        finally:
            db.execute = original

        assert raw_marker(db) == before
        assert store.migrate_to_durable(approval(1)).outcome == "activated"
    finally:
        db.close()


def test_read_only_diagnostics_work_when_the_write_path_is_disabled(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        initialize_schema(db)
        enabled_store = NativeJobsDeploymentMode(db, enabled=True)
        enabled_store.bootstrap_legacy(approval())
        before = raw_marker(db)
        disabled_store = NativeJobsDeploymentMode(db, enabled=False)

        assert disabled_store.snapshot().mode == MODE_LEGACY
        assert disabled_store.require_mode(MODE_LEGACY).fence == 1
        assert disabled_store.unresolved_count() == 0
        with pytest.raises(ModeDisabled):
            disabled_store.bootstrap_legacy(approval(1))
        with pytest.raises(ModeDisabled):
            disabled_store.migrate_to_durable(approval(1))
        with pytest.raises(ModeDisabled):
            disabled_store.rollback_to_legacy(approval(1))
        assert raw_marker(db) == before
    finally:
        db.close()


def test_marker_survives_restart(tmp_path):
    path = tmp_path / "app.sqlite3"
    db = open_database(path)
    try:
        initialize_schema(db)
        store = NativeJobsDeploymentMode(db, enabled=True)
        store.bootstrap_legacy(approval())
        store.migrate_to_durable(approval(1))
    finally:
        db.close()

    db = open_database(path)
    try:
        store = NativeJobsDeploymentMode(db, enabled=True)
        record = store.snapshot()
        assert record is not None
        assert record.mode == MODE_DURABLE
        assert record.revision == 2
        assert record.fence == 2
        assert store.require_mode(MODE_DURABLE, fence=2).mode == MODE_DURABLE
        with pytest.raises(ModeMismatch):
            store.require_mode(MODE_LEGACY)
    finally:
        db.close()


def test_operator_approval_rejects_malformed_input():
    with pytest.raises(ValueError):
        MigrationApproval(operator="", evidence="ticket")
    with pytest.raises(ValueError):
        MigrationApproval(operator="bad\x01", evidence="ticket")
    with pytest.raises(ValueError):
        MigrationApproval(operator="operator-a", evidence="")
    with pytest.raises(ValueError):
        MigrationApproval(operator="operator-a", evidence="ticket",
                          expected_revision=-1)
    with pytest.raises(ValueError):
        MigrationApproval(operator="operator-a", evidence="ticket",
                          legacy_runtime_creation_fenced="yes")
    with pytest.raises(ValueError):
        MigrationApproval(operator="operator-a", evidence="ticket",
                          durable_writer_creation_fenced=1)


def test_no_automatic_recovery_pid_expiry_or_delete_surface(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        initialize_schema(db)
        store = NativeJobsDeploymentMode(db, enabled=True)
        for name in (
            "recover",
            "recover_writer",
            "expire",
            "reset",
            "clear",
            "force_release",
            "takeover",
            "reclaim",
            "release",
        ):
            assert not hasattr(store, name), name

        forbidden = {
            "pid",
            "process_id",
            "expires_at",
            "expiry",
            "heartbeat_at",
            "reaped_at",
            "lease_until",
        }
        for table in (TABLE, admission.TABLE):
            columns = {
                row["name"] for row in db.all(f"PRAGMA table_info({table})")
            }
            assert not columns & forbidden

        app = Path(__file__).resolve().parents[1] / "app"
        for name in (
            "native_jobs_deployment_mode.py",
            "native_jobs_admission.py",
        ):
            source = (app / name).read_text(encoding="utf-8")
            assert "DELETE FROM" not in source
            assert "subprocess" not in source
            assert "asyncio" not in source
            assert "os.kill" not in source
            assert "psutil" not in source
    finally:
        db.close()
