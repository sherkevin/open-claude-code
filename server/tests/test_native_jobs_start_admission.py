"""P2-003ag: owner-bound, non-executing native Jobs start admission contract.

These tests use the real SQLite ``Database`` (WAL, ``BEGIN IMMEDIATE``, foreign
keys and two independent connections).  They never boot the Harness, spawn a
process or PTY, open a shell, call a model or touch customer data.  The only
state is synthetic users/conversations/runs/approvals and admission rows inside
``tmp_path``.
"""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timedelta, timezone

import pytest

from app import native_jobs_start_admission as start
from app.db import Database, dump, now
from app.native_jobs_deployment_mode import (
    MODE_DURABLE,
    MigrationApproval,
    NativeJobsDeploymentMode,
    initialize_schema as initialize_mode_schema,
)
from app.native_jobs_start_admission import (
    NativeJobsStartAdmission,
    StartAdmissionConflict,
    StartAdmissionDisabled,
    StartAdmissionExpired,
    StartAdmissionForeign,
    StartAdmissionModeRefused,
    StartAdmissionRevoked,
    StartAdmissionSchemaError,
    StartAdmissionUnavailable,
    require_dispatch_authorized,
)

OWNER = "user-owner"
OTHER = "user-other"
CONVERSATION = "conversation-start"
RUN = "run-start-0001"
APPROVAL = "approval-start-0001"
SESSION = "workspace-" + "a" * 32
KIND = "bash"
LABEL = "echo hello"


def open_database(path):
    # NORMAL keeps the same WAL, foreign-key and BEGIN IMMEDIATE semantics.
    return Database(path, synchronous="NORMAL")


def _expires(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def _arguments(kind=KIND, label=LABEL) -> str:
    return json.dumps({"kind": kind, "label": label}, ensure_ascii=False,
                      sort_keys=True, separators=(",", ":"))


def seed(db, *, user_id: str = OWNER, conversation_id: str = CONVERSATION,
         run_id: str = RUN, approval_id: str = APPROVAL, kind: str = KIND,
         label: str = LABEL, approval_status: str = "allowed",
         approval_mode: str = "single", expires_in: int = 3600,
         tool_name: str = start.TOOL, arguments: str | None = None,
         run_status: str = "running", runtime_type: str = "harness",
         session_id: str | None = SESSION, archived: int = 0,
         conversation_owner: str | None = None) -> dict:
    """Insert the minimum authoritative rows an admission validates against."""
    conversation_owner = conversation_owner or user_id
    stamp = now()
    for existing_user in dict.fromkeys((user_id, conversation_owner)):
        db.execute(
            "INSERT OR IGNORE INTO users(id,username,display_name,password_hash,"
            "role,enabled,created_at) VALUES(?,?,?,?,?,?,?)",
            (existing_user, "name-" + existing_user, existing_user, "hash",
             "admin", 1, stamp),
        )
    db.execute(
        "INSERT OR IGNORE INTO assistants(id,name,description,instructions,"
        "enabled,access,connections,revision,deleted) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        ("assistant-" + user_id, "assistant", "", "instructions", 1,
         json.dumps({"all_members": True, "user_ids": []}), "[]", 1, 0),
    )
    db.execute(
        "INSERT OR IGNORE INTO conversations(id,user_id,assistant_id,title,"
        "archived,active_run_id,sdk_session_id,sdk_cost_total,created_at,"
        "updated_at,runtime_type,harness_session_id) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (conversation_id, conversation_owner, "assistant-" + user_id,
         "start admission", archived, None, None, None, stamp, stamp,
         runtime_type, session_id),
    )
    db.execute(
        "INSERT OR IGNORE INTO runs(id,conversation_id,user_id,"
        "client_request_id,message_id,assistant_message_id,status,error,usage,"
        "created_at,completed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, conversation_id, user_id, "request-ledger-1", "message-1",
         None, run_status, None, "{}", stamp, None),
    )
    db.execute(
        "INSERT OR REPLACE INTO approvals(id,run_id,user_id,tool_name,"
        "arguments,status,created_at,expires_at,approval_mode) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (approval_id, run_id, user_id, tool_name,
         arguments if arguments is not None else _arguments(kind, label),
         approval_status, stamp, _expires(expires_in), approval_mode),
    )
    return {"conversation_id": conversation_id, "run_id": run_id,
            "approval_id": approval_id, "user_id": user_id,
            "kind": kind, "label": label}


def admit(store, values, *, authorize=None, **overrides):
    payload = {
        "conversation_id": values["conversation_id"],
        "client_request_id": overrides.pop("client_request_id", "start-request-0001"),
        "kind": overrides.pop("kind", values["kind"]),
        "label": overrides.pop("label", values["label"]),
        "approval_id": overrides.pop("approval_id", values["approval_id"]),
        "run_id": overrides.pop("run_id", values["run_id"]),
        "user_id": overrides.pop("user_id", values["user_id"]),
        "expected_session_id": SESSION,
        "authorize": authorize,
    }
    payload.update(overrides)
    return store.admit(**payload)


def bootstrap_mode(db, mode=MODE_DURABLE):
    initialize_mode_schema(db)
    store = NativeJobsDeploymentMode(db, enabled=True)
    store.bootstrap_legacy(MigrationApproval(
        operator="operator", evidence="ticket",
        legacy_runtime_creation_fenced=True, durable_writer_creation_fenced=True))
    if mode == MODE_DURABLE:
        store.migrate_to_durable(MigrationApproval(
            operator="operator", evidence="ticket", expected_revision=1,
            legacy_runtime_creation_fenced=True,
            durable_writer_creation_fenced=True))
    return store


def _table(db):
    return db.all("SELECT * FROM native_jobs_start_admission ORDER BY rowid")


def _table_exists(db):
    return bool(db.all(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
        (start.TABLE,)))


def _index_exists(db):
    return bool(db.all(
        "SELECT name FROM sqlite_master WHERE type='index' AND name=?",
        ("native_jobs_start_admission_approval",)))


# ---------------------------------------------------------------------------
# Default-off and explicit schema.
# ---------------------------------------------------------------------------

def test_disabled_instance_performs_no_database_access(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        assert start.DEFAULT_ENABLED is False
        store = NativeJobsStartAdmission(db)
        with pytest.raises(StartAdmissionDisabled):
            store.admit(conversation_id=CONVERSATION,
                        client_request_id="start-request-0001", kind=KIND,
                        label=LABEL, approval_id=APPROVAL, run_id=RUN,
                        user_id=OWNER, expected_session_id=SESSION)
        # A disabled host never changes schema.
        assert not _table_exists(db)
    finally:
        db.close()


def test_schema_is_created_only_by_explicit_migration(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionSchemaError):
            admit(store, seed(db))
        assert not _table_exists(db)
        # Reads fail closed too: a missing table is never an empty result.
        with pytest.raises(StartAdmissionSchemaError):
            store.snapshot(CONVERSATION, "start-request-0001")

        start.initialize_schema(db)
        assert _table_exists(db) and _index_exists(db)
        assert _table(db) == []
        # Idempotent: re-running changes nothing.
        start.initialize_schema(db)
        assert _table(db) == []
        assert store.snapshot(CONVERSATION, "start-request-0001") is None
    finally:
        db.close()


def test_partial_table_fails_closed_without_repair(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        db.execute("CREATE TABLE native_jobs_start_admission("
                   "conversation_id TEXT, client_request_id TEXT, "
                   "request_digest TEXT)")
        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionSchemaError):
            admit(store, seed(db))
        columns = {row["name"] for row in db.all(
            f"PRAGMA table_info({start.TABLE})")}
        assert columns == {"conversation_id", "client_request_id", "request_digest"}
    finally:
        db.close()


def test_non_table_object_with_admission_name_fails_closed(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        db.execute(f"CREATE VIEW {start.TABLE} AS SELECT 1 AS conversation_id")
        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionSchemaError):
            admit(store, seed(db))
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Admission, replay and conflict.
# ---------------------------------------------------------------------------

def test_admits_one_owner_bound_non_executing_intent(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db)
        store = NativeJobsStartAdmission(db, enabled=True)
        record = admit(store, values)
        assert record.state == "admitted"
        assert record.replayed is False
        assert record.conversation_id == CONVERSATION
        assert record.user_id == OWNER
        assert record.harness_session_id == SESSION
        assert len(record.request_digest) == 64
        row = _table(db)[0]
        assert row["execution_enabled"] == 0
        assert row["dispatch"] == "not_performed"
        assert row["producer"] == "unavailable"
        assert row["containment"] == "unproven"
        assert row["completion_evidence"] == "none"
        # The canonical digest is the approval's immutable argument digest.
        assert row["request_digest"] == record.request_digest
        # Dispatch is never authorized while producer/containment are unproven.
        with pytest.raises(StartAdmissionUnavailable) as error:
            require_dispatch_authorized(record)
        assert error.value.reason == "producer_unproven"
    finally:
        db.close()


def test_replay_returns_the_same_record_without_a_second_row(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db)
        store = NativeJobsStartAdmission(db, enabled=True)
        first = admit(store, values)
        second = admit(store, values)
        assert second.replayed is True
        assert second.created_at == first.created_at
        assert second.request_digest == first.request_digest
        assert len(_table(db)) == 1
    finally:
        db.close()


def test_replay_survives_a_later_revocation_without_new_side_effects(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db)
        store = NativeJobsStartAdmission(db, enabled=True)
        admit(store, values)
        db.execute("UPDATE approvals SET status='denied' WHERE id=?", (APPROVAL,))
        # Idempotent replay returns the recorded admission; it never dispatches.
        replay = admit(store, values)
        assert replay.replayed is True
        assert len(_table(db)) == 1
    finally:
        db.close()


def test_changed_payload_for_the_same_request_conflicts(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db)
        store = NativeJobsStartAdmission(db, enabled=True)
        admit(store, values)
        with pytest.raises(StartAdmissionConflict) as error:
            admit(store, values, label="echo changed")
        assert error.value.reason == "request_changed"
        assert len(_table(db)) == 1
    finally:
        db.close()


def test_changed_approval_for_the_same_request_conflicts(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db)
        store = NativeJobsStartAdmission(db, enabled=True)
        admit(store, values)
        # A different approval id, same request id: still a changed intent.
        other_approval = "approval-start-0002"
        db.execute(
            "INSERT INTO approvals(id,run_id,user_id,tool_name,arguments,"
            "status,created_at,expires_at,approval_mode) "
            "VALUES(?,?,?,?,?,?,?,?,'single')",
            (other_approval, RUN, OWNER, start.TOOL, _arguments(), "allowed",
             now(), _expires(3600)))
        with pytest.raises(StartAdmissionConflict) as error:
            admit(store, values, approval_id=other_approval)
        assert error.value.reason == "request_changed"
    finally:
        db.close()


def test_one_approval_authorizes_only_one_start_intent(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db)
        store = NativeJobsStartAdmission(db, enabled=True)
        admit(store, values)
        with pytest.raises(StartAdmissionConflict) as error:
            admit(store, values, client_request_id="start-request-0002")
        assert error.value.reason == "approval_reused"
        assert len(_table(db)) == 1
    finally:
        db.close()


def test_the_unique_approval_index_enforces_the_invariant(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        seed(db, approval_id=APPROVAL)
        db.execute(
            "INSERT INTO native_jobs_start_admission("
            "conversation_id,client_request_id,request_digest,approval_id,"
            "run_id,user_id,harness_session_id,state,execution_enabled,dispatch,"
            "producer,containment,completion_evidence,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,'admitted',0,'not_performed','unavailable',"
            "'unproven','none',?,?)",
            (CONVERSATION, "start-request-0001", "0" * 64, APPROVAL, RUN, OWNER,
             SESSION, now(), now()))
        with pytest.raises(Exception):
            db.execute(
                "INSERT INTO native_jobs_start_admission("
                "conversation_id,client_request_id,request_digest,approval_id,"
                "run_id,user_id,harness_session_id,state,execution_enabled,"
                "dispatch,producer,containment,completion_evidence,created_at,"
                "updated_at) VALUES(?,?,?,?,?,?,?,'admitted',0,"
                "'not_performed','unavailable','unproven','none',?,?)",
                (CONVERSATION, "start-request-0002", "1" * 64, APPROVAL, RUN,
                 OWNER, SESSION, now(), now()))
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Approval validity: pending, revoked, expired, mismatched.
# ---------------------------------------------------------------------------

def test_pending_approval_is_refused(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db, approval_status="pending")
        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionConflict) as error:
            admit(store, values)
        assert error.value.reason == "approval_pending"
        assert _table(db) == []
    finally:
        db.close()


@pytest.mark.parametrize("status", ["denied", "expired", "cancelled", "revoked"])
def test_revoked_approval_is_never_reused(tmp_path, status):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db, approval_status=status)
        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionRevoked):
            admit(store, values)
        assert _table(db) == []
    finally:
        db.close()


def test_allowed_but_expired_approval_is_refused(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db, expires_in=-1)
        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionExpired) as error:
            admit(store, values)
        assert error.value.reason == "approval_expired"
        assert _table(db) == []
    finally:
        db.close()


def test_unknown_approval_status_fails_closed(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db, approval_status="teleported")
        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionUnavailable):
            admit(store, values)
        assert _table(db) == []
    finally:
        db.close()


def test_wrong_tool_is_refused(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db, tool_name="other_tool")
        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionConflict) as error:
            admit(store, values)
        assert error.value.reason == "approval_tool"
    finally:
        db.close()


def test_approval_arguments_must_match_the_canonical_intent(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db, arguments=_arguments(label="a different command"))
        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionConflict) as error:
            admit(store, values)
        assert error.value.reason == "approval_mismatch"
        assert _table(db) == []
    finally:
        db.close()


def test_non_canonical_approval_arguments_fail_closed(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db, arguments="not json")
        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionConflict) as error:
            admit(store, values)
        assert error.value.reason == "approval_arguments_invalid"
    finally:
        db.close()


def test_cancelled_run_is_refused(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db, run_status="cancelled")
        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionRevoked):
            admit(store, values)
        assert _table(db) == []
    finally:
        db.close()


def test_dual_approval_requires_a_current_policy_binding(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db, approval_mode="dual")
        # Give the dual approval the exact provenance the decision API writes.
        admins = ["admin-one", "admin-two"]
        for admin_id in admins:
            db.execute(
                "INSERT OR IGNORE INTO users(id,username,display_name,"
                "password_hash,role,enabled,created_at) VALUES(?,?,?,?,?,?,?)",
                (admin_id, admin_id, admin_id, "hash", "admin", 1, now()))
        arguments = json.loads(_arguments())
        snapshot_digest = hashlib.sha256(
            dump({"tool": start.TOOL, "arguments": arguments}).encode("utf-8")
        ).hexdigest()
        db.execute(
            "UPDATE approvals SET decision_source='dual_admin',"
            "required_approvals=2,approver_allowlist=?,approver_ids=?,"
            "approval_request_digest=? WHERE id=?",
            (dump(admins), dump(admins), snapshot_digest, APPROVAL))
        for admin_id in admins:
            db.execute(
                "INSERT INTO approval_votes(approval_id,voter_id,decision,"
                "decided_at,role) VALUES(?,?,'allow',?,'admin')",
                (APPROVAL, admin_id, now()))
        # Without an authoritative policy check the binding is unverifiable.
        with pytest.raises(StartAdmissionRevoked) as error:
            admit(NativeJobsStartAdmission(db, enabled=True), values)
        assert error.value.reason == "policy_unverifiable"
        # A revoked policy is refused.
        with pytest.raises(StartAdmissionRevoked) as error:
            admit(NativeJobsStartAdmission(
                db, enabled=True, approval_current=lambda _row: False), values)
        assert error.value.reason == "policy_changed"
        # Only a still-current policy admits.
        record = admit(NativeJobsStartAdmission(
            db, enabled=True, approval_current=lambda _row: True), values)
        assert record.state == "admitted"
        assert len(_table(db)) == 1
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Identity: foreign owner, conversation, run or approval.
# ---------------------------------------------------------------------------

def test_foreign_conversation_owner_is_refused(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db, conversation_owner=OTHER)
        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionForeign):
            admit(store, values)
        assert _table(db) == []
    finally:
        db.close()


def test_foreign_run_is_refused(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db)
        # A run that belongs to another conversation.
        db.execute(
            "INSERT INTO conversations(id,user_id,assistant_id,title,archived,"
            "created_at,updated_at,runtime_type,harness_session_id) "
            "VALUES(?,?,?,?,?,?,?,'harness',?)",
            ("conversation-other", OWNER, "assistant-" + OWNER, "other", 0,
             now(), now(), SESSION))
        db.execute(
            "INSERT INTO runs(id,conversation_id,user_id,client_request_id,"
            "message_id,status,created_at) VALUES(?,?,?,?,?,?,?)",
            ("run-foreign", "conversation-other", OWNER, "request-ledger-x",
             "message-x", "running", now()))
        db.execute("UPDATE approvals SET run_id='run-foreign' WHERE id=?",
                   (APPROVAL,))
        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionForeign):
            admit(store, values)
    finally:
        db.close()


def test_foreign_approval_owner_is_refused(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db)
        db.execute("UPDATE approvals SET user_id=? WHERE id=?", (OTHER, APPROVAL))
        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionForeign):
            admit(store, values)
    finally:
        db.close()


def test_missing_rows_are_foreign_not_server_errors(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionForeign):
            store.admit(conversation_id=CONVERSATION,
                        client_request_id="start-request-0001", kind=KIND,
                        label=LABEL, approval_id=APPROVAL, run_id=RUN,
                        user_id=OWNER, expected_session_id=SESSION)
        assert _table(db) == []
    finally:
        db.close()


def test_conversation_without_a_bound_session_conflicts(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db, session_id=None)
        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionConflict) as error:
            admit(store, values)
        assert error.value.reason == "session_not_ready"
    finally:
        db.close()


def test_archived_conversation_conflicts(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db, archived=1)
        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionConflict) as error:
            admit(store, values)
        assert error.value.reason == "archived"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Deployment mode guard.
# ---------------------------------------------------------------------------

def test_mode_guard_refusal_leaves_no_admission_row(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db)

        def refuse():
            raise StartAdmissionModeRefused("legacy", reason="deployment_mode")

        store = NativeJobsStartAdmission(db, enabled=True)
        with pytest.raises(StartAdmissionModeRefused):
            admit(store, values, authorize=refuse)
        assert _table(db) == []
    finally:
        db.close()


def test_authoritative_durable_marker_admits(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        bootstrap_mode(db, MODE_DURABLE)
        values = seed(db)
        from app.native_jobs_deployment_mode import require_current_mode
        store = NativeJobsStartAdmission(db, enabled=True)
        record = admit(store, values,
                       authorize=lambda: require_current_mode(db, MODE_DURABLE))
        assert record.state == "admitted"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Concurrency: independent connections serialize on BEGIN IMMEDIATE.
# ---------------------------------------------------------------------------

def _run_concurrently(path, payloads):
    results: list = [None] * len(payloads)
    barrier = threading.Barrier(len(payloads))
    # Open every connection up front so schema migration is not itself raced;
    # admission still serializes on each connection's BEGIN IMMEDIATE.
    databases = [open_database(path) for _ in payloads]

    def worker(index, payload):
        db = databases[index]
        try:
            barrier.wait()
            store = NativeJobsStartAdmission(db, enabled=True)
            results[index] = admit(store, payload[0], **payload[1])
        except Exception as error:  # noqa: BLE001 - recorded and asserted
            results[index] = error
        finally:
            db.close()

    threads = [threading.Thread(target=worker, args=(index, payload))
               for index, payload in enumerate(payloads)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return results


def test_concurrent_same_request_admits_exactly_once(tmp_path):
    path = tmp_path / "app.sqlite3"
    db = open_database(path)
    try:
        start.initialize_schema(db)
        values = seed(db)
    finally:
        db.close()

    results = _run_concurrently(path, [(values, {}), (values, {})])
    assert all(not isinstance(result, Exception) for result in results), results
    assert sorted(result.replayed for result in results) == [False, True]
    check = open_database(path)
    try:
        rows = _table(check)
        assert len(rows) == 1
        assert rows[0]["execution_enabled"] == 0
    finally:
        check.close()


def test_concurrent_different_requests_reusing_one_approval_admit_once(tmp_path):
    path = tmp_path / "app.sqlite3"
    db = open_database(path)
    try:
        start.initialize_schema(db)
        values = seed(db)
    finally:
        db.close()

    results = _run_concurrently(path, [
        (values, {"client_request_id": "start-request-0001"}),
        (values, {"client_request_id": "start-request-0002"}),
    ])
    admitted = [r for r in results if not isinstance(r, Exception)]
    conflicts = [r for r in results if isinstance(r, StartAdmissionConflict)]
    assert len(admitted) == 1 and len(conflicts) == 1, results
    assert conflicts[0].reason == "approval_reused"
    check = open_database(path)
    try:
        assert len(_table(check)) == 1
    finally:
        check.close()


# ---------------------------------------------------------------------------
# Precise boundaries: no execution surface.
# ---------------------------------------------------------------------------

def test_start_admission_module_has_no_execution_surface():
    with open(start.__file__, encoding="utf-8") as handle:
        source = handle.read()
    for forbidden in (
        "subprocess", "os.system", "create_subprocess", "asyncio.create_subprocess",
        "pty.", "os.fork", "multiprocessing", "socket.", "httpx", "requests.",
        "ctx.jobs.start", "tool-jobs", "terminal-bash", "eval(", "exec(",
    ):
        assert forbidden not in source, forbidden


def test_dispatch_refuses_any_non_record_input():
    with pytest.raises(TypeError):
        require_dispatch_authorized({"state": "admitted"})


def test_snapshot_and_count_are_read_only(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db)
        store = NativeJobsStartAdmission(db, enabled=True)
        admit(store, values)
        before = _table(db)
        assert store.count() == 1
        assert store.snapshot(CONVERSATION, "start-request-0001").state == "admitted"
        assert store.snapshot(CONVERSATION, "missing-request-0001") is None
        assert _table(db) == before
    finally:
        db.close()


def test_controller_approval_expiry_during_lock_wait(tmp_path, monkeypatch):
    from contextlib import contextmanager
    db = open_database(tmp_path / "app.sqlite3")
    try:
        start.initialize_schema(db)
        values = seed(db)
        db.execute("UPDATE approvals SET expires_at=? WHERE id=?",
                   ("2030-01-01T00:00:01+00:00", APPROVAL))
        time_state = ["2030-01-01T00:00:00+00:00"]
        original = db.transaction

        @contextmanager
        def after_wait():
            with original():
                time_state[0] = "2030-01-01T00:00:02+00:00"
                yield

        monkeypatch.setattr(db, "transaction", after_wait)
        store = NativeJobsStartAdmission(db, enabled=True, clock=lambda: time_state[0])
        with pytest.raises(StartAdmissionExpired):
            admit(store, values)
        assert _table(db) == []
    finally:
        db.close()
