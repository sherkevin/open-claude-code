"""Owner-bound, non-executing admission for a native Jobs start intent.

This is the product-facing *start admission* seam in front of the durable
native Jobs writer.  It records one canonical ``(conversation, request)``
intent only after the host has re-verified, inside one SQLite
``BEGIN IMMEDIATE`` transaction:

* the conversation owner and the exact bound Harness session;
* the request ledger row (``runs``) the approval belongs to;
* one *already granted* approval (``approvals``) for the fixed
  ``native_jobs_start`` tool, still ``allowed`` and unexpired, whose immutable
  argument digest equals this canonical intent;
* the authoritative ``durable`` deployment marker.

It never starts a job, allocates a PTY, opens a shell, spawns a process, calls a
model or performs a network request.  A successful admission is stored with
``execution_enabled = 0``, ``dispatch = 'not_performed'``,
``producer = 'unavailable'`` and ``containment = 'unproven'``; the response
says exactly that.  No ``running``/``succeeded`` status is ever manufactured.

Why the producer is deliberately absent
---------------------------------------
P2-003af proved with a real detached child that a host Popen reaped, an empty
Jobs registry and a settled job record do **not** prove that the job child or
its descendants exited.  Until every writer has an exact exit/containment proof
and a production producer exists, dispatch cannot be authorized.  A valid
intent is therefore *admitted but non-executing*; actual dispatch is rejected
as unavailable by :func:`require_dispatch_authorized`.  This module is the
exact hook a future producer must call after acquiring the P2-003ad durable
writer claim, and it is intentionally the only place that decision is made.

Storage and idempotency
-----------------------
The isolated ``native_jobs_start_admission`` table is *not* in
``app.db.SCHEMA``.  Creating it is an explicit, additive migration step
(:func:`initialize_schema`); a default-off host does not change product schema
merely by importing this module.  The primary key ``(conversation_id,
client_request_id)`` makes a replayed request return the same record, while a
changed payload, a changed approval/run binding, or reuse of an approval by a
different request is a conflict.  A unique ``approval_id`` index enforces
"one approval authorizes at most one start intent" at the database level.  A
released/denied/expired approval is never reused and no row is deleted.

Boundaries
----------
This is not a scheduler, supervisor, lease, heartbeat, recovery or cross-host
protocol.  There is no ``recover``/``expire``/``reset``/``takeover`` or
``force_release`` API, no automatic claim release, and no cross-host recovery.
An active writer admission (P2-003aa) is not read, changed or released here.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Literal

TABLE = "native_jobs_start_admission"
SCHEMA_VERSION = "native-jobs-start-admission/v1"

#: The only tool this admission authorizes.  The approval row must name it.
TOOL = "native_jobs_start"

STATE_ADMITTED = "admitted"
STATES = (STATE_ADMITTED,)

DISPATCH_NOT_PERFORMED = "not_performed"
PRODUCER_UNAVAILABLE = "unavailable"
CONTAINMENT_UNPROVEN = "unproven"
COMPLETION_EVIDENCE_NONE = "none"

DEFAULT_ENABLED = False
MAX_IDENTIFIER = 128
MAX_KIND = 64
MAX_LABEL = 4096
MAX_REQUEST_BYTES = 8192
MAX_DIGEST = 64

APPROVAL_ALLOWED = "allowed"
APPROVAL_PENDING = "pending"
APPROVAL_REVOKED = frozenset({"denied", "expired", "cancelled", "revoked"})

_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS native_jobs_start_admission(
        conversation_id TEXT NOT NULL,
        client_request_id TEXT NOT NULL,
        request_digest TEXT NOT NULL
            CHECK(length(request_digest) = 64),
        approval_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        user_id TEXT NOT NULL,
        harness_session_id TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state = 'admitted'),
        execution_enabled INTEGER NOT NULL CHECK(execution_enabled = 0),
        dispatch TEXT NOT NULL CHECK(dispatch = 'not_performed'),
        producer TEXT NOT NULL CHECK(producer = 'unavailable'),
        containment TEXT NOT NULL CHECK(containment = 'unproven'),
        completion_evidence TEXT NOT NULL CHECK(completion_evidence = 'none'),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY(conversation_id, client_request_id)
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS native_jobs_start_admission_approval
    ON native_jobs_start_admission(approval_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS native_jobs_start_admission_owner
    ON native_jobs_start_admission(user_id, created_at)
    """,
)

_REQUIRED_COLUMNS = frozenset(
    {
        "conversation_id",
        "client_request_id",
        "request_digest",
        "approval_id",
        "run_id",
        "user_id",
        "harness_session_id",
        "state",
        "execution_enabled",
        "dispatch",
        "producer",
        "containment",
        "completion_evidence",
        "created_at",
        "updated_at",
    }
)

_SELECT_COLUMNS = (
    "conversation_id,client_request_id,request_digest,approval_id,run_id,"
    "user_id,harness_session_id,state,execution_enabled,dispatch,producer,"
    "containment,completion_evidence,created_at,updated_at"
)


class StartAdmissionError(RuntimeError):
    """Base class for native Jobs start-admission failures."""

    code = "NATIVE_JOBS_START_ADMISSION_ERROR"

    def __init__(self, message: str, *, reason: str = "unspecified"):
        super().__init__(message)
        self.reason = reason


class StartAdmissionDisabled(StartAdmissionError):
    """The feature is off; no database access was performed."""

    code = "NATIVE_JOBS_START_ADMISSION_DISABLED"


class StartAdmissionConflict(StartAdmissionError):
    """The request or approval is not the one already admitted."""

    code = "NATIVE_JOBS_START_ADMISSION_CONFLICT"


class StartAdmissionForeign(StartAdmissionError):
    """The conversation, run or approval belongs to another owner."""

    code = "NATIVE_JOBS_START_ADMISSION_FOREIGN"


class StartAdmissionRevoked(StartAdmissionError):
    """The approval was denied, cancelled or lost its policy binding."""

    code = "NATIVE_JOBS_START_ADMISSION_REVOKED"


class StartAdmissionExpired(StartAdmissionError):
    """The approval is still ``allowed`` but its validity window elapsed."""

    code = "NATIVE_JOBS_START_ADMISSION_EXPIRED"


class StartAdmissionModeRefused(StartAdmissionError):
    """The authoritative deployment marker is not ``durable`` for this claim."""

    code = "NATIVE_JOBS_START_ADMISSION_MODE"


class StartAdmissionSchemaError(StartAdmissionError):
    """The admission table or its unique approval index is absent/partial."""

    code = "NATIVE_JOBS_START_ADMISSION_SCHEMA"


class StartAdmissionUnavailable(StartAdmissionError):
    """Persistence, readback or an unverifiable producer/containment state."""

    code = "NATIVE_JOBS_START_ADMISSION_UNAVAILABLE"


def _identifier(value, label: str) -> str:
    if type(value) is not str or not 1 <= len(value) <= MAX_IDENTIFIER:
        raise StartAdmissionConflict(
            f"{label} must be a non-empty string of at most {MAX_IDENTIFIER} characters",
            reason="identifier_invalid",
        )
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise StartAdmissionConflict(
            f"{label} must not contain control characters",
            reason="identifier_invalid",
        )
    return value


def _label(value) -> str:
    if type(value) is not str or not 1 <= len(value) <= MAX_LABEL:
        raise StartAdmissionConflict(
            f"label must be a non-empty string of at most {MAX_LABEL} characters",
            reason="label_invalid",
        )
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise StartAdmissionConflict(
            "label must not contain control characters",
            reason="label_invalid",
        )
    return value


def _kind(value) -> str:
    if type(value) is not str or not 1 <= len(value) <= MAX_KIND:
        raise StartAdmissionConflict(
            f"kind must be a non-empty string of at most {MAX_KIND} characters",
            reason="kind_invalid",
        )
    if not value[0].isalnum() or any(
            not (character.isalnum() or character in "_.:-") for character in value):
        raise StartAdmissionConflict(
            "kind must be a bounded status token", reason="kind_invalid")
    return value


def _canonical(value) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    )


def _digest(value) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_time(value) -> datetime:
    if type(value) is not str or not value:
        raise StartAdmissionUnavailable(
            "native Jobs start admission timestamp is missing",
            reason="timestamp_invalid",
        )
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise StartAdmissionUnavailable(
            "native Jobs start admission timestamp is invalid",
            reason="timestamp_invalid",
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


@dataclass(frozen=True)
class StartAdmissionRecord:
    """Read-only projection of one admitted start intent.

    ``request_digest`` is the canonical SHA-256 of ``{"kind", "label"}``.  It
    is not a secret; the approval's immutable arguments must digest to it.
    """

    conversation_id: str
    client_request_id: str
    request_digest: str
    approval_id: str
    run_id: str
    user_id: str
    harness_session_id: str
    state: Literal["admitted"]
    created_at: str
    updated_at: str
    replayed: bool = False


def _tables(db) -> set[str]:
    return {row["name"] for row in db.all(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def _unique_approval_index(db) -> bool:
    for index in db.all(f"PRAGMA index_list({TABLE})"):
        if not index["unique"]:
            continue
        columns = [row["name"] for row in db.all(
            f"PRAGMA index_info({index['name']})")]
        if columns == ["approval_id"]:
            return True
    return False


def _require_schema(db) -> None:
    """Fail closed unless the exact table, key and unique approval index exist."""
    if TABLE not in _tables(db):
        raise StartAdmissionSchemaError(
            "native Jobs start-admission table is not initialized",
            reason="schema_missing",
        )
    info = {row["name"]: row for row in db.all(f"PRAGMA table_info({TABLE})")}
    missing = _REQUIRED_COLUMNS - set(info)
    if missing:
        raise StartAdmissionSchemaError(
            "native Jobs start-admission table is partial; missing columns: "
            + ", ".join(sorted(missing)),
            reason="schema_partial",
        )
    primary_key = sorted(
        (row["pk"], name) for name, row in info.items() if row["pk"])
    if primary_key != [(1, "conversation_id"), (2, "client_request_id")]:
        raise StartAdmissionSchemaError(
            "native Jobs start-admission table must use "
            "(conversation_id, client_request_id) as its primary key",
            reason="schema_key",
        )
    if not _unique_approval_index(db):
        raise StartAdmissionSchemaError(
            "native Jobs start-admission table must have a unique approval_id index",
            reason="schema_index",
        )


def initialize_schema(db) -> None:
    """Explicitly create the isolated start-admission table and indexes.

    This is the migration hook a release process must run before enabling the
    feature.  It only creates the table/indexes; it never inserts, repairs a
    partial table, deletes a row or touches any product table.  Running it
    again is harmless and changes no existing record.
    """
    if db is None:
        raise TypeError("a host database is required")
    try:
        with db.transaction():
            if TABLE not in _tables(db):
                for statement in _SCHEMA_STATEMENTS:
                    db.execute(statement)
            _require_schema(db)
    except StartAdmissionError:
        raise
    except Exception as exc:
        raise StartAdmissionUnavailable(
            "native Jobs start-admission schema initialization failed",
            reason="schema_init_failed",
        ) from exc


def _record(row: dict, *, replayed: bool) -> StartAdmissionRecord:
    try:
        if row["state"] != STATE_ADMITTED:
            raise StartAdmissionUnavailable(
                "native Jobs start admission row has an unknown state",
                reason="state_invalid",
            )
        if row["execution_enabled"] != 0:
            raise StartAdmissionUnavailable(
                "native Jobs start admission row is executable",
                reason="execution_state_invalid",
            )
        if (row["dispatch"] != DISPATCH_NOT_PERFORMED
                or row["producer"] != PRODUCER_UNAVAILABLE
                or row["containment"] != CONTAINMENT_UNPROVEN
                or row["completion_evidence"] != COMPLETION_EVIDENCE_NONE):
            raise StartAdmissionUnavailable(
                "native Jobs start admission row claims unavailable evidence",
                reason="evidence_state_invalid",
            )
        if (type(row["request_digest"]) is not str
                or len(row["request_digest"]) != MAX_DIGEST):
            raise StartAdmissionUnavailable(
                "native Jobs start admission digest is invalid",
                reason="digest_invalid",
            )
        return StartAdmissionRecord(
            conversation_id=row["conversation_id"],
            client_request_id=row["client_request_id"],
            request_digest=row["request_digest"],
            approval_id=row["approval_id"],
            run_id=row["run_id"],
            user_id=row["user_id"],
            harness_session_id=row["harness_session_id"],
            state=STATE_ADMITTED,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            replayed=replayed,
        )
    except StartAdmissionError:
        raise
    except Exception as exc:
        raise StartAdmissionUnavailable(
            "native Jobs start admission row is invalid",
            reason="record_invalid",
        ) from exc


def require_dispatch_authorized(record: StartAdmissionRecord) -> None:
    """Refuse actual dispatch: no authoritative producer/containment proof exists.

    A recorded intent is deliberately non-executing.  P2-003af showed that a
    host Popen reap, an empty Jobs registry and a settled job status do not
    prove the job child or its descendants exited, so this function always
    fails closed.  A future producer must replace this refusal only after every
    writer has an exact exit/containment proof; until then the intent stays
    ``admitted`` and non-executing.
    """
    if type(record) is not StartAdmissionRecord:
        raise TypeError("an exact native Jobs start admission is required")
    raise StartAdmissionUnavailable(
        "native Jobs producer and containment are unproven; dispatch is unavailable",
        reason="producer_unproven",
    )


class NativeJobsStartAdmission:
    """One canonical admitted start intent per conversation/request pair.

    ``db`` is the host ``Database`` (or a duck type exposing ``transaction``,
    ``one``, ``all`` and ``execute``).  Every write uses the host's existing
    ``BEGIN IMMEDIATE`` transaction; this class never opens a second connection,
    starts a thread, schedules work, launches a process, reads a PID or calls
    the network.  ``enabled`` defaults to false and a disabled instance performs
    no database access in :meth:`admit`.
    """

    def __init__(self, db, *, enabled: bool = DEFAULT_ENABLED,
                 approval_current: Callable[[dict], bool] | None = None,
                 clock=None):
        if db is None:
            raise TypeError("a host database is required")
        if type(enabled) is not bool:
            raise ValueError("enabled must be a bool")
        if approval_current is not None and not callable(approval_current):
            raise TypeError("approval_current must be callable")
        self.db = db
        self.enabled = enabled
        self._approval_current = approval_current
        self._clock = clock or _timestamp

    # -- read-only --------------------------------------------------------
    def snapshot(self, conversation_id: str,
                 client_request_id: str) -> StartAdmissionRecord | None:
        conversation_id = _identifier(conversation_id, "conversation id")
        client_request_id = _identifier(client_request_id, "client request id")
        try:
            _require_schema(self.db)
            row = self.db.one(
                f"SELECT {_SELECT_COLUMNS} FROM {TABLE} "
                "WHERE conversation_id=? AND client_request_id=?",
                (conversation_id, client_request_id),
            )
        except StartAdmissionError:
            raise
        except Exception as exc:
            raise StartAdmissionUnavailable(
                "native Jobs start admission read failed",
                reason="read_failed",
            ) from exc
        return _record(row, replayed=True) if row is not None else None

    def count(self) -> int:
        try:
            _require_schema(self.db)
            row = self.db.one(f"SELECT COUNT(*) AS total FROM {TABLE}")
        except StartAdmissionError:
            raise
        except Exception as exc:
            raise StartAdmissionUnavailable(
                "native Jobs start admission count failed",
                reason="read_failed",
            ) from exc
        return int(row["total"])

    # -- write ------------------------------------------------------------
    def admit(self, *, conversation_id: str, client_request_id: str,
              kind: str, label: str, approval_id: str, run_id: str,
              user_id: str, expected_session_id: str, authorize=None) -> StartAdmissionRecord:
        """Atomically admit one canonical owner-bound, non-executing intent.

        The whole decision is one ``BEGIN IMMEDIATE`` transaction: identity,
        run/approval binding, approval validity, canonical digest and replay or
        insert.  ``authorize`` is an optional synchronous callback executed in
        that transaction before any write; the product wiring uses it to
        require the authoritative ``durable`` deployment marker.  It must not
        await or open a transaction.  Any failure leaves no admission row.
        """
        if not self.enabled:
            raise StartAdmissionDisabled(
                "native Jobs start admission is disabled",
                reason="disabled",
            )
        if authorize is not None and not callable(authorize):
            raise TypeError("authorize must be callable")
        conversation_id = _identifier(conversation_id, "conversation id")
        client_request_id = _identifier(client_request_id, "client request id")
        approval_id = _identifier(approval_id, "approval id")
        run_id = _identifier(run_id, "run id")
        user_id = _identifier(user_id, "user id")
        expected_session_id = _identifier(expected_session_id, "expected session id")
        kind = _kind(kind)
        label = _label(label)
        document = {"kind": kind, "label": label}
        encoded = _canonical(document)
        if len(encoded.encode("utf-8")) > MAX_REQUEST_BYTES:
            raise StartAdmissionConflict(
                "native Jobs start intent exceeds the supported size",
                reason="request_too_large",
            )
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        try:
            with self.db.transaction():
                _require_schema(self.db)
                if authorize is not None:
                    # Same BEGIN IMMEDIATE transaction as the admission write:
                    # a concurrent mode transition is serialized with it.
                    authorize()
                conversation = self.db.one(
                    "SELECT * FROM conversations WHERE id=?", (conversation_id,))
                user = self.db.one(
                    "SELECT * FROM users WHERE id=?", (user_id,))
                run = self.db.one(
                    "SELECT * FROM runs WHERE id=?", (run_id,))
                approval = self.db.one(
                    "SELECT * FROM approvals WHERE id=?", (approval_id,))
                session_id = self._require_identity(
                    conversation, user, run, approval,
                    conversation_id=conversation_id, run_id=run_id,
                    user_id=user_id, approval_id=approval_id)
                if session_id != expected_session_id:
                    raise StartAdmissionConflict(
                        "the requested Harness session changed before admission",
                        reason="session_changed")
                existing = self.db.one(
                    f"SELECT {_SELECT_COLUMNS} FROM {TABLE} "
                    "WHERE conversation_id=? AND client_request_id=?",
                    (conversation_id, client_request_id),
                )
                if existing is not None:
                    # Canonical replay: the same request/owner/session/digest/
                    # approval binding returns the recorded non-executing
                    # admission without re-reading mutable run/approval state.
                    self._require_same_intent(
                        existing, digest=digest, approval_id=approval_id,
                        run_id=run_id, user_id=user_id,
                        session_id=session_id)
                    return _record(existing, replayed=True)
                # Sample time after acquiring the write lock and checking identity.
                stamp = self._clock()
                self._require_valid_start(run, approval, digest=digest, now=stamp)
                used = self.db.one(
                    f"SELECT conversation_id,client_request_id FROM {TABLE} "
                    "WHERE approval_id=?", (approval_id,))
                if used is not None:
                    raise StartAdmissionConflict(
                        "this approval has already authorized a different start intent",
                        reason="approval_reused",
                    )
                cursor = self.db.execute(
                    f"INSERT INTO {TABLE}("
                    "conversation_id,client_request_id,request_digest,"
                    "approval_id,run_id,user_id,harness_session_id,state,"
                    "execution_enabled,dispatch,producer,containment,"
                    "completion_evidence,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (conversation_id, client_request_id, digest, approval_id,
                     run_id, user_id, session_id, STATE_ADMITTED, 0,
                     DISPATCH_NOT_PERFORMED, PRODUCER_UNAVAILABLE,
                     CONTAINMENT_UNPROVEN, COMPLETION_EVIDENCE_NONE,
                     stamp, stamp),
                )
                if cursor.rowcount != 1:
                    raise StartAdmissionUnavailable(
                        "native Jobs start admission insert was not atomic",
                        reason="insert_not_atomic",
                    )
                written = self.db.one(
                    f"SELECT {_SELECT_COLUMNS} FROM {TABLE} "
                    "WHERE conversation_id=? AND client_request_id=?",
                    (conversation_id, client_request_id),
                )
                if not self._is_exact_write(
                        written, digest=digest, approval_id=approval_id,
                        run_id=run_id, user_id=user_id,
                        session_id=session_id):
                    raise StartAdmissionUnavailable(
                        "native Jobs start admission was not durable",
                        reason="not_durable",
                    )
                return _record(written, replayed=False)
        except StartAdmissionError:
            raise
        except Exception as exc:
            raise StartAdmissionUnavailable(
                "native Jobs start admission persistence failed",
                reason="persistence_failed",
            ) from exc

    # -- helpers ----------------------------------------------------------
    @staticmethod
    def _require_identity(conversation, user, run, approval, *, conversation_id,
                          run_id, user_id, approval_id) -> str:
        """Re-verify exact owner, conversation and run/approval binding."""
        if (conversation is None
                or conversation.get("user_id") != user_id
                or conversation.get("deleted")):
            raise StartAdmissionForeign(
                "conversation does not belong to this owner",
                reason="conversation_foreign",
            )
        if user is None or not user.get("enabled"):
            raise StartAdmissionForeign(
                "user is disabled or absent",
                reason="user_foreign",
            )
        session_id = conversation.get("harness_session_id")
        if (conversation.get("runtime_type") != "harness"
                or type(session_id) is not str or not session_id):
            raise StartAdmissionConflict(
                "conversation has no exact bound Harness session",
                reason="session_not_ready",
            )
        if conversation.get("archived"):
            raise StartAdmissionConflict(
                "conversation is archived",
                reason="archived",
            )
        if (run is None
                or run.get("conversation_id") != conversation_id
                or run.get("user_id") != user_id):
            raise StartAdmissionForeign(
                "run does not belong to this conversation and owner",
                reason="run_foreign",
            )
        if (approval is None
                or approval.get("run_id") != run_id
                or approval.get("user_id") != user_id):
            raise StartAdmissionForeign(
                "approval does not belong to this run and owner",
                reason="approval_foreign",
            )
        if approval.get("tool_name") != TOOL:
            raise StartAdmissionConflict(
                "approval is not for native Jobs start",
                reason="approval_tool",
            )
        return session_id

    def _require_valid_start(self, run, approval, *, digest: str,
                             now: str) -> None:
        """Require a live, unexpired approval bound to this exact intent."""
        if run.get("status") in {"cancelled", "interrupted"}:
            raise StartAdmissionRevoked(
                "run was cancelled or interrupted before the start admission",
                reason="run_cancelled",
            )
        status = approval.get("status")
        if status == APPROVAL_PENDING:
            raise StartAdmissionConflict(
                "native Jobs start approval is still pending",
                reason="approval_pending",
            )
        if status in APPROVAL_REVOKED:
            raise StartAdmissionRevoked(
                "native Jobs start approval was revoked or expired",
                reason="approval_revoked",
            )
        if status != APPROVAL_ALLOWED:
            raise StartAdmissionUnavailable(
                "native Jobs start approval has an unknown status",
                reason="approval_status_invalid",
            )
        if _parse_time(approval.get("expires_at")) <= _parse_time(now):
            raise StartAdmissionExpired(
                "native Jobs start approval has expired",
                reason="approval_expired",
            )
        try:
            arguments = json.loads(approval.get("arguments"))
        except (TypeError, ValueError) as exc:
            raise StartAdmissionConflict(
                "native Jobs start approval arguments are not canonical JSON",
                reason="approval_arguments_invalid",
            ) from exc
        if type(arguments) is not dict or _digest(arguments) != digest:
            raise StartAdmissionConflict(
                "native Jobs start approval does not authorize this exact intent",
                reason="approval_mismatch",
            )
        if approval.get("approval_mode") == "dual":
            if self._approval_current is None:
                raise StartAdmissionRevoked(
                    "dual approval policy binding cannot be verified",
                    reason="policy_unverifiable",
                )
            try:
                current = self._approval_current(approval)
            except Exception as exc:
                raise StartAdmissionRevoked(
                    "dual approval policy binding failed verification",
                    reason="policy_unverifiable",
                ) from exc
            if current is not True:
                raise StartAdmissionRevoked(
                    "dual approval policy was revoked after the vote",
                    reason="policy_changed",
                )

    @staticmethod
    def _require_same_intent(existing, *, digest: str, approval_id: str,
                             run_id: str, user_id: str,
                             session_id: str) -> None:
        if (existing.get("request_digest") != digest
                or existing.get("approval_id") != approval_id
                or existing.get("run_id") != run_id
                or existing.get("user_id") != user_id
                or existing.get("harness_session_id") != session_id):
            raise StartAdmissionConflict(
                "this request id was already used for a different start intent",
                reason="request_changed",
            )

    @staticmethod
    def _is_exact_write(written, *, digest: str, approval_id: str, run_id: str,
                        user_id: str, session_id: str) -> bool:
        return bool(
            written is not None
            and written.get("request_digest") == digest
            and written.get("approval_id") == approval_id
            and written.get("run_id") == run_id
            and written.get("user_id") == user_id
            and written.get("harness_session_id") == session_id
            and written.get("state") == STATE_ADMITTED
            and written.get("execution_enabled") == 0
            and written.get("dispatch") == DISPATCH_NOT_PERFORMED
            and written.get("producer") == PRODUCER_UNAVAILABLE
            and written.get("containment") == CONTAINMENT_UNPROVEN
            and written.get("completion_evidence") == COMPLETION_EVIDENCE_NONE
        )
