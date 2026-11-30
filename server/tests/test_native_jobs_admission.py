"""P2-003aa: durable native Jobs writer admission.

These tests use the production ``Database`` (a real SQLite file with WAL,
``BEGIN IMMEDIATE`` and separate connections).  They never boot the Harness,
spawn a process or PTY, call a provider, open a shell, or touch customer data.
The only state is a synthetic conversation id and an opaque owner token.
"""
from __future__ import annotations

import threading
import uuid
from pathlib import Path

import pytest

from app.db import Database
from app.native_jobs_admission import (
    AdmissionConflict,
    AdmissionDisabled,
    AdmissionForeign,
    AdmissionSchemaError,
    AdmissionStale,
    AdmissionUnavailable,
    NativeJobsWriterAdmission,
    TABLE,
    WriterClaim,
    initialize_schema,
)


class _ExplodingDatabase:
    """Any database access from a disabled default is a test failure."""

    def transaction(self):
        raise AssertionError("disabled admission must not open a transaction")

    def all(self, *args, **kwargs):
        raise AssertionError("disabled admission must not read the database")

    def one(self, *args, **kwargs):
        raise AssertionError("disabled admission must not read the database")

    def execute(self, *args, **kwargs):
        raise AssertionError("disabled admission must not write the database")


def open_database(path):
    # NORMAL keeps the same WAL, foreign-key and BEGIN IMMEDIATE transaction
    # semantics.  These tests exercise cross-connection atomicity, not
    # power-loss fsync behaviour, so the faster diagnostic mode is sufficient.
    return Database(path, synchronous="NORMAL")


def open_store(path, host_instance, *, enabled=True, token_factory=None):
    db = open_database(path)
    store = NativeJobsWriterAdmission(
        db,
        enabled=enabled,
        host_instance=host_instance,
        token_factory=token_factory,
    )
    return db, store


def raw_row(db, conversation_id):
    return db.one(
        f"SELECT conversation_id,generation,owner_token,host_instance,state,"
        f"created_at,updated_at,released_at FROM {TABLE} WHERE conversation_id=?",
        (conversation_id,),
    )


def test_disabled_is_the_default_and_performs_no_database_access():
    store = NativeJobsWriterAdmission(_ExplodingDatabase())
    assert store.enabled is False

    with pytest.raises(AdmissionDisabled) as error:
        store.admit("conversation-a")
    assert error.value.code == "NATIVE_WRITER_ADMISSION_DISABLED"

    with pytest.raises(AdmissionDisabled):
        store.admit("conversation-b", holder={})

    with pytest.raises(AdmissionDisabled):
        store.release(WriterClaim("conversation-a", 1, "forged", "host-a"))


def test_enabled_admit_does_not_create_its_own_schema(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        with pytest.raises(AdmissionSchemaError):
            store.admit("conversation-a")
        assert db.all(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (TABLE,),
        ) == []
    finally:
        db.conn.close()


def test_initialize_schema_only_adds_the_admission_table(tmp_path):
    path = tmp_path / "app.sqlite3"
    db = open_database(path)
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
        assert after - before == {TABLE}
        assert before <= after

        initialize_schema(db)
        assert {
            row["name"]
            for row in db.all("SELECT name FROM sqlite_master WHERE type='table'")
        } == after
    finally:
        db.conn.close()


def test_initialize_schema_is_idempotent_and_retains_records(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        initialize_schema(db)
        initialize_schema(db)
        claim = store.admit("conversation-a")

        initialize_schema(db)

        record = store.snapshot("conversation-a")
        assert record is not None
        assert record.state == "active"
        assert record.generation == 1
        assert raw_row(db, "conversation-a")["owner_token"] == claim.owner_token
    finally:
        db.conn.close()


def test_partial_schema_fails_closed_without_repair(tmp_path):
    path = tmp_path / "app.sqlite3"
    db = open_database(path)
    try:
        db.execute(f"CREATE TABLE {TABLE}(conversation_id TEXT PRIMARY KEY)")
        with pytest.raises(AdmissionSchemaError):
            initialize_schema(db)
        columns = {row["name"] for row in db.all(f"PRAGMA table_info({TABLE})")}
        assert columns == {"conversation_id"}

        store = NativeJobsWriterAdmission(db, enabled=True, host_instance="host-a")
        with pytest.raises(AdmissionSchemaError):
            store.admit("conversation-a")
        with pytest.raises(AdmissionSchemaError):
            store.snapshot("conversation-a")
        assert db.all(f"SELECT * FROM {TABLE}") == []
    finally:
        db.conn.close()


def test_table_without_conversation_primary_key_fails_closed(tmp_path):
    path = tmp_path / "app.sqlite3"
    db = open_database(path)
    try:
        db.execute(
            f"CREATE TABLE {TABLE}("
            "conversation_id TEXT, generation INTEGER, owner_token TEXT, "
            "host_instance TEXT, state TEXT, created_at TEXT, updated_at TEXT, "
            "released_at TEXT)"
        )
        with pytest.raises(AdmissionSchemaError):
            initialize_schema(db)
        store = NativeJobsWriterAdmission(db, enabled=True, host_instance="host-a")
        with pytest.raises(AdmissionSchemaError):
            store.admit("conversation-a")
        assert db.all(f"SELECT * FROM {TABLE}") == []
    finally:
        db.conn.close()


def test_first_admission_writes_one_active_generation_one_record(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        initialize_schema(db)
        claim = store.admit("conversation-a")

        assert claim.conversation_id == "conversation-a"
        assert claim.generation == 1
        assert claim.host_instance == "host-a"
        assert claim.owner_token
        assert claim.owner_token not in repr(claim)

        record = store.snapshot("conversation-a")
        assert record is not None
        assert record.generation == 1
        assert record.host_instance == "host-a"
        assert record.state == "active"
        assert record.released_at is None
        assert not hasattr(record, "owner_token")

        row = raw_row(db, "conversation-a")
        assert row["owner_token"] == claim.owner_token
        assert store.count() == 1
    finally:
        db.conn.close()


def test_second_admission_is_refused_and_does_not_change_the_row(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        initialize_schema(db)
        store.admit("conversation-a")
        before = raw_row(db, "conversation-a")

        with pytest.raises(AdmissionConflict) as error:
            store.admit("conversation-a")
        assert error.value.code == "NATIVE_WRITER_ADMISSION_CONFLICT"
        assert error.value.generation == 1
        assert error.value.state == "active"

        assert raw_row(db, "conversation-a") == before
    finally:
        db.conn.close()


def test_exact_owner_release_then_generation_progresses(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        initialize_schema(db)
        first = store.admit("conversation-a")
        outcome = store.release(first)

        assert outcome.outcome == "released"
        assert outcome.released is True
        assert outcome.generation == 1
        released = raw_row(db, "conversation-a")
        assert released["state"] == "released"
        assert released["generation"] == 1
        assert released["released_at"] is not None
        # The row is retained as evidence; it is not deleted.
        assert released["owner_token"] == first.owner_token
        assert store.count() == 1

        second = store.admit("conversation-a", expected_generation=1)
        assert second.generation == 2
        assert second.owner_token != first.owner_token
        active = raw_row(db, "conversation-a")
        assert active["state"] == "active"
        assert active["generation"] == 2
        assert active["released_at"] is None
        assert active["owner_token"] == second.owner_token

        assert store.release(second).released is True
        assert store.count() == 1
    finally:
        db.conn.close()


def test_release_is_idempotent_for_the_exact_owner(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        initialize_schema(db)
        claim = store.admit("conversation-a")
        first = store.release(claim)
        after_first = raw_row(db, "conversation-a")

        again = store.release(claim)
        after_again = raw_row(db, "conversation-a")

        assert first.released and again.released
        assert again.generation == 1
        assert after_first["released_at"] == after_again["released_at"]
        assert after_first["state"] == after_again["state"] == "released"
        assert store.count() == 1
    finally:
        db.conn.close()


def test_absent_record_is_not_treated_as_release_evidence(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        initialize_schema(db)
        forged = WriterClaim("conversation-a", 1, "forged", "host-a")
        outcome = store.release(forged)

        assert outcome.outcome == "absent"
        assert outcome.released is False
        assert outcome.generation == 0
        assert store.snapshot("conversation-a") is None
        with pytest.raises(AdmissionConflict):
            store.require_current(forged)
        assert store.count() == 0
    finally:
        db.conn.close()


def test_foreign_token_cannot_release_or_change_the_row(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        initialize_schema(db)
        claim = store.admit("conversation-a")
        forged = WriterClaim(
            "conversation-a", claim.generation, "not-the-owner-token", "host-b")

        outcome = store.release(forged)
        assert outcome.outcome == "foreign"
        assert outcome.released is False
        row = raw_row(db, "conversation-a")
        assert row["state"] == "active"
        assert row["owner_token"] == claim.owner_token

        with pytest.raises(AdmissionForeign):
            store.require_current(forged)
        assert store.release(claim).released is True
    finally:
        db.conn.close()


def test_stale_generation_cannot_release_a_newer_record(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        initialize_schema(db)
        old = store.admit("conversation-a")
        assert store.release(old).released is True
        new = store.admit("conversation-a", expected_generation=1)
        stale = WriterClaim(
            "conversation-a", old.generation, old.owner_token, old.host_instance)

        outcome = store.release(stale)
        assert outcome.outcome == "stale"
        assert outcome.released is False
        row = raw_row(db, "conversation-a")
        assert row["state"] == "active"
        assert row["generation"] == 2
        assert row["owner_token"] == new.owner_token

        with pytest.raises(AdmissionStale):
            store.require_current(stale)
        assert store.release(new).released is True
    finally:
        db.conn.close()


def test_expected_generation_is_a_compare_and_swap(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        initialize_schema(db)
        first = store.admit("conversation-a")
        assert store.release(first).released is True
        before = raw_row(db, "conversation-a")

        for wrong in (0, 2):
            with pytest.raises(AdmissionConflict):
                store.admit("conversation-a", expected_generation=wrong)
            assert raw_row(db, "conversation-a") == before
        with pytest.raises(AdmissionConflict):
            store.admit("conversation-a")
        assert raw_row(db, "conversation-a") == before

        second = store.admit("conversation-a", expected_generation=1)
        assert second.generation == 2
        active = raw_row(db, "conversation-a")
        assert active["state"] == "active"
        assert active["generation"] == 2
        assert active["owner_token"] == second.owner_token
    finally:
        db.conn.close()


def test_expected_generation_on_an_empty_conversation_does_not_insert(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        initialize_schema(db)
        with pytest.raises(AdmissionConflict):
            store.admit("conversation-a", expected_generation=1)
        assert raw_row(db, "conversation-a") is None
        assert store.count() == 0

        first = store.admit("conversation-a", expected_generation=0)
        assert first.generation == 1
        assert raw_row(db, "conversation-a")["state"] == "active"
    finally:
        db.conn.close()


def test_unrelated_conversations_are_independent(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        initialize_schema(db)
        first = store.admit("conversation-a")
        second = store.admit("conversation-b")
        assert store.release(first).released is True

        assert store.snapshot("conversation-a").state == "released"
        assert store.snapshot("conversation-b").state == "active"
        assert raw_row(db, "conversation-b")["owner_token"] == second.owner_token
        assert store.count() == 2
        assert store.release(second).released is True
    finally:
        db.conn.close()


def test_two_connections_racing_have_exactly_one_winner(tmp_path):
    path = tmp_path / "app.sqlite3"
    left_db, left = open_store(
        path, "host-left", token_factory=lambda: "left-" + uuid.uuid4().hex)
    right_db, right = open_store(
        path, "host-right", token_factory=lambda: "right-" + uuid.uuid4().hex)
    try:
        initialize_schema(left_db)
        barrier = threading.Barrier(2)
        guard = threading.Lock()
        results = []
        failures = []

        def attempt(store):
            barrier.wait(timeout=10)
            try:
                claim = store.admit("conversation-race")
            except AdmissionConflict:
                with guard:
                    results.append(("conflict", None))
            except BaseException as exc:  # surfaced below without hiding it
                with guard:
                    failures.append(exc)
            else:
                with guard:
                    results.append(("claim", claim))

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
        winners = [claim for outcome, claim in results if outcome == "claim"]
        assert len(winners) == 1, results
        assert sum(1 for outcome, _ in results if outcome == "conflict") == 1

        winner = winners[0]
        row = raw_row(left_db, "conversation-race")
        assert row["state"] == "active"
        assert row["generation"] == 1
        assert row["owner_token"] == winner.owner_token
        assert left.release(winner).released is True
    finally:
        left_db.conn.close()
        right_db.conn.close()


def test_two_connections_racing_after_release_have_one_next_generation_winner(tmp_path):
    path = tmp_path / "app.sqlite3"
    left_db, left = open_store(path, "host-left")
    right_db, right = open_store(path, "host-right")
    try:
        initialize_schema(left_db)
        first = left.admit("conversation-race")
        assert left.release(first).released is True

        barrier = threading.Barrier(2)
        guard = threading.Lock()
        results = []
        failures = []

        def attempt(store):
            barrier.wait(timeout=10)
            try:
                claim = store.admit(
                    "conversation-race", expected_generation=1)
            except AdmissionConflict:
                with guard:
                    results.append(("conflict", None))
            except BaseException as exc:
                with guard:
                    failures.append(exc)
            else:
                with guard:
                    results.append(("claim", claim))

        threads = [
            threading.Thread(target=attempt, args=(left,)),
            threading.Thread(target=attempt, args=(right,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)

        assert not failures, failures
        winners = [claim for outcome, claim in results if outcome == "claim"]
        assert len(winners) == 1, results
        assert sum(1 for outcome, _ in results if outcome == "conflict") == 1

        winner = winners[0]
        assert winner.generation == 2
        row = raw_row(left_db, "conversation-race")
        assert row["state"] == "active"
        assert row["generation"] == 2
        assert row["owner_token"] == winner.owner_token
        assert left.release(winner).released is True
    finally:
        left_db.conn.close()
        right_db.conn.close()


def test_restart_keeps_the_active_record_and_refuses_a_new_writer(tmp_path):
    path = tmp_path / "app.sqlite3"
    first_db = Database(path)
    try:
        initialize_schema(first_db)
        first = NativeJobsWriterAdmission(
            first_db, enabled=True, host_instance="host-before-restart")
        claim = first.admit("conversation-a")
    finally:
        first_db.conn.close()

    second_db = Database(path)
    try:
        initialize_schema(second_db)
        second = NativeJobsWriterAdmission(
            second_db, enabled=True, host_instance="host-after-restart")

        surviving = second.snapshot("conversation-a")
        assert surviving is not None
        assert surviving.state == "active"
        assert surviving.generation == 1
        assert surviving.host_instance == "host-before-restart"

        with pytest.raises(AdmissionConflict):
            second.admit("conversation-a")
        with pytest.raises(AdmissionConflict):
            second.admit("conversation-a", expected_generation=1)

        forged = WriterClaim(
            "conversation-a", claim.generation, "forged-after-restart",
            "host-after-restart")
        outcome = second.release(forged)
        assert outcome.outcome == "foreign"
        assert outcome.released is False
        assert raw_row(second_db, "conversation-a")["state"] == "active"
        assert second.count() == 1
    finally:
        second_db.conn.close()


def test_elapsed_time_and_an_empty_registry_never_clear_an_active_record(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        initialize_schema(db)
        claim = store.admit("conversation-a")
        db.execute(
            f"UPDATE {TABLE} SET created_at=?, updated_at=? WHERE conversation_id=?",
            ("2000-01-01T00:00:00+00:00", "2000-01-01T00:00:00+00:00",
             "conversation-a"),
        )

        record = store.snapshot("conversation-a")
        assert record is not None
        assert record.state == "active"
        assert record.created_at == "2000-01-01T00:00:00+00:00"
        with pytest.raises(AdmissionConflict):
            store.admit("conversation-a")
        assert store.require_current(claim).generation == 1
        assert store.count() == 1
        assert store.release(claim).released is True
    finally:
        db.conn.close()


def test_admission_failure_rolls_back_and_returns_no_claim(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        initialize_schema(db)
        original = db.execute

        def fail_insert(query, values=()):
            if f"INSERT INTO {TABLE}" in query:
                raise RuntimeError("synthetic insert failure")
            return original(query, values)

        db.execute = fail_insert
        holder = {}
        try:
            with pytest.raises(AdmissionUnavailable):
                store.admit("conversation-a", holder=holder)
        finally:
            db.execute = original

        assert holder == {}
        assert store.snapshot("conversation-a") is None
        assert store.count() == 0
        claim = store.admit("conversation-a", expected_generation=0)
        assert claim.generation == 1
    finally:
        db.conn.close()


def test_release_failure_leaves_the_record_active(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        initialize_schema(db)
        claim = store.admit("conversation-a")
        original = db.execute

        def fail_update(query, values=()):
            if f"UPDATE {TABLE}" in query:
                raise RuntimeError("synthetic update failure")
            return original(query, values)

        db.execute = fail_update
        try:
            with pytest.raises(AdmissionUnavailable):
                store.release(claim)
        finally:
            db.execute = original

        row = raw_row(db, "conversation-a")
        assert row["state"] == "active"
        assert row["released_at"] is None
        assert row["owner_token"] == claim.owner_token
        assert store.release(claim).released is True
    finally:
        db.conn.close()


def test_missing_schema_fails_every_operation_closed(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        forged = WriterClaim("conversation-a", 1, "forged", "host-a")
        with pytest.raises(AdmissionSchemaError):
            store.admit("conversation-a")
        with pytest.raises(AdmissionSchemaError):
            store.release(forged)
        with pytest.raises(AdmissionSchemaError):
            store.require_current(forged)
        with pytest.raises(AdmissionSchemaError):
            store.snapshot("conversation-a")
        with pytest.raises(AdmissionSchemaError):
            store.count()
        assert db.all(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (TABLE,),
        ) == []
    finally:
        db.conn.close()


def test_owner_token_collision_fails_closed(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(
        path, "host-a", token_factory=lambda: "fixed-owner-token")
    try:
        initialize_schema(db)
        first = store.admit("conversation-a")
        with pytest.raises(AdmissionUnavailable):
            store.admit("conversation-b")
        assert store.snapshot("conversation-b") is None

        assert store.release(first).released is True
        with pytest.raises(AdmissionUnavailable):
            store.admit("conversation-a", expected_generation=1)
        row = raw_row(db, "conversation-a")
        assert row["state"] == "released"
        assert row["generation"] == 1
        assert row["owner_token"] == first.owner_token
    finally:
        db.conn.close()


def test_disabled_store_cannot_write_even_with_an_exact_claim(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, enabled_store = open_store(path, "host-enabled")
    try:
        initialize_schema(db)
        claim = enabled_store.admit("conversation-a")
        disabled_store = NativeJobsWriterAdmission(
            db, enabled=False, host_instance="host-disabled")

        with pytest.raises(AdmissionDisabled):
            disabled_store.admit("conversation-a")
        with pytest.raises(AdmissionDisabled):
            disabled_store.release(claim)

        assert disabled_store.snapshot("conversation-a").state == "active"
        assert disabled_store.count() == 1
        assert raw_row(db, "conversation-a")["state"] == "active"
        assert enabled_store.release(claim).released is True
    finally:
        db.conn.close()


def test_require_current_checks_exact_identity_and_state(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        initialize_schema(db)
        claim = store.admit("conversation-a")

        current = store.require_current(claim)
        assert current.generation == 1
        assert current.state == "active"
        assert not hasattr(current, "owner_token")

        forged = WriterClaim(
            "conversation-a", claim.generation, "forged-token", "host-a")
        with pytest.raises(AdmissionForeign):
            store.require_current(forged)

        assert store.release(claim).released is True
        with pytest.raises(AdmissionConflict):
            store.require_current(claim)
    finally:
        db.conn.close()


def test_no_recovery_pid_or_expiry_surface(tmp_path):
    path = tmp_path / "app.sqlite3"
    db, store = open_store(path, "host-a")
    try:
        initialize_schema(db)
        for name in (
            "recover",
            "recover_writer",
            "expire",
            "reset",
            "clear",
            "force_release",
            "takeover",
            "reclaim",
        ):
            assert not hasattr(store, name), name

        columns = {
            row["name"] for row in db.all(f"PRAGMA table_info({TABLE})")
        }
        forbidden = {
            "pid",
            "process_id",
            "expires_at",
            "expiry",
            "heartbeat_at",
            "reaped_at",
            "lease_until",
        }
        assert not columns & forbidden

        source = (
            Path(__file__).resolve().parents[1]
            / "app"
            / "native_jobs_admission.py"
        ).read_text(encoding="utf-8")
        assert f"DELETE FROM {TABLE}" not in source
        assert "subprocess" not in source
        assert "asyncio" not in source
    finally:
        db.conn.close()


def test_claim_with_wrong_host_cannot_release_or_read_current(tmp_path):
    db, store = open_store(tmp_path / "app.sqlite3", "host-a")
    try:
        initialize_schema(db)
        claim = store.admit("conversation-a")
        wrong = WriterClaim(claim.conversation_id, claim.generation,
                            claim.owner_token, "host-b")
        with pytest.raises(AdmissionForeign):
            store.require_current(wrong)
        assert store.release(wrong).outcome == "foreign"
        assert store.snapshot("conversation-a").state == "active"
        assert store.release(claim).released
        assert store.release(wrong).outcome == "foreign"
    finally:
        db.close()
