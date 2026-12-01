"""Durable per-conversation admission for a future native Jobs writer.

This is an isolated storage contract, not a product integration.  It owns
exactly one row per conversation: the current generation plus one opaque owner
token and the host instance that wrote it.  A second writer for the same
conversation is refused for as long as that row is active, even after a process
restart, because nothing in this module clears a row by elapsed time, PID,
heartbeat, an empty registry, a parent reap, or an observed host restart.

Two independent SQLite connections race through the host's existing
``Database.transaction()`` (``BEGIN IMMEDIATE``); the conversation primary key
and the single-row read/write in that transaction make exactly one admission
winner.  The module never opens its own connection, starts a thread, schedules
work, launches a process, reads a PID, or calls the network.

A released row is retained with its terminal state and timestamp.  Re-admission
uses compare-and-swap on the observed generation, so a caller that read
generation N but lost to another writer cannot overwrite generation N+1.  Only
the exact ``WriterClaim`` created by a successful admission can release that
generation; snapshots never expose the owner token.

The table is deliberately *not* added to ``app.db.SCHEMA``.  Creating it is an
explicit, additive migration step (``initialize_schema``) so a default-OFF host
does not change product schema merely by importing this module.  If the table
is missing or only partially present, every operation fails closed; the module
does not repair an incomplete schema in place.

This is not a process supervisor and is not proof that an earlier process or
any of its descendants exited.  An active row is unresolved until an exact
owner releases it or an out-of-scope operator supplies evidence.  No
``recover``, ``expire``, ``reset``, ``takeover`` or ``force_release`` API is
provided.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal

# No foreign key to ``conversations`` on purpose: this row is a safety fence,
# not conversation data.  Deleting or archiving a conversation must not erase
# the evidence that a writer may still be unresolved.
TABLE = "native_jobs_writer_admission"

STATE_ACTIVE = "active"
STATE_RELEASED = "released"
STATES = (STATE_ACTIVE, STATE_RELEASED)

MAX_IDENTIFIER = 128
MAX_GENERATION = 2**63 - 1

DEFAULT_ENABLED = False

_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS native_jobs_writer_admission(
        conversation_id TEXT PRIMARY KEY NOT NULL,
        generation INTEGER NOT NULL CHECK(generation >= 1),
        owner_token TEXT NOT NULL UNIQUE,
        host_instance TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('active','released')),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        released_at TEXT,
        CHECK(
            (state = 'active' AND released_at IS NULL)
            OR (state = 'released' AND released_at IS NOT NULL)
        )
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS native_jobs_writer_admission_host
    ON native_jobs_writer_admission(host_instance, state, updated_at)
    """,
)

_REQUIRED_COLUMNS = frozenset(
    {
        "conversation_id",
        "generation",
        "owner_token",
        "host_instance",
        "state",
        "created_at",
        "updated_at",
        "released_at",
    }
)

_SELECT_COLUMNS = (
    "conversation_id,generation,owner_token,host_instance,state,"
    "created_at,updated_at,released_at"
)


class AdmissionError(RuntimeError):
    """Base class for durable writer-admission failures."""

    code = "NATIVE_WRITER_ADMISSION_ERROR"


class AdmissionDisabled(AdmissionError):
    """The feature is off; no database access was performed."""

    code = "NATIVE_WRITER_ADMISSION_DISABLED"


class AdmissionConflict(AdmissionError):
    """The conversation already has an active writer or an unexpected row."""

    code = "NATIVE_WRITER_ADMISSION_CONFLICT"

    def __init__(self, message: str, *, conversation_id: str,
                 generation: int = 0, state: str = "absent"):
        super().__init__(message)
        self.conversation_id = conversation_id
        self.generation = generation
        self.state = state


class AdmissionStale(AdmissionError):
    """A claim names an older generation than the durable record."""

    code = "NATIVE_WRITER_ADMISSION_STALE"

    def __init__(self, message: str, *, conversation_id: str,
                 generation: int, state: str):
        super().__init__(message)
        self.conversation_id = conversation_id
        self.generation = generation
        self.state = state


class AdmissionForeign(AdmissionError):
    """A claim's token does not own the durable record."""

    code = "NATIVE_WRITER_ADMISSION_FOREIGN"

    def __init__(self, message: str, *, conversation_id: str,
                 generation: int, state: str):
        super().__init__(message)
        self.conversation_id = conversation_id
        self.generation = generation
        self.state = state


class AdmissionSchemaError(AdmissionError):
    """The admission table is absent, partial or internally inconsistent."""

    code = "NATIVE_WRITER_ADMISSION_SCHEMA"


class AdmissionUnavailable(AdmissionError):
    """Persistence failed or a readback did not confirm the exact write."""

    code = "NATIVE_WRITER_ADMISSION_UNAVAILABLE"


class AdmissionModeRefused(AdmissionError):
    """An ``authorize`` callback refused this claim inside its transaction.

    The product deployment-mode wiring raises this from the callback passed to
    :meth:`NativeJobsWriterAdmission.admit`, so the authoritative mode/fence
    check shares the claim's ``BEGIN IMMEDIATE`` transaction.  Keeping the
    exception in this module avoids making the isolated admission contract
    depend on the deployment-mode module; ``reason`` is an opaque short tag.
    """

    code = "NATIVE_WRITER_ADMISSION_MODE_REFUSED"

    def __init__(self, message: str, *, reason: str):
        super().__init__(message)
        self.reason = reason


def _identifier(value, label: str) -> str:
    if type(value) is not str or not 1 <= len(value) <= MAX_IDENTIFIER:
        raise ValueError(f"{label} must be a non-empty string of at most {MAX_IDENTIFIER} characters")
    if any(ord(character) < 32 for character in value):
        raise ValueError(f"{label} must not contain control characters")
    return value


def _expected_generation(value) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 0 or value > MAX_GENERATION:
        raise ValueError("expected generation must be zero or a positive integer")
    return value


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class WriterClaim:
    """The exact in-process identity created by one successful admission.

    ``owner_token`` is excluded from ``repr`` so routine logging does not leak
    the capability.  Possession of this object is not proof that a process
    exited; the product integration must obtain its own exact exit proof before
    calling :meth:`NativeJobsWriterAdmission.release`.
    """

    conversation_id: str
    generation: int
    owner_token: str = field(repr=False)
    host_instance: str

    def __post_init__(self):
        _identifier(self.conversation_id, "conversation id")
        if type(self.generation) is not int or not 1 <= self.generation <= MAX_GENERATION:
            raise ValueError("claim generation must be a positive integer")
        if type(self.owner_token) is not str or not 1 <= len(self.owner_token) <= MAX_IDENTIFIER:
            raise ValueError("claim owner token is invalid")
        _identifier(self.host_instance, "host instance")


@dataclass(frozen=True)
class WriterRecord:
    """Read-only projection of a row, without the owner token."""

    conversation_id: str
    generation: int
    host_instance: str
    state: str
    created_at: str
    updated_at: str
    released_at: str | None


@dataclass(frozen=True)
class ReleaseResult:
    """Outcome of an exact-owner release attempt.

    ``released`` is true only when this call, or an earlier exact-owner call,
    observed the row already released.  ``absent`` is not exit evidence and is
    deliberately reported as not released; callers must keep recovery blocked.
    """

    conversation_id: str
    outcome: Literal["released", "absent", "stale", "foreign"]
    generation: int

    @property
    def released(self) -> bool:
        return self.outcome == "released"


def _tables(db) -> set[str]:
    return {row["name"] for row in db.all("SELECT name FROM sqlite_master WHERE type='table'")}


def _require_schema(db) -> None:
    """Fail closed unless the exact table and all required columns exist."""
    if TABLE not in _tables(db):
        raise AdmissionSchemaError(
            "native Jobs writer admission table is not initialized")
    info = {row["name"]: row for row in db.all(f"PRAGMA table_info({TABLE})")}
    missing = _REQUIRED_COLUMNS - set(info)
    if missing:
        raise AdmissionSchemaError(
            "native Jobs writer admission table is partial; missing columns: "
            + ", ".join(sorted(missing)))
    primary_key = sorted(
        (row["pk"], name) for name, row in info.items() if row["pk"])
    if primary_key != [(1, "conversation_id")]:
        raise AdmissionSchemaError(
            "native Jobs writer admission table must use conversation_id "
            "as its only primary key")


# Public aliases reused by the deployment-mode migration contract.  The
# admission schema remains defined only here; the deployment-mode slice reads
# the same table and validates it with the same fail-closed checks instead of
# copying the DDL or the column rules.
SCHEMA_STATEMENTS = _SCHEMA_STATEMENTS
require_schema = _require_schema


def initialize_schema(db) -> None:
    """Explicitly create the isolated admission table.

    This is the migration hook a future product integration must run under its
    own release process before enabling admission.  It only creates the table
    and its index; it never bulk-inserts, repairs a partial table, deletes a
    row, or touches any existing product table.  Running it again is harmless
    and does not change an existing record.
    """
    if db is None:
        raise TypeError("a host database is required")
    try:
        with db.transaction():
            if TABLE not in _tables(db):
                for statement in _SCHEMA_STATEMENTS:
                    db.execute(statement)
            _require_schema(db)
    except AdmissionError:
        raise
    except Exception as exc:
        raise AdmissionUnavailable(
            "native Jobs writer admission schema initialization failed") from exc


def _record(row: dict) -> WriterRecord:
    try:
        state = row["state"]
        released_at = row["released_at"]
        if state not in STATES:
            raise AdmissionUnavailable(
                "native Jobs writer admission row has an unknown state")
        if state == STATE_ACTIVE and released_at is not None:
            raise AdmissionUnavailable(
                "native Jobs writer admission active row has a release timestamp")
        if state == STATE_RELEASED and released_at is None:
            raise AdmissionUnavailable(
                "native Jobs writer admission released row has no release timestamp")
        return WriterRecord(
            conversation_id=row["conversation_id"],
            generation=int(row["generation"]),
            host_instance=row["host_instance"],
            state=state,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            released_at=released_at,
        )
    except AdmissionUnavailable:
        raise
    except Exception as exc:
        raise AdmissionUnavailable(
            "native Jobs writer admission row is invalid") from exc


class NativeJobsWriterAdmission:
    """One durable owner/generation record per conversation.

    ``db`` is the host ``Database`` (or a duck type exposing ``transaction``,
    ``one``, ``all`` and ``execute``).  All writes use the host's existing
    ``BEGIN IMMEDIATE`` transaction; this class never opens a second host
    connection and never awaits while a transaction is open.

    ``enabled`` defaults to false.  A disabled instance performs neither write
    (admission or release) and does not touch the database in either method;
    read-only diagnostics remain available so an unresolved row is visible
    even on a host whose feature flag is off.  Disabling the flag while a claim
    is outstanding therefore leaves the row active rather than clearing it.
    """

    def __init__(self, db, *, enabled: bool = DEFAULT_ENABLED,
                 host_instance: str | None = None, token_factory=None,
                 clock=None):
        if db is None:
            raise TypeError("a host database is required")
        if type(enabled) is not bool:
            raise ValueError("enabled must be a bool")
        self.db = db
        self.enabled = enabled
        self.host_instance = (
            _identifier(host_instance, "host instance")
            if host_instance is not None
            else uuid.uuid4().hex
        )
        self._token_factory = token_factory or (lambda: uuid.uuid4().hex)
        self._clock = clock or _timestamp

    # -- write ------------------------------------------------------------
    def admit(self, conversation_id: str, *,
              expected_generation: int | None = None,
              holder: dict | None = None,
              authorize=None) -> WriterClaim:
        """Atomically claim the next generation for one conversation.

        A fresh conversation starts at generation 1.  A released row may be
        re-admitted only when ``expected_generation`` equals the observed
        generation; the update is a compare-and-swap and the committed row is
        read back before a claim is returned.  An active row always raises
        :class:`AdmissionConflict`, regardless of age, host, or process state.

        ``holder`` is an optional sink for the committed claim so a caller
        cancelled after the commit can still release the exact token.  It is
        populated only after the transaction has committed and verified.

        ``authorize`` is an optional synchronous callback executed inside the
        same ``BEGIN IMMEDIATE`` transaction, after the schema check and before
        the row is read or written.  A product caller uses it to require the
        authoritative deployment mode/fence in the same transaction as the
        claim instead of trusting an earlier, separate read.  The callback must
        not await and must not open, commit or roll back a transaction; raising
        aborts the claim and leaves no row behind.
        """
        if not self.enabled:
            raise AdmissionDisabled(
                "native Jobs writer admission is disabled")
        if holder is not None and type(holder) is not dict:
            raise TypeError("holder must be a dict")
        if authorize is not None and not callable(authorize):
            raise TypeError("authorize must be callable")
        conversation_id = _identifier(conversation_id, "conversation id")
        expected = _expected_generation(expected_generation)
        token = self._token_factory()
        if type(token) is not str or not 1 <= len(token) <= MAX_IDENTIFIER:
            raise ValueError("owner token factory returned an invalid token")
        stamp = self._clock()
        try:
            with self.db.transaction():
                _require_schema(self.db)
                if authorize is not None:
                    # Same BEGIN IMMEDIATE transaction as the insert/CAS below:
                    # a concurrent migration is serialized with this decision.
                    authorize()
                row = self.db.one(
                    f"SELECT {_SELECT_COLUMNS} FROM {TABLE} WHERE conversation_id=?",
                    (conversation_id,),
                )
                if row is None:
                    if expected is not None and expected not in (0,):
                        raise AdmissionConflict(
                            "conversation has no record to compare against",
                            conversation_id=conversation_id,
                        )
                    generation = 1
                    cursor = self.db.execute(
                        f"INSERT INTO {TABLE}"
                        "(conversation_id,generation,owner_token,host_instance,"
                        "state,created_at,updated_at,released_at) "
                        "VALUES(?,?,?,?,?,?,?,NULL)",
                        (conversation_id, generation, token, self.host_instance,
                         STATE_ACTIVE, stamp, stamp),
                    )
                    if cursor.rowcount != 1:
                        raise AdmissionUnavailable(
                            "native Jobs writer admission insert was not atomic")
                else:
                    state = row["state"]
                    generation = int(row["generation"])
                    if state not in STATES:
                        raise AdmissionUnavailable(
                            "native Jobs writer admission row has an unknown state")
                    if state == STATE_ACTIVE and row["released_at"] is not None:
                        raise AdmissionUnavailable(
                            "native Jobs writer active row has a release timestamp")
                    if state == STATE_RELEASED and row["released_at"] is None:
                        raise AdmissionUnavailable(
                            "native Jobs writer released row has no release timestamp")
                    if state == STATE_ACTIVE:
                        raise AdmissionConflict(
                            "conversation already has an active native Jobs writer",
                            conversation_id=conversation_id,
                            generation=generation,
                            state=state,
                        )
                    if expected != generation:
                        raise AdmissionConflict(
                            "released native Jobs writer record does not match "
                            "the expected generation",
                            conversation_id=conversation_id,
                            generation=generation,
                            state=state,
                        )
                    if token == row["owner_token"]:
                        raise AdmissionUnavailable(
                            "owner token factory reused the released generation's token")
                    next_generation = generation + 1
                    if next_generation > MAX_GENERATION:
                        raise AdmissionUnavailable(
                            "native Jobs writer generation exhausted")
                    cursor = self.db.execute(
                        f"UPDATE {TABLE} SET generation=?,owner_token=?,"
                        "host_instance=?,state=?,updated_at=?,released_at=NULL "
                        "WHERE conversation_id=? AND generation=? AND state=?",
                        (next_generation, token, self.host_instance, STATE_ACTIVE,
                         stamp, conversation_id, generation, STATE_RELEASED),
                    )
                    if cursor.rowcount != 1:
                        raise AdmissionUnavailable(
                            "native Jobs writer admission compare-and-swap lost")
                    generation = next_generation
                written = self.db.one(
                    f"SELECT {_SELECT_COLUMNS} FROM {TABLE} WHERE conversation_id=?",
                    (conversation_id,),
                )
                if (written is None
                        or written["conversation_id"] != conversation_id
                        or written["generation"] != generation
                        or written["owner_token"] != token
                        or written["host_instance"] != self.host_instance
                        or written["state"] != STATE_ACTIVE
                        or written["released_at"] is not None):
                    raise AdmissionUnavailable(
                        "native Jobs writer admission was not durable")
                claim = WriterClaim(
                    conversation_id=conversation_id,
                    generation=generation,
                    owner_token=token,
                    host_instance=self.host_instance,
                )
        except AdmissionError:
            raise
        except Exception as exc:
            raise AdmissionUnavailable(
                "native Jobs writer admission persistence failed") from exc
        if holder is not None:
            holder["claim"] = claim
        return claim

    def release(self, claim: WriterClaim) -> ReleaseResult:
        """Mark this exact claim's generation released; never delete the row.

        The token and generation are compared under the same write
        transaction.  A stale, foreign or absent record is never changed.  This
        method has no clock comparison, PID check or recovery branch; it must
        be called only after the caller has obtained exact process-exit proof.
        Releasing an already released exact claim is idempotent.  A disabled
        store refuses before it touches the database.
        """
        if not self.enabled:
            raise AdmissionDisabled(
                "native Jobs writer admission is disabled")
        if type(claim) is not WriterClaim:
            raise TypeError("an exact native Jobs writer claim is required")
        conversation_id = _identifier(claim.conversation_id, "conversation id")
        try:
            with self.db.transaction():
                _require_schema(self.db)
                row = self.db.one(
                    f"SELECT {_SELECT_COLUMNS} FROM {TABLE} WHERE conversation_id=?",
                    (conversation_id,),
                )
                if row is None:
                    return ReleaseResult(conversation_id, "absent", 0)
                generation = int(row["generation"])
                if claim.generation != generation:
                    return ReleaseResult(conversation_id, "stale", generation)
                if (claim.owner_token != row["owner_token"]
                        or claim.host_instance != row["host_instance"]):
                    return ReleaseResult(conversation_id, "foreign", generation)
                if row["state"] == STATE_RELEASED:
                    if row["released_at"] is None:
                        raise AdmissionUnavailable(
                            "native Jobs writer released row has no release timestamp")
                    return ReleaseResult(conversation_id, "released", generation)
                if row["state"] != STATE_ACTIVE:
                    raise AdmissionUnavailable(
                        "native Jobs writer admission row has an unknown state")
                if row["released_at"] is not None:
                    raise AdmissionUnavailable(
                        "native Jobs writer active row has a release timestamp")
                stamp = self._clock()
                cursor = self.db.execute(
                    f"UPDATE {TABLE} SET state=?,updated_at=?,released_at=? "
                    "WHERE conversation_id=? AND generation=? AND owner_token=? "
                    "AND host_instance=? AND state=?",
                    (STATE_RELEASED, stamp, stamp, conversation_id, generation,
                     claim.owner_token, claim.host_instance, STATE_ACTIVE),
                )
                if cursor.rowcount != 1:
                    raise AdmissionUnavailable(
                        "native Jobs writer release was not atomic")
                written = self.db.one(
                    f"SELECT {_SELECT_COLUMNS} FROM {TABLE} WHERE conversation_id=?",
                    (conversation_id,),
                )
                if (written is None
                        or written["state"] != STATE_RELEASED
                        or written["released_at"] is None
                        or written["generation"] != generation
                        or written["owner_token"] != claim.owner_token
                        or written["host_instance"] != claim.host_instance):
                    raise AdmissionUnavailable(
                        "native Jobs writer release was not durable")
                return ReleaseResult(conversation_id, "released", generation)
        except AdmissionError:
            raise
        except Exception as exc:
            raise AdmissionUnavailable(
                "native Jobs writer release persistence failed") from exc

    # -- read-only --------------------------------------------------------
    def require_current(self, claim: WriterClaim) -> WriterRecord:
        """Return the record only if this exact claim is still current."""
        if type(claim) is not WriterClaim:
            raise TypeError("an exact native Jobs writer claim is required")
        conversation_id = _identifier(claim.conversation_id, "conversation id")
        try:
            _require_schema(self.db)
            row = self.db.one(
                f"SELECT {_SELECT_COLUMNS} FROM {TABLE} WHERE conversation_id=?",
                (conversation_id,),
            )
        except AdmissionError:
            raise
        except Exception as exc:
            raise AdmissionUnavailable(
                "native Jobs writer admission read failed") from exc
        if row is None:
            raise AdmissionConflict(
                "native Jobs writer record is absent",
                conversation_id=conversation_id,
            )
        generation = int(row["generation"])
        if claim.generation != generation:
            raise AdmissionStale(
                "native Jobs writer claim is for an older generation",
                conversation_id=conversation_id,
                generation=generation,
                state=row["state"],
            )
        if (claim.owner_token != row["owner_token"]
                or claim.host_instance != row["host_instance"]):
            raise AdmissionForeign(
                "native Jobs writer claim token does not own this record",
                conversation_id=conversation_id,
                generation=generation,
                state=row["state"],
            )
        if row["state"] != STATE_ACTIVE:
            raise AdmissionConflict(
                "native Jobs writer claim is already released",
                conversation_id=conversation_id,
                generation=generation,
                state=row["state"],
            )
        return _record(row)

    def snapshot(self, conversation_id: str) -> WriterRecord | None:
        """Read the current record without exposing its owner token."""
        conversation_id = _identifier(conversation_id, "conversation id")
        try:
            _require_schema(self.db)
            row = self.db.one(
                f"SELECT {_SELECT_COLUMNS} FROM {TABLE} WHERE conversation_id=?",
                (conversation_id,),
            )
        except AdmissionError:
            raise
        except Exception as exc:
            raise AdmissionUnavailable(
                "native Jobs writer admission read failed") from exc
        return _record(row) if row is not None else None

    def count(self) -> int:
        """Count all rows, including released rows retained as evidence."""
        try:
            _require_schema(self.db)
            row = self.db.one(f"SELECT COUNT(*) AS total FROM {TABLE}")
        except AdmissionError:
            raise
        except Exception as exc:
            raise AdmissionUnavailable(
                "native Jobs writer admission count failed") from exc
        return int(row["total"])
