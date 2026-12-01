"""P2-003ah: owner-bound actual approval request for ``native_jobs_start``.

These tests use the real SQLite ``Database`` (WAL, ``BEGIN IMMEDIATE``, foreign
keys and independent connections) and the real
``HighRiskApprovalService.request_snapshot`` / ``_row_policy_current`` policy
producer.  They never boot the Harness, spawn a process or PTY, open a shell,
call a model or touch customer data.  Approval rows created here are produced by
the module under test, not seeded as proof of the request path; the vote and
decision API end-to-end path is covered by
``test_native_jobs_approval_product.py``.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone

import pytest

from app import native_jobs_approval_request as request
from app import native_jobs_start_admission as start
from app.db import Database, dump, now
from app.high_risk_approval import HighRiskApprovalService
from app.native_jobs_approval_request import (
    ApprovalRequestConflict,
    ApprovalRequestDisabled,
    ApprovalRequestForeign,
    ApprovalRequestPolicy,
    ApprovalRequestRevoked,
    ApprovalRequestSchemaError,
    NativeJobsApprovalRequest,
)
from app.native_jobs_start_admission import dual_provenance_ok
from app.security import AppError

OWNER = "user-owner"
ADMIN1 = "user-admin-1"
ADMIN2 = "user-admin-2"
ASSISTANT = "assistant-jobs"
CONVERSATION = "conversation-approval"
RUN = "run-approval-0001"
SESSION = "workspace-" + "a" * 32
KIND = "bash"
LABEL = "echo hello"


class _PolicyHost:
    """Minimal host surface used by the real high-risk policy service."""

    def __init__(self, db):
        self.db = db

    def require(self, table, item_id, user=None):
        row = self.db.one(f"SELECT * FROM {table} WHERE id=?", (item_id,))
        if not row or row.get("deleted") or (user and row.get("user_id") != user["id"]):
            raise AppError(404, "NOT_FOUND", "missing")
        return row

    def require_admin(self, user):
        if user["role"] != "admin":
            raise AppError(403, "ADMIN_REQUIRED", "admin required")


def open_database(path):
    return Database(path, synchronous="NORMAL")


def _expires(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def seed(db, *, conversation_owner: str = OWNER, session_id: str | None = SESSION,
         archived: int = 0, run_status: str = "running",
         runtime_type: str = "harness") -> dict:
    stamp = now()
    for user_id, role in ((OWNER, "member"), (ADMIN1, "admin"), (ADMIN2, "admin")):
        db.execute(
            "INSERT OR IGNORE INTO users(id,username,display_name,password_hash,"
            "role,enabled,created_at) VALUES(?,?,?,?,?,?,?)",
            (user_id, "name-" + user_id, user_id, "hash", role, 1, stamp),
        )
    db.execute(
        "INSERT OR IGNORE INTO assistants(id,name,description,instructions,"
        "enabled,access,connections,revision,deleted) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (ASSISTANT, "jobs", "", "instructions", 1,
         json.dumps({"all_members": True, "user_ids": []}), "[]", 1, 0),
    )
    db.execute(
        "INSERT OR IGNORE INTO conversations(id,user_id,assistant_id,title,"
        "archived,active_run_id,sdk_session_id,sdk_cost_total,created_at,"
        "updated_at,runtime_type,harness_session_id) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (CONVERSATION, conversation_owner, ASSISTANT, "approval", archived,
         None, None, None, stamp, stamp, runtime_type, session_id),
    )
    db.execute(
        "INSERT OR IGNORE INTO runs(id,conversation_id,user_id,"
        "client_request_id,message_id,assistant_message_id,status,error,usage,"
        "created_at,completed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (RUN, CONVERSATION, OWNER, "request-ledger-1", "message-1", None,
         run_status, None, "{}", stamp, None),
    )
    return {"conversation_id": CONVERSATION, "run_id": RUN, "user_id": OWNER}


def policy_service(db) -> HighRiskApprovalService:
    host = _PolicyHost(db)
    service = HighRiskApprovalService(host)
    service.save_policy(
        ASSISTANT,
        {"enabled": True, "allowed_tools": [start.TOOL],
         "admin_allowlist": [ADMIN1, ADMIN2]},
        {"id": ADMIN1, "role": "admin", "enabled": 1},
    )
    return service


def store(db, service, *, clock=None, ttl=600,
          enabled: bool = True) -> NativeJobsApprovalRequest:
    return NativeJobsApprovalRequest(
        db, enabled=enabled, snapshot=service.request_snapshot,
        policy_current=service._row_policy_current, ttl_seconds=ttl,
        clock=clock)


def _request(store_, values, **overrides):
    payload = {
        "conversation_id": values["conversation_id"],
        "client_request_id": overrides.pop("client_request_id", "approval-request-0001"),
        "kind": overrides.pop("kind", KIND),
        "label": overrides.pop("label", LABEL),
        "run_id": overrides.pop("run_id", values["run_id"]),
        "user_id": overrides.pop("user_id", values["user_id"]),
        "expected_session_id": overrides.pop("expected_session_id", SESSION),
    }
    payload.update(overrides)
    return store_.request(**payload)


def _rows(db):
    return db.all("SELECT * FROM native_jobs_approval_request ORDER BY rowid")


def _approvals(db):
    return db.all("SELECT * FROM approvals ORDER BY rowid")


# ---------------------------------------------------------------------------
# Default-off and explicit schema.
# ---------------------------------------------------------------------------

def test_disabled_instance_performs_no_database_access(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        assert request.DEFAULT_ENABLED is False
        disabled = NativeJobsApprovalRequest(db)
        with pytest.raises(ApprovalRequestDisabled):
            disabled.request(
                conversation_id=CONVERSATION,
                client_request_id="approval-request-0001",
                kind=KIND, label=LABEL, run_id=RUN, user_id=OWNER,
                expected_session_id=SESSION,
            )
        assert not db.all(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (request.TABLE,))
    finally:
        db.close()


def test_schema_is_created_only_by_explicit_migration(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        values = seed(db)
        service = policy_service(db)
        with pytest.raises(ApprovalRequestSchemaError):
            _request(store(db, service), values)
        assert not db.all("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (request.TABLE,))
        assert _approvals(db) == []
        request.initialize_schema(db)
        assert _rows(db) == []
        request.initialize_schema(db)
        assert _rows(db) == []
    finally:
        db.close()


def test_partial_table_fails_closed_without_repair(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        db.execute(
            "CREATE TABLE native_jobs_approval_request("
            "conversation_id TEXT, client_request_id TEXT, request_digest TEXT)")
        values = seed(db)
        service = policy_service(db)
        with pytest.raises(ApprovalRequestSchemaError):
            _request(store(db, service), values)
        columns = {row["name"] for row in db.all(
            f"PRAGMA table_info({request.TABLE})")}
        assert columns == {"conversation_id", "client_request_id", "request_digest"}
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Creation and idempotency.
# ---------------------------------------------------------------------------

def test_creates_one_pending_dual_approval_bound_to_the_intent(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        request.initialize_schema(db)
        values = seed(db)
        service = policy_service(db)
        record = _request(store(db, service), values)
        assert record.status == "pending"
        assert record.approval_mode == "dual"
        assert record.required_approvals == 2
        assert record.votes == 0
        assert record.replayed is False
        assert len(record.approval_id) == 32
        assert record.request_digest == start.normalize_intent(KIND, LABEL)[1]
        rows = _rows(db)
        assert len(rows) == 1
        row = rows[0]
        assert row["approval_id"] == record.approval_id
        assert row["conversation_id"] == CONVERSATION
        assert row["harness_session_id"] == SESSION
        assert row["approval_mode"] == "dual"
        assert row["required_approvals"] == 2
        policy = service.policy(ASSISTANT)
        assert row["approval_policy_id"] == policy["policy_id"]
        assert row["approval_policy_revision"] == policy["revision"]
        assert row["approval_policy_digest"] == service._digest_policy(policy)
        assert row["approver_allowlist"] == dump(policy["admin_allowlist"])
        approval = _approvals(db)
        assert len(approval) == 1
        assert approval[0]["tool_name"] == start.TOOL
        assert approval[0]["status"] == "pending"
        assert approval[0]["approval_mode"] == "dual"
        assert approval[0]["required_approvals"] == 2
        assert approval[0]["arguments"] == json.dumps(
            {"kind": KIND, "label": LABEL}, ensure_ascii=False,
            sort_keys=True, separators=(",", ":"))
        # No vote was fabricated by the request.
        assert db.one("SELECT COUNT(*) AS n FROM approval_votes")["n"] == 0
    finally:
        db.close()


def test_replay_returns_the_same_approval_without_a_second_row(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        request.initialize_schema(db)
        values = seed(db)
        service = policy_service(db)
        first = _request(store(db, service), values)
        second = _request(store(db, service), values)
        assert second.replayed is True
        assert second.approval_id == first.approval_id
        assert len(_rows(db)) == len(_approvals(db)) == 1
    finally:
        db.close()


def test_changed_payload_for_the_same_request_conflicts(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        request.initialize_schema(db)
        values = seed(db)
        service = policy_service(db)
        _request(store(db, service), values)
        with pytest.raises(ApprovalRequestConflict) as error:
            _request(store(db, service), values, label="echo changed")
        assert error.value.reason == "request_changed"
        with pytest.raises(ApprovalRequestConflict) as error:
            _request(store(db, service), values,
                     expected_session_id="workspace-" + "b" * 32)
        assert error.value.reason == "session_changed"
        assert len(_rows(db)) == 1
    finally:
        db.close()


def test_a_second_request_for_the_same_intent_conflicts(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        request.initialize_schema(db)
        values = seed(db)
        service = policy_service(db)
        _request(store(db, service), values)
        with pytest.raises(ApprovalRequestConflict) as error:
            _request(store(db, service), values,
                     client_request_id="approval-request-0002")
        assert error.value.reason == "intent_already_requested"
        assert len(_rows(db)) == len(_approvals(db)) == 1
    finally:
        db.close()


def test_unique_indexes_prevent_rebinding(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        request.initialize_schema(db)
        values = seed(db)
        service = policy_service(db)
        record = _request(store(db, service), values)
        # A second request row may not reuse the approval id.
        with pytest.raises(Exception):
            db.execute(
                f"INSERT INTO {request.TABLE}("
                "conversation_id,client_request_id,request_digest,approval_id,"
                "run_id,user_id,harness_session_id,approval_mode,"
                "required_approvals,approver_allowlist,approval_policy_id,"
                "approval_policy_revision,approval_policy_digest,"
                "approval_request_digest,created_at,updated_at) "
                "SELECT 'other-conversation','other-request',request_digest,"
                "approval_id,run_id,user_id,harness_session_id,approval_mode,"
                "required_approvals,approver_allowlist,approval_policy_id,"
                "approval_policy_revision,approval_policy_digest,"
                "approval_request_digest,created_at,updated_at "
                f"FROM {request.TABLE} WHERE approval_id=?",
                (record.approval_id,))
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Server-authoritative policy and alternate-path refusal.
# ---------------------------------------------------------------------------

def test_no_current_dual_policy_refuses_without_writing(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        request.initialize_schema(db)
        values = seed(db)
        service = HighRiskApprovalService(_PolicyHost(db))
        with pytest.raises(ApprovalRequestPolicy) as error:
            _request(store(db, service), values)
        assert error.value.reason == "dual_policy_required"
        assert _rows(db) == [] and _approvals(db) == []
        # An enabled policy that does not list the tool also refuses.
        service.save_policy(
            ASSISTANT,
            {"enabled": True, "allowed_tools": ["mcp__danger__delete"],
             "admin_allowlist": [ADMIN1, ADMIN2]},
            {"id": ADMIN1, "role": "admin", "enabled": 1})
        with pytest.raises(ApprovalRequestPolicy) as error:
            _request(store(db, service), values)
        assert error.value.reason == "tool_not_allowed"
        assert _rows(db) == [] and _approvals(db) == []
    finally:
        db.close()


def test_a_legacy_approval_for_the_same_intent_is_never_adopted(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        request.initialize_schema(db)
        values = seed(db)
        service = policy_service(db)
        arguments = json.dumps({"kind": KIND, "label": LABEL},
                               ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"))
        db.execute(
            "INSERT INTO approvals(id,run_id,user_id,tool_name,arguments,"
            "status,created_at,expires_at,approval_mode) "
            "VALUES(?,?,?,?,?,'allowed',?,?,'single')",
            ("legacy-approval-0001", RUN, OWNER, start.TOOL, arguments,
             now(), _expires(600)))
        with pytest.raises(ApprovalRequestConflict) as error:
            _request(store(db, service), values)
        assert error.value.reason == "approval_exists"
        # The legacy row is untouched and no new approval was created.
        assert _approvals(db)[0]["id"] == "legacy-approval-0001"
        assert _rows(db) == []
    finally:
        db.close()


def test_identity_mismatches_fail_without_writing(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        request.initialize_schema(db)
        values = seed(db, conversation_owner=ADMIN1)
        service = policy_service(db)
        with pytest.raises(ApprovalRequestForeign):
            _request(store(db, service), values)
        assert _rows(db) == [] and _approvals(db) == []

        db.execute("UPDATE conversations SET user_id=? WHERE id=?",
                   (OWNER, CONVERSATION))
        db.execute("UPDATE conversations SET runtime_type='claude' WHERE id=?",
                   (CONVERSATION,))
        with pytest.raises(ApprovalRequestConflict) as error:
            _request(store(db, service), values)
        assert error.value.reason == "session_not_ready"

        db.execute("UPDATE conversations SET runtime_type='harness' WHERE id=?",
                   (CONVERSATION,))
        db.execute("UPDATE conversations SET archived=1 WHERE id=?",
                   (CONVERSATION,))
        with pytest.raises(ApprovalRequestConflict) as error:
            _request(store(db, service), values)
        assert error.value.reason == "archived"

        db.execute("UPDATE conversations SET archived=0 WHERE id=?",
                   (CONVERSATION,))
        db.execute("UPDATE runs SET status='cancelled' WHERE id=?", (RUN,))
        with pytest.raises(ApprovalRequestRevoked):
            _request(store(db, service), values)
        assert _rows(db) == [] and _approvals(db) == []
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Transaction-safe expiry.
# ---------------------------------------------------------------------------

def test_replay_expires_a_due_pending_approval_transactionally(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        request.initialize_schema(db)
        values = seed(db)
        service = policy_service(db)
        state = ["2030-01-01T00:00:00+00:00"]
        clock = lambda: state[0]
        record = _request(store(db, service, clock=clock, ttl=60), values)
        db.execute("UPDATE approvals SET expires_at=? WHERE id=?",
                   ("2030-01-01T00:00:30+00:00", record.approval_id))
        state[0] = "2030-01-01T00:01:00+00:00"
        replay = _request(store(db, service, clock=clock, ttl=60), values)
        assert replay.status == "expired"
        assert replay.expired is True
        approval = db.one("SELECT * FROM approvals WHERE id=?",
                          (record.approval_id,))
        assert approval["status"] == "expired"
        assert approval["decision_source"] == "approval_expiry"
        assert len(_rows(db)) == len(_approvals(db)) == 1
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Projection and provenance.
# ---------------------------------------------------------------------------

def test_projection_reports_policy_change_and_no_provenance(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        request.initialize_schema(db)
        values = seed(db)
        service = policy_service(db)
        record = _request(store(db, service), values)
        assert record.policy_current is True
        service.save_policy(
            ASSISTANT,
            {"enabled": True, "allowed_tools": [start.TOOL],
             "admin_allowlist": [ADMIN1, ADMIN2]},
            {"id": ADMIN1, "role": "admin", "enabled": 1})
        view = store(db, service).snapshot(CONVERSATION, "approval-request-0001")
        assert view is not None
        assert view.status == "pending"
        assert view.policy_current is False
        assert view.provenance_verified is False
    finally:
        db.close()


def _vote(db, approval_id, voter, role="admin", decision="allow"):
    db.execute(
        "INSERT INTO approval_votes(approval_id,voter_id,decision,decided_at,role) "
        "VALUES(?,?,?,?,?)", (approval_id, voter, decision, now(), role))


def test_dual_provenance_requires_two_distinct_allowlisted_admins(tmp_path):
    db = open_database(tmp_path / "app.sqlite3")
    try:
        request.initialize_schema(db)
        values = seed(db)
        service = policy_service(db)
        record = _request(store(db, service), values)
        approval = db.one("SELECT * FROM approvals WHERE id=?",
                          (record.approval_id,))
        assert dual_provenance_ok(db, approval) is False
        # One vote is never enough.
        _vote(db, record.approval_id, ADMIN1)
        db.execute("UPDATE approvals SET status='allowed',decision_source='dual_admin',"
                   "approver_ids=? WHERE id=?",
                   (dump([ADMIN1]), record.approval_id))
        approval = db.one("SELECT * FROM approvals WHERE id=?",
                          (record.approval_id,))
        assert dual_provenance_ok(db, approval) is False
        # A repeated approver id cannot stand in for two distinct administrators.
        db.execute("UPDATE approvals SET approver_ids=? WHERE id=?",
                   (dump([ADMIN1, ADMIN1]), record.approval_id))
        approval = db.one("SELECT * FROM approvals WHERE id=?",
                          (record.approval_id,))
        assert dual_provenance_ok(db, approval) is False
        # A non-allowlisted voter does not count.
        db.execute("DELETE FROM approval_votes WHERE approval_id=?",
                   (record.approval_id,))
        _vote(db, record.approval_id, OWNER)
        db.execute("UPDATE approvals SET approver_ids=? WHERE id=?",
                   (dump([OWNER, ADMIN1]), record.approval_id))
        approval = db.one("SELECT * FROM approvals WHERE id=?",
                          (record.approval_id,))
        assert dual_provenance_ok(db, approval) is False
        # Two distinct allowlisted administrators do.
        db.execute("DELETE FROM approval_votes WHERE approval_id=?",
                   (record.approval_id,))
        _vote(db, record.approval_id, ADMIN1)
        _vote(db, record.approval_id, ADMIN2)
        db.execute("UPDATE approvals SET approver_ids=? WHERE id=?",
                   (dump([ADMIN1, ADMIN2]), record.approval_id))
        approval = db.one("SELECT * FROM approvals WHERE id=?",
                          (record.approval_id,))
        assert dual_provenance_ok(db, approval) is True
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Concurrency and boundaries.
# ---------------------------------------------------------------------------

def _run_concurrently(path, count, values):
    barrier = threading.Barrier(count)
    # Open every connection up front so schema migration is not itself raced;
    # the approval request still serializes on each connection's BEGIN IMMEDIATE.
    databases = [open_database(path) for _ in range(count)]
    results = [None] * count

    def worker(index):
        db = databases[index]
        try:
            service = HighRiskApprovalService(_PolicyHost(db))
            barrier.wait()
            results[index] = _request(store(db, service), values)
        except Exception as error:  # noqa: BLE001 - recorded and asserted
            results[index] = error
        finally:
            db.close()

    threads = [threading.Thread(target=worker, args=(index,))
               for index in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return results


def test_concurrent_same_request_creates_one_approval(tmp_path):
    path = tmp_path / "app.sqlite3"
    db = open_database(path)
    try:
        request.initialize_schema(db)
        values = seed(db)
        policy_service(db)
    finally:
        db.close()
    results = _run_concurrently(path, 2, values)
    # Either two replays or one create plus one replay; never two approvals.
    assert all(not isinstance(item, Exception) for item in results), results
    assert sorted(item.replayed for item in results) == [False, True]
    check = open_database(path)
    try:
        assert len(_rows(check)) == 1
        assert len(_approvals(check)) == 1
    finally:
        check.close()


def test_request_module_has_no_execution_surface():
    with open(request.__file__, encoding="utf-8") as handle:
        source = handle.read()
    for forbidden in (
        "subprocess", "os.system", "create_subprocess", "asyncio.create_subprocess",
        "pty.", "os.fork", "multiprocessing", "socket.", "httpx", "requests.",
        "ctx.jobs.start", "tool-jobs", "terminal-bash", "eval(", "exec(",
    ):
        assert forbidden not in source, forbidden
