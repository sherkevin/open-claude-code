"""Owner-bound, non-executing *actual approval request* for ``native_jobs_start``.

This is the request half of the native Jobs start seam.  It asks the existing
dual-administrator policy engine for exactly one approval, then records the
immutable binding between that approval and the canonical start intent.  It
does **not** implement a second approval engine, a scheduler or a producer.

What is reused
--------------
* ``HighRiskApprovalService.request_snapshot`` produces the server-authoritative
  policy id, revision, digest, allowlist and required vote count.
* The existing ``approvals`` / ``approval_votes`` tables and the existing
  ``POST /api/v1/approvals/{id}/decision`` route remain the only way to cast a
  vote.  :meth:`HighRiskApprovalService.record_vote` enforces two distinct
  allowlisted administrators.
* The later start admission consumes the approval only when it is still
  ``allowed``, unexpired, policy-current and carries verified vote provenance.

What is added
-------------
The isolated ``native_jobs_approval_request`` table binds one
``(conversation_id, client_request_id)`` to one server-generated ``approval_id``
and to the exact owner, bound Harness session, run, canonical intent digest and
policy snapshot.  A unique ``(run_id, request_digest)`` index prevents a second
approval for the same canonical intent in one run; a unique ``approval_id``
index prevents one approval from being re-bound.  Replaying the same request
returns the same approval.  Changing any bound field is a conflict.

The route never accepts an approval id, arguments, status, voter list or policy
from the caller: those values are generated and persisted server-side.  It also
never starts a job, allocates a PTY, opens a shell, spawns a process, calls a
model or performs a network request.  A successful response is an approval
request only; the related start admission remains ``execution_enabled=false``,
``dispatch="not_performed"``, ``producer="unavailable"`` and
``containment="unproven"``.

Expiry and revocation
---------------------
Pending approvals use the host's existing ``approval_seconds`` window.  A replay
inside one transaction marks a due approval ``expired`` before returning it.
The decision route already refuses expired and policy-stale votes; the start
admission refuses expired, denied, revoked and policy-stale approvals.  No row
is deleted and no automatic retry is performed.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Literal

from .db import dump, uid
from .native_jobs_start_admission import (
    TOOL, StartAdmissionConflict, dual_provenance_ok, identifier,
    normalize_intent,
)

TABLE = "native_jobs_approval_request"
SCHEMA_VERSION = "native-jobs-approval-request/v1"

DEFAULT_ENABLED = False
DEFAULT_TTL_SECONDS = 600
MAX_TTL_SECONDS = 86400
MAX_APPROVERS = 100

APPROVAL_MODE = "dual"
REQUIRED_APPROVALS = 2
STATE_PENDING = "pending"
STATE_ALLOWED = "allowed"
STATES = frozenset({"pending", "allowed", "denied", "expired", "cancelled",
                    "revoked"})

_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS native_jobs_approval_request(
        conversation_id TEXT NOT NULL,
        client_request_id TEXT NOT NULL,
        request_digest TEXT NOT NULL CHECK(length(request_digest) = 64),
        approval_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        user_id TEXT NOT NULL,
        harness_session_id TEXT NOT NULL,
        approval_mode TEXT NOT NULL CHECK(approval_mode = 'dual'),
        required_approvals INTEGER NOT NULL CHECK(required_approvals = 2),
        approver_allowlist TEXT NOT NULL,
        approval_policy_id TEXT NOT NULL,
        approval_policy_revision INTEGER NOT NULL,
        approval_policy_digest TEXT NOT NULL
            CHECK(length(approval_policy_digest) = 64),
        approval_request_digest TEXT NOT NULL
            CHECK(length(approval_request_digest) = 64),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY(conversation_id, client_request_id)
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS native_jobs_approval_request_approval
    ON native_jobs_approval_request(approval_id)
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS native_jobs_approval_request_intent
    ON native_jobs_approval_request(run_id, request_digest)
    """,
    """
    CREATE INDEX IF NOT EXISTS native_jobs_approval_request_owner
    ON native_jobs_approval_request(user_id, created_at)
    """,
)

_REQUIRED_COLUMNS = frozenset({
    "conversation_id", "client_request_id", "request_digest", "approval_id",
    "run_id", "user_id", "harness_session_id", "approval_mode",
    "required_approvals", "approver_allowlist", "approval_policy_id",
    "approval_policy_revision", "approval_policy_digest",
    "approval_request_digest", "created_at", "updated_at",
})

_SELECT_COLUMNS = (
    "conversation_id,client_request_id,request_digest,approval_id,run_id,"
    "user_id,harness_session_id,approval_mode,required_approvals,"
    "approver_allowlist,approval_policy_id,approval_policy_revision,"
    "approval_policy_digest,approval_request_digest,created_at,updated_at"
)


class ApprovalRequestError(RuntimeError):
    """Base class for native Jobs approval-request failures."""

    code = "NATIVE_JOBS_APPROVAL_REQUEST_ERROR"

    def __init__(self, message: str, *, reason: str = "unspecified"):
        super().__init__(message)
        self.reason = reason


class ApprovalRequestDisabled(ApprovalRequestError):
    """The feature is off; no database access was performed."""

    code = "NATIVE_JOBS_APPROVAL_REQUEST_DISABLED"


class ApprovalRequestConflict(ApprovalRequestError):
    """The request id or canonical intent is already bound differently."""

    code = "NATIVE_JOBS_APPROVAL_REQUEST_CONFLICT"


class ApprovalRequestForeign(ApprovalRequestError):
    """The conversation, run or user is absent or belongs to another owner."""

    code = "NATIVE_JOBS_APPROVAL_REQUEST_FOREIGN"


class ApprovalRequestRevoked(ApprovalRequestError):
    """The run was cancelled or interrupted before the approval request."""

    code = "NATIVE_JOBS_APPROVAL_REQUEST_REVOKED"


class ApprovalRequestPolicy(ApprovalRequestError):
    """No current dual-administrator policy authorizes this exact intent."""

    code = "NATIVE_JOBS_APPROVAL_REQUEST_POLICY"


class ApprovalRequestModeRefused(ApprovalRequestError):
    """The authoritative deployment marker is not ``durable`` for this host."""

    code = "NATIVE_JOBS_APPROVAL_REQUEST_MODE"


class ApprovalRequestSchemaError(ApprovalRequestError):
    """The isolated request table or its unique indexes are absent/partial."""

    code = "NATIVE_JOBS_APPROVAL_REQUEST_SCHEMA"


class ApprovalRequestUnavailable(ApprovalRequestError):
    """Persistence, readback or an unverifiable server-side state."""

    code = "NATIVE_JOBS_APPROVAL_REQUEST_UNAVAILABLE"


@dataclass(frozen=True)
class ApprovalRequestRecord:
    """Read-only projection of one actual approval request."""

    conversation_id: str
    client_request_id: str
    request_digest: str
    approval_id: str
    run_id: str
    user_id: str
    harness_session_id: str
    approval_mode: Literal["dual"]
    required_approvals: int
    approval_policy_id: str
    approval_policy_revision: int
    approval_policy_digest: str
    approval_request_digest: str
    status: str
    expired: bool
    policy_current: bool
    votes: int
    approver_ids: tuple[str, ...]
    provenance_verified: bool
    created_at: str
    updated_at: str
    replayed: bool = False


def _identifier(value, label: str) -> str:
    try:
        return identifier(value, label)
    except StartAdmissionConflict as exc:
        raise ApprovalRequestConflict(str(exc), reason=exc.reason) from exc


def _intent(kind, label) -> tuple[str, str]:
    try:
        return normalize_intent(kind, label)
    except StartAdmissionConflict as exc:
        raise ApprovalRequestConflict(str(exc), reason=exc.reason) from exc


def _parse_time(value) -> datetime:
    if type(value) is not str or not value:
        raise ApprovalRequestUnavailable(
            "native Jobs approval timestamp is missing",
            reason="timestamp_invalid",
        )
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ApprovalRequestUnavailable(
            "native Jobs approval timestamp is invalid",
            reason="timestamp_invalid",
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _add_seconds(value: str, seconds: int) -> str:
    return (_parse_time(value) + timedelta(seconds=seconds)).isoformat()


def _json_list(value) -> list | None:
    try:
        parsed = json.loads(value or "[]")
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, list) else None


def _tables(db) -> set[str]:
    return {row["name"] for row in db.all(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def _unique_index(db, columns: list[str]) -> bool:
    for index in db.all(f"PRAGMA index_list({TABLE})"):
        if not index["unique"]:
            continue
        found = [row["name"] for row in db.all(
            f"PRAGMA index_info({index['name']})")]
        if found == columns:
            return True
    return False


def _require_schema(db) -> None:
    """Fail closed unless the exact table, key and unique indexes exist."""
    if TABLE not in _tables(db):
        raise ApprovalRequestSchemaError(
            "native Jobs approval-request table is not initialized",
            reason="schema_missing",
        )
    info = {row["name"]: row for row in db.all(f"PRAGMA table_info({TABLE})")}
    missing = _REQUIRED_COLUMNS - set(info)
    if missing:
        raise ApprovalRequestSchemaError(
            "native Jobs approval-request table is partial; missing columns: "
            + ", ".join(sorted(missing)),
            reason="schema_partial",
        )
    primary_key = sorted(
        (row["pk"], name) for name, row in info.items() if row["pk"])
    if primary_key != [(1, "conversation_id"), (2, "client_request_id")]:
        raise ApprovalRequestSchemaError(
            "native Jobs approval-request table must use "
            "(conversation_id, client_request_id) as its primary key",
            reason="schema_key",
        )
    if not _unique_index(db, ["approval_id"]):
        raise ApprovalRequestSchemaError(
            "native Jobs approval-request table must have a unique approval_id index",
            reason="schema_index",
        )
    if not _unique_index(db, ["run_id", "request_digest"]):
        raise ApprovalRequestSchemaError(
            "native Jobs approval-request table must have a unique "
            "(run_id, request_digest) index",
            reason="schema_index",
        )


def initialize_schema(db) -> None:
    """Explicitly create the isolated approval-request table and indexes.

    This never inserts, repairs a partial table or touches any product table.
    Running it again is harmless and changes no existing record.
    """
    if db is None:
        raise TypeError("a host database is required")
    try:
        with db.transaction():
            if TABLE not in _tables(db):
                for statement in _SCHEMA_STATEMENTS:
                    db.execute(statement)
            _require_schema(db)
    except ApprovalRequestError:
        raise
    except Exception as exc:
        raise ApprovalRequestUnavailable(
            "native Jobs approval-request schema initialization failed",
            reason="schema_init_failed",
        ) from exc


class NativeJobsApprovalRequest:
    """One canonical approval request per conversation/request pair.

    ``snapshot`` is the existing high-risk policy producer
    (``request_snapshot(run, tool, arguments)``); ``policy_current`` is the
    existing policy-revalidation callback.  Both are injected so this module
    cannot invent policy or votes.  ``enabled`` defaults to false and a
    disabled instance performs no database access in :meth:`request`.
    """

    def __init__(self, db, *, enabled: bool = DEFAULT_ENABLED,
                 snapshot: Callable[[dict, str, dict], dict | None] | None = None,
                 policy_current: Callable[[dict], bool] | None = None,
                 ttl_seconds: int = DEFAULT_TTL_SECONDS, clock=None):
        if db is None:
            raise TypeError("a host database is required")
        if type(enabled) is not bool:
            raise ValueError("enabled must be a bool")
        if snapshot is not None and not callable(snapshot):
            raise TypeError("snapshot must be callable")
        if policy_current is not None and not callable(policy_current):
            raise TypeError("policy_current must be callable")
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= MAX_TTL_SECONDS:
            raise ValueError("ttl_seconds must be a bounded positive integer")
        self.db = db
        self.enabled = enabled
        self._snapshot = snapshot
        self._policy_current = policy_current
        self._ttl_seconds = ttl_seconds
        self._clock = clock or _now

    # -- read-only --------------------------------------------------------
    def snapshot(self, conversation_id: str,
                 client_request_id: str) -> ApprovalRequestRecord | None:
        conversation_id = _identifier(conversation_id, "conversation id")
        client_request_id = _identifier(client_request_id, "client request id")
        try:
            _require_schema(self.db)
            row = self.db.one(
                f"SELECT {_SELECT_COLUMNS} FROM {TABLE} "
                "WHERE conversation_id=? AND client_request_id=?",
                (conversation_id, client_request_id),
            )
        except ApprovalRequestError:
            raise
        except Exception as exc:
            raise ApprovalRequestUnavailable(
                "native Jobs approval-request read failed",
                reason="read_failed",
            ) from exc
        return self._project(row, replayed=True) if row is not None else None

    def count(self) -> int:
        try:
            _require_schema(self.db)
            row = self.db.one(f"SELECT COUNT(*) AS total FROM {TABLE}")
        except ApprovalRequestError:
            raise
        except Exception as exc:
            raise ApprovalRequestUnavailable(
                "native Jobs approval-request count failed",
                reason="read_failed",
            ) from exc
        return int(row["total"])

    # -- write ------------------------------------------------------------
    def request(self, *, conversation_id: str, client_request_id: str,
                kind: str, label: str, run_id: str, user_id: str,
                expected_session_id: str, authorize=None) -> ApprovalRequestRecord:
        """Atomically create one dual-admin approval bound to the exact intent.

        The caller supplies only the intent, run and expected session.  The
        approval id, canonical arguments, policy snapshot, allowlist, vote
        requirement and expiry are all generated server-side inside one
        ``BEGIN IMMEDIATE`` transaction.  ``authorize`` is an optional
        synchronous callback (the authoritative deployment mode) executed in
        that transaction before any write.
        """
        if not self.enabled:
            raise ApprovalRequestDisabled(
                "native Jobs approval request is disabled",
                reason="disabled",
            )
        if authorize is not None and not callable(authorize):
            raise TypeError("authorize must be callable")
        conversation_id = _identifier(conversation_id, "conversation id")
        client_request_id = _identifier(client_request_id, "client request id")
        run_id = _identifier(run_id, "run id")
        user_id = _identifier(user_id, "user id")
        expected_session_id = _identifier(expected_session_id, "expected session id")
        encoded, digest = _intent(kind, label)
        arguments = json.loads(encoded)
        try:
            with self.db.transaction():
                _require_schema(self.db)
                if authorize is not None:
                    # Same BEGIN IMMEDIATE transaction as the approval insert:
                    # a concurrent mode transition is serialized with it.
                    authorize()
                conversation = self.db.one(
                    "SELECT * FROM conversations WHERE id=?", (conversation_id,))
                user = self.db.one("SELECT * FROM users WHERE id=?", (user_id,))
                run = self.db.one("SELECT * FROM runs WHERE id=?", (run_id,))
                session_id = self._require_identity(
                    conversation, user, run,
                    conversation_id=conversation_id, run_id=run_id,
                    user_id=user_id,
                )
                if session_id != expected_session_id:
                    raise ApprovalRequestConflict(
                        "the requested Harness session changed before the approval request",
                        reason="session_changed",
                    )
                existing = self.db.one(
                    f"SELECT {_SELECT_COLUMNS} FROM {TABLE} "
                    "WHERE conversation_id=? AND client_request_id=?",
                    (conversation_id, client_request_id),
                )
                if existing is not None:
                    self._require_same_binding(
                        existing, request_digest=digest, run_id=run_id,
                        user_id=user_id, session_id=session_id)
                    # Idempotent replay: refresh only a due expiry transition.
                    self._expire_if_due(existing["approval_id"], self._clock())
                    return self._project(existing, replayed=True)
                stamp = self._clock()
                duplicate = self.db.one(
                    f"SELECT conversation_id,client_request_id FROM {TABLE} "
                    "WHERE run_id=? AND request_digest=?", (run_id, digest))
                if duplicate is not None:
                    raise ApprovalRequestConflict(
                        "this canonical intent already has an approval request in this run",
                        reason="intent_already_requested",
                    )
                if self._snapshot is None:
                    raise ApprovalRequestPolicy(
                        "dual-administrator policy producer is unavailable",
                        reason="policy_unavailable",
                    )
                snapshot = self._snapshot(run, TOOL, arguments)
                self._require_dual_snapshot(snapshot, arguments)
                # Never adopt a pre-existing approval (for example a legacy
                # single-user row) for the same run/tool/arguments.
                clash = self.db.one(
                    "SELECT id FROM approvals WHERE run_id=? AND tool_name=? "
                    "AND arguments=?", (run_id, TOOL, encoded))
                if clash is not None:
                    raise ApprovalRequestConflict(
                        "an approval for this exact intent already exists",
                        reason="approval_exists",
                    )
                approval_id = uid()
                expires_at = _add_seconds(stamp, self._ttl_seconds)
                self.db.execute(
                    "INSERT INTO approvals(id,run_id,user_id,tool_name,arguments,"
                    "status,created_at,expires_at,strategy,approval_mode,"
                    "required_approvals,approver_allowlist,approver_ids,"
                    "approval_policy_id,approval_policy_revision,"
                    "approval_policy_digest,approval_request_digest,"
                    "subagent_child_id) "
                    "VALUES(?,?,?,?,?,'pending',?,?,'dual','dual',2,?,'[]',"
                    "?,?,?,?,NULL)",
                    (approval_id, run_id, user_id, TOOL, encoded, stamp,
                     expires_at, dump(snapshot["approver_allowlist"]),
                     snapshot["approval_policy_id"],
                     snapshot["approval_policy_revision"],
                     snapshot["approval_policy_digest"],
                     snapshot["approval_request_digest"]),
                )
                self.db.execute(
                    f"INSERT INTO {TABLE}("
                    "conversation_id,client_request_id,request_digest,approval_id,"
                    "run_id,user_id,harness_session_id,approval_mode,"
                    "required_approvals,approver_allowlist,approval_policy_id,"
                    "approval_policy_revision,approval_policy_digest,"
                    "approval_request_digest,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,'dual',2,?,?,?,?,?,?,?)",
                    (conversation_id, client_request_id, digest, approval_id,
                     run_id, user_id, session_id,
                     dump(snapshot["approver_allowlist"]),
                     snapshot["approval_policy_id"],
                     snapshot["approval_policy_revision"],
                     snapshot["approval_policy_digest"],
                     snapshot["approval_request_digest"], stamp, stamp),
                )
                written = self.db.one(
                    f"SELECT {_SELECT_COLUMNS} FROM {TABLE} "
                    "WHERE conversation_id=? AND client_request_id=?",
                    (conversation_id, client_request_id),
                )
                approval = self.db.one(
                    "SELECT * FROM approvals WHERE id=?", (approval_id,))
                if not self._is_exact_write(
                        written, approval, request_digest=digest,
                        approval_id=approval_id, run_id=run_id,
                        user_id=user_id, session_id=session_id):
                    raise ApprovalRequestUnavailable(
                        "native Jobs approval request was not durable",
                        reason="not_durable",
                    )
                return self._project(written, approval=approval, replayed=False)
        except ApprovalRequestError:
            raise
        except Exception as exc:
            raise ApprovalRequestUnavailable(
                "native Jobs approval-request persistence failed",
                reason="persistence_failed",
            ) from exc

    # -- helpers ----------------------------------------------------------
    @staticmethod
    def _require_identity(conversation, user, run, *, conversation_id, run_id,
                          user_id) -> str:
        if (conversation is None
                or conversation.get("user_id") != user_id
                or conversation.get("deleted")):
            raise ApprovalRequestForeign(
                "conversation does not belong to this owner",
                reason="conversation_foreign",
            )
        if user is None or not user.get("enabled"):
            raise ApprovalRequestForeign(
                "user is disabled or absent",
                reason="user_foreign",
            )
        session_id = conversation.get("harness_session_id")
        if (conversation.get("runtime_type") != "harness"
                or type(session_id) is not str or not session_id):
            raise ApprovalRequestConflict(
                "conversation has no exact bound Harness session",
                reason="session_not_ready",
            )
        if conversation.get("archived"):
            raise ApprovalRequestConflict(
                "conversation is archived",
                reason="archived",
            )
        if (run is None
                or run.get("conversation_id") != conversation_id
                or run.get("user_id") != user_id):
            raise ApprovalRequestForeign(
                "run does not belong to this conversation and owner",
                reason="run_foreign",
            )
        if run.get("status") in {"cancelled", "interrupted"}:
            raise ApprovalRequestRevoked(
                "run was cancelled or interrupted before the approval request",
                reason="run_cancelled",
            )
        return session_id

    @staticmethod
    def _require_dual_snapshot(snapshot, arguments) -> None:
        if not isinstance(snapshot, dict):
            raise ApprovalRequestPolicy(
                "dual-administrator policy producer returned no snapshot",
                reason="dual_policy_required",
            )
        if snapshot.get("approval_mode") != APPROVAL_MODE:
            raise ApprovalRequestPolicy(
                "approval policy is not dual-administrator",
                reason="dual_policy_required",
            )
        if snapshot.get("tool_allowed") is not True:
            raise ApprovalRequestPolicy(
                "native Jobs start is not in the dual-approval allowlist",
                reason="tool_not_allowed",
            )
        if snapshot.get("required_approvals") != REQUIRED_APPROVALS:
            raise ApprovalRequestPolicy(
                "dual approval must require exactly two administrators",
                reason="required_approvals",
            )
        allowlist = snapshot.get("approver_allowlist")
        if (not isinstance(allowlist, list)
                or not 2 <= len(allowlist) <= MAX_APPROVERS
                or any(type(item) is not str or not item for item in allowlist)
                or len(set(allowlist)) != len(allowlist)):
            raise ApprovalRequestPolicy(
                "dual approval needs two distinct administrators",
                reason="approver_allowlist",
            )
        expected = hashlib.sha256(
            dump({"tool": TOOL, "arguments": arguments}).encode("utf-8")
        ).hexdigest()
        if snapshot.get("approval_request_digest") != expected:
            raise ApprovalRequestUnavailable(
                "approval policy snapshot does not bind this exact intent",
                reason="snapshot_digest",
            )

    @staticmethod
    def _require_same_binding(existing, *, request_digest: str, run_id: str,
                              user_id: str, session_id: str) -> None:
        if (existing.get("request_digest") != request_digest
                or existing.get("run_id") != run_id
                or existing.get("user_id") != user_id
                or existing.get("harness_session_id") != session_id):
            raise ApprovalRequestConflict(
                "this request id was already used for a different approval request",
                reason="request_changed",
            )

    def _expire_if_due(self, approval_id: str, stamp: str) -> None:
        approval = self.db.one(
            "SELECT id,status,expires_at FROM approvals WHERE id=?",
            (approval_id,))
        if approval is None or approval.get("status") != STATE_PENDING:
            return
        if _parse_time(approval.get("expires_at")) > _parse_time(stamp):
            return
        # Transactional, conditional transition: a concurrent vote either wins
        # (row no longer pending) or sees ``expired``; no row is removed.
        self.db.execute(
            "UPDATE approvals SET status='expired',decided_at=?,"
            "decision_source='approval_expiry' WHERE id=? AND status='pending'",
            (stamp, approval_id),
        )

    def _project(self, row, *, approval=None,
                 replayed: bool = True) -> ApprovalRequestRecord:
        if row is None:
            raise ApprovalRequestUnavailable(
                "native Jobs approval-request row is missing",
                reason="record_missing",
            )
        if approval is None:
            approval = self.db.one(
                "SELECT * FROM approvals WHERE id=?", (row["approval_id"],))
        if approval is None:
            raise ApprovalRequestUnavailable(
                "the bound approval is missing",
                reason="approval_missing",
            )
        if (approval.get("tool_name") != TOOL
                or approval.get("run_id") != row["run_id"]
                or approval.get("user_id") != row["user_id"]
                or approval.get("approval_mode") != APPROVAL_MODE
                or approval.get("required_approvals") != REQUIRED_APPROVALS):
            raise ApprovalRequestUnavailable(
                "the bound approval does not match this request",
                reason="approval_mismatch",
            )
        try:
            arguments = json.loads(approval.get("arguments"))
        except (TypeError, ValueError) as exc:
            raise ApprovalRequestUnavailable(
                "the bound approval arguments are not JSON",
                reason="approval_arguments_invalid",
            ) from exc
        if type(arguments) is not dict or set(arguments) != {"kind", "label"}:
            raise ApprovalRequestUnavailable(
                "the bound approval arguments are not a canonical intent",
                reason="approval_arguments_invalid",
            )
        try:
            canonical, digest = _intent(arguments["kind"], arguments["label"])
        except ApprovalRequestConflict as exc:
            raise ApprovalRequestUnavailable(
                "the bound approval arguments are not a canonical intent",
                reason="approval_arguments_invalid",
            ) from exc
        if canonical != approval.get("arguments") or digest != row["request_digest"]:
            raise ApprovalRequestUnavailable(
                "the bound approval does not authorize this exact intent",
                reason="approval_mismatch",
            )
        if (row.get("approver_allowlist") != approval.get("approver_allowlist")
                or row.get("approval_policy_id") != approval.get("approval_policy_id")
                or row.get("approval_policy_revision") != approval.get("approval_policy_revision")
                or row.get("approval_policy_digest") != approval.get("approval_policy_digest")
                or row.get("approval_request_digest") != approval.get("approval_request_digest")):
            raise ApprovalRequestUnavailable(
                "the bound approval policy snapshot changed",
                reason="policy_snapshot_mismatch",
            )
        status = approval.get("status")
        if status not in STATES:
            raise ApprovalRequestUnavailable(
                "the bound approval has an unknown status",
                reason="approval_status_invalid",
            )
        stamp = self._clock()
        expired = _parse_time(approval.get("expires_at")) <= _parse_time(stamp)
        if status == STATE_PENDING and expired:
            # Projection only; the replay write path commits the transition.
            status = "expired"
        policy_current = False
        if self._policy_current is not None:
            try:
                policy_current = self._policy_current(approval) is True
            except Exception:
                policy_current = False
        votes = self.db.one(
            "SELECT COUNT(DISTINCT voter_id) AS total FROM approval_votes "
            "WHERE approval_id=? AND decision='allow'", (row["approval_id"],))
        approver_ids = _json_list(approval.get("approver_ids")) or []
        voted = self.db.one(
            f"SELECT COUNT(*) AS total FROM {TABLE} WHERE approval_id=?",
            (row["approval_id"],))
        if voted is not None and int(voted["total"]) != 1:
            raise ApprovalRequestUnavailable(
                "one approval is bound to multiple request rows",
                reason="binding_not_unique",
            )
        provenance = bool(
            status == STATE_ALLOWED
            and policy_current
            and dual_provenance_ok(self.db, approval)
        )
        return ApprovalRequestRecord(
            conversation_id=row["conversation_id"],
            client_request_id=row["client_request_id"],
            request_digest=row["request_digest"],
            approval_id=row["approval_id"],
            run_id=row["run_id"],
            user_id=row["user_id"],
            harness_session_id=row["harness_session_id"],
            approval_mode=APPROVAL_MODE,
            required_approvals=REQUIRED_APPROVALS,
            approval_policy_id=row["approval_policy_id"],
            approval_policy_revision=int(row["approval_policy_revision"]),
            approval_policy_digest=row["approval_policy_digest"],
            approval_request_digest=row["approval_request_digest"],
            status=status,
            expired=expired,
            policy_current=policy_current,
            votes=int(votes["total"]) if votes else 0,
            approver_ids=tuple(
                item for item in approver_ids if type(item) is str),
            provenance_verified=provenance,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            replayed=replayed,
        )

    @staticmethod
    def _is_exact_write(request_row, approval, *, request_digest, approval_id,
                        run_id, user_id, session_id) -> bool:
        return bool(
            request_row is not None
            and approval is not None
            and request_row.get("request_digest") == request_digest
            and request_row.get("approval_id") == approval_id
            and request_row.get("run_id") == run_id
            and request_row.get("user_id") == user_id
            and request_row.get("harness_session_id") == session_id
            and request_row.get("approval_mode") == APPROVAL_MODE
            and request_row.get("required_approvals") == REQUIRED_APPROVALS
            and approval.get("id") == approval_id
            and approval.get("run_id") == run_id
            and approval.get("user_id") == user_id
            and approval.get("tool_name") == TOOL
            and approval.get("status") == STATE_PENDING
            and approval.get("approval_mode") == APPROVAL_MODE
            and approval.get("required_approvals") == REQUIRED_APPROVALS
            and approval.get("approver_ids") == "[]"
            and approval.get("approval_policy_id") == request_row.get("approval_policy_id")
            and approval.get("approval_policy_revision") == request_row.get("approval_policy_revision")
            and approval.get("approval_policy_digest") == request_row.get("approval_policy_digest")
            and approval.get("approval_request_digest") == request_row.get("approval_request_digest")
        )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
