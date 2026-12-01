"""Durable legacy/durable deployment-mode marker for the native Jobs migration.

This is an isolated migration contract, not a product integration.  It owns one
single-row table holding the authoritative deployment mode for the native Jobs
writer path:

* ``legacy``  -- only legacy runtime creation may run; durable writer admission
  must not be constructed.
* ``durable`` -- only durable writer admission may run; legacy runtime creation
  must be fenced.

The marker is deliberately *not* added to ``app.db.SCHEMA``.  Creating it is an
explicit, additive migration step (``initialize_schema``) that also creates the
admission table from :mod:`app.native_jobs_admission`.  A default-OFF host does
not change product schema merely by importing this module, and a missing marker
is never silently interpreted as ``legacy``: read guards fail closed with
``ModeMissing``.

Every write is one host ``Database.transaction()`` (``BEGIN IMMEDIATE``).  The
single row is updated with compare-and-swap on the observed ``revision`` and is
read back before the transition returns; two independent connections therefore
produce exactly one side of a migration.  Every transition also increments a
monotonic ``fence``.  A host that cached ``(mode, fence)`` can re-check it with
:meth:`NativeJobsDeploymentMode.require_mode` and refuse a stale view; the fence
is not proof that a legacy process already spawned, and it cannot fence a binary
that never reads this table.

Migration is refused while any admission row is ``active``.  This module only
reads the admission table; it never updates, releases, resets, deletes, expires
or reaps an admission row, and it exposes no ``recover``/``expire``/``reset``/
``takeover``/``force_release`` API.  An operator approval records an operator id
and an evidence reference, but that evidence is an attestation, not proof that
an earlier process or any of its descendants exited.  Only an exact same-process
exit proof (P2-003y/z) covers the exact child process, and only that process.

No second scheduler is introduced: there is no queue, background worker,
heartbeat, lease renewal, PID watcher, timer or network call.  The contract is a
synchronous SQLite value plus explicit operator transitions.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from . import native_jobs_admission as admission

#: Single authoritative marker table.
TABLE = "native_jobs_deployment_mode"

MODE_LEGACY = "legacy"
MODE_DURABLE = "durable"
MODES = (MODE_LEGACY, MODE_DURABLE)

TRANSITION_BOOTSTRAP = "bootstrap"
TRANSITION_ACTIVATE = "legacy_to_durable"
TRANSITION_ROLLBACK = "durable_to_legacy"
TRANSITIONS = (
    TRANSITION_BOOTSTRAP,
    TRANSITION_ACTIVATE,
    TRANSITION_ROLLBACK,
)

#: A transition may legitimately end in either mode; only a valid pairing of
#: ``transition`` and ``mode`` is accepted.
_TRANSITION_MODE = {
    TRANSITION_BOOTSTRAP: MODE_LEGACY,
    TRANSITION_ACTIVATE: MODE_DURABLE,
    TRANSITION_ROLLBACK: MODE_LEGACY,
}

DEFAULT_ENABLED = False
MAX_IDENTIFIER = admission.MAX_IDENTIFIER
MAX_EVIDENCE = 4096
MAX_COUNTER = 2**63 - 1

_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS native_jobs_deployment_mode(
        id INTEGER PRIMARY KEY CHECK(id = 1),
        mode TEXT NOT NULL CHECK(mode IN ('legacy','durable')),
        revision INTEGER NOT NULL CHECK(revision >= 1),
        fence INTEGER NOT NULL CHECK(fence >= 1),
        transition TEXT NOT NULL
            CHECK(transition IN ('bootstrap','legacy_to_durable','durable_to_legacy')),
        updated_at TEXT NOT NULL,
        updated_by TEXT NOT NULL,
        evidence TEXT NOT NULL,
        CHECK(
            (transition = 'bootstrap' AND mode = 'legacy')
            OR (transition = 'legacy_to_durable' AND mode = 'durable')
            OR (transition = 'durable_to_legacy' AND mode = 'legacy')
        )
    )
    """,
)

_REQUIRED_COLUMNS = frozenset(
    {
        "id",
        "mode",
        "revision",
        "fence",
        "transition",
        "updated_at",
        "updated_by",
        "evidence",
    }
)

_SELECT_COLUMNS = (
    "id,mode,revision,fence,transition,updated_at,updated_by,evidence"
)


class ModeError(RuntimeError):
    """Base class for deployment-mode failures."""

    code = "NATIVE_JOBS_DEPLOYMENT_MODE_ERROR"


class ModeDisabled(ModeError):
    """The feature is off; no database access was performed."""

    code = "NATIVE_JOBS_DEPLOYMENT_MODE_DISABLED"


class ModeSchemaError(ModeError):
    """The marker or admission table is absent, partial or unusable."""

    code = "NATIVE_JOBS_DEPLOYMENT_MODE_SCHEMA"


class ModeMissing(ModeError):
    """The marker table exists but has no authoritative record."""

    code = "NATIVE_JOBS_DEPLOYMENT_MODE_MISSING"


class ModeInvalid(ModeError):
    """The marker record is malformed or internally inconsistent."""

    code = "NATIVE_JOBS_DEPLOYMENT_MODE_INVALID"


class ModeMismatch(ModeError):
    """The local expectation does not match the authoritative marker."""

    code = "NATIVE_JOBS_DEPLOYMENT_MODE_MISMATCH"

    def __init__(self, message: str, *, expected_mode: str, actual_mode: str,
                 expected_fence: int | None = None,
                 actual_fence: int | None = None):
        super().__init__(message)
        self.expected_mode = expected_mode
        self.actual_mode = actual_mode
        self.expected_fence = expected_fence
        self.actual_fence = actual_fence


class MigrationStale(ModeError):
    """A transition names a revision that is no longer current."""

    code = "NATIVE_JOBS_DEPLOYMENT_MODE_STALE"

    def __init__(self, message: str, *, expected_revision: int | None,
                 actual_revision: int):
        super().__init__(message)
        self.expected_revision = expected_revision
        self.actual_revision = actual_revision


class MigrationBlocked(ModeError):
    """An operator-approved transition failed a safety precondition."""

    code = "NATIVE_JOBS_DEPLOYMENT_MODE_BLOCKED"

    def __init__(self, message: str, *, reason: str,
                 active_admissions: int = 0):
        super().__init__(message)
        self.reason = reason
        self.active_admissions = active_admissions


class MigrationConflict(ModeError):
    """The marker is in an unexpected mode for the requested transition."""

    code = "NATIVE_JOBS_DEPLOYMENT_MODE_CONFLICT"

    def __init__(self, message: str, *, mode: str, reason: str):
        super().__init__(message)
        self.mode = mode
        self.reason = reason


class ModeUnavailable(ModeError):
    """Persistence failed or a readback did not confirm the exact write."""

    code = "NATIVE_JOBS_DEPLOYMENT_MODE_UNAVAILABLE"


def _text(value, label: str, maximum: int) -> str:
    if type(value) is not str or not 1 <= len(value) <= maximum:
        raise ValueError(
            f"{label} must be a non-empty string of at most {maximum} characters")
    if any(ord(character) < 32 for character in value):
        raise ValueError(f"{label} must not contain control characters")
    return value


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class MigrationApproval:
    """Explicit operator approval for one marker transition.

    ``operator`` identifies the approving operator and ``evidence`` references
    the out-of-band record (change ticket, runbook entry, signed approval).  It
    is an attestation for the audit trail, not proof that a process exited.

    ``expected_revision`` is the compare-and-swap revision the operator observed.
    A bootstrap accepts ``None`` or ``0`` for an absent marker; every later
    transition requires the exact current revision.

    ``legacy_runtime_creation_fenced`` must be true to move to ``durable``:
    the operator asserts that every host able to create a legacy runtime has
    been stopped or its creation path disabled.  ``durable_writer_creation_
    fenced`` is the symmetric assertion required to roll back to ``legacy``.
    The code records these attestations; it does not verify them.
    """

    operator: str
    evidence: str
    expected_revision: int | None = None
    legacy_runtime_creation_fenced: bool = False
    durable_writer_creation_fenced: bool = False

    def __post_init__(self):
        _text(self.operator, "operator", MAX_IDENTIFIER)
        _text(self.evidence, "evidence", MAX_EVIDENCE)
        if self.expected_revision is not None:
            if (type(self.expected_revision) is not int
                    or not 0 <= self.expected_revision <= MAX_COUNTER):
                raise ValueError(
                    "expected_revision must be zero or a positive integer")
        for name in ("legacy_runtime_creation_fenced",
                     "durable_writer_creation_fenced"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")


@dataclass(frozen=True)
class ModeRecord:
    """Read-only projection of the single authoritative marker record."""

    mode: str
    revision: int
    fence: int
    transition: str
    updated_at: str
    updated_by: str
    evidence: str


@dataclass(frozen=True)
class MigrationResult:
    """Outcome of an explicit marker transition.

    ``outcome`` is ``bootstrapped`` or ``activated``/``rolled_back`` when the
    row changed, and ``unchanged`` when the marker was already in the requested
    mode at the expected revision.  An unchanged result does not advance the
    revision or fence.
    """

    mode: str
    previous_mode: str
    revision: int
    fence: int
    transition: str
    outcome: Literal["bootstrapped", "unchanged", "activated", "rolled_back"]


def _tables(db) -> set[str]:
    return {row["name"] for row in db.all(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def _require_marker_schema(db) -> None:
    """Fail closed unless the exact single-record table exists."""
    if TABLE not in _tables(db):
        raise ModeSchemaError(
            "native Jobs deployment-mode table is not initialized")
    info = {row["name"]: row for row in db.all(f"PRAGMA table_info({TABLE})")}
    missing = _REQUIRED_COLUMNS - set(info)
    if missing:
        raise ModeSchemaError(
            "native Jobs deployment-mode table is partial; missing columns: "
            + ", ".join(sorted(missing)))
    primary_key = sorted(
        (row["pk"], name) for name, row in info.items() if row["pk"])
    if primary_key != [(1, "id")]:
        raise ModeSchemaError(
            "native Jobs deployment-mode table must use id as its only "
            "primary key")


def _read_row(db) -> ModeRecord | None:
    """Read and strictly validate the single authoritative record."""
    rows = db.all(f"SELECT {_SELECT_COLUMNS} FROM {TABLE}")
    if not rows:
        return None
    if len(rows) != 1:
        raise ModeInvalid(
            "native Jobs deployment-mode table must contain exactly one record")
    row = rows[0]
    try:
        if row["id"] != 1:
            raise ModeInvalid(
                "native Jobs deployment-mode record must use id 1")
        mode = row["mode"]
        if mode not in MODES:
            raise ModeInvalid(
                "native Jobs deployment-mode record has an unknown mode")
        revision = row["revision"]
        if type(revision) is not int or not 1 <= revision <= MAX_COUNTER:
            raise ModeInvalid(
                "native Jobs deployment-mode record has an invalid revision")
        fence = row["fence"]
        if type(fence) is not int or not 1 <= fence <= MAX_COUNTER:
            raise ModeInvalid(
                "native Jobs deployment-mode record has an invalid fence")
        transition = row["transition"]
        if transition not in TRANSITIONS:
            raise ModeInvalid(
                "native Jobs deployment-mode record has an unknown transition")
        if _TRANSITION_MODE[transition] != mode:
            raise ModeInvalid(
                "native Jobs deployment-mode record pairs a transition with "
                "the wrong mode")
        # The only valid history starts at (1, 1, legacy) and alternates
        # activation and rollback, advancing both counters together.
        if revision != fence or (
            (transition == TRANSITION_BOOTSTRAP and revision != 1)
            or (transition == TRANSITION_ACTIVATE and revision % 2 != 0)
            or (transition == TRANSITION_ROLLBACK and (revision < 3 or revision % 2 != 1))
        ):
            raise ModeInvalid(
                "native Jobs deployment-mode counters do not match transition history")
        updated_at = row["updated_at"]
        if type(updated_at) is not str or not updated_at:
            raise ModeInvalid(
                "native Jobs deployment-mode record has no update timestamp")
        updated_by = _text(row["updated_by"], "updated_by", MAX_IDENTIFIER)
        evidence = _text(row["evidence"], "evidence", MAX_EVIDENCE)
        return ModeRecord(
            mode=mode,
            revision=revision,
            fence=fence,
            transition=transition,
            updated_at=updated_at,
            updated_by=updated_by,
            evidence=evidence,
        )
    except ModeInvalid:
        raise
    except Exception as exc:
        raise ModeInvalid(
            "native Jobs deployment-mode record is invalid") from exc


def _expect(result: ModeRecord | None, *, mode: str, revision: int,
            fence: int, transition: str) -> ModeRecord:
    if (result is None
            or result.mode != mode
            or result.revision != revision
            or result.fence != fence
            or result.transition != transition):
        raise ModeUnavailable(
            "native Jobs deployment-mode transition was not durable")
    return result


def require_current_mode(db, expected_mode: str, *,
                         fence: int | None = None) -> ModeRecord:
    """Validate the authoritative marker inside a caller's open transaction.

    This performs only reads (``sqlite_master``/``PRAGMA`` and one ``SELECT``):
    it never opens, commits or rolls back a transaction and never awaits.  A
    product caller that must make the mode decision atomically with a write --
    for example the durable writer claim in
    :mod:`app.native_jobs_writer_lifecycle` -- calls it from inside its own
    ``BEGIN IMMEDIATE`` transaction.  The mode/fence check and the write then
    form one serialized unit: a concurrent transition either commits before the
    transaction starts or waits until after it commits.

    ``fence`` refuses a stale cached view exactly like
    :meth:`NativeJobsDeploymentMode.require_mode`.  Passing ``None`` only
    checks the mode.  The function is read-only and never creates schema,
    bootstraps a marker or changes a mode; a missing marker is ``ModeMissing``,
    never an implicit ``legacy``.
    """
    if type(expected_mode) is not str or expected_mode not in MODES:
        raise ValueError("expected_mode must be legacy or durable")
    if fence is not None and (type(fence) is not int or fence < 1):
        raise ValueError("fence must be a positive integer")
    try:
        _require_marker_schema(db)
        record = _read_row(db)
    except ModeError:
        raise
    except Exception as exc:
        raise ModeUnavailable(
            "native Jobs deployment-mode read failed") from exc
    if record is None:
        raise ModeMissing(
            "native Jobs deployment mode has not been explicitly bootstrapped")
    if record.mode != expected_mode:
        raise ModeMismatch(
            "native Jobs deployment mode does not match this host",
            expected_mode=expected_mode,
            actual_mode=record.mode,
            expected_fence=fence,
            actual_fence=record.fence,
        )
    if fence is not None and record.fence != fence:
        raise ModeMismatch(
            "native Jobs deployment-mode fence changed since it was observed",
            expected_mode=expected_mode,
            actual_mode=record.mode,
            expected_fence=fence,
            actual_fence=record.fence,
        )
    return record


def initialize_schema(db) -> None:
    """Explicitly create the marker and admission tables in one transaction.

    This is the additive migration hook a release process must run before any
    mode operation.  It only creates the single-record marker table and reuses
    :data:`app.native_jobs_admission.SCHEMA_STATEMENTS` for the admission table.
    It never inserts a marker row, repairs a partial table, deletes a row, or
    touches an existing product table.  Missing marker means ``ModeMissing``,
    not ``legacy``.  Running it again is harmless and changes no existing row.
    """
    if db is None:
        raise TypeError("a host database is required")
    try:
        with db.transaction():
            for statement in _SCHEMA_STATEMENTS:
                db.execute(statement)
            for statement in admission.SCHEMA_STATEMENTS:
                db.execute(statement)
            _require_marker_schema(db)
            admission.require_schema(db)
    except ModeError:
        raise
    except admission.AdmissionError as exc:
        raise ModeSchemaError(
            "native Jobs admission schema is not usable: " + str(exc)) from exc
    except Exception as exc:
        raise ModeUnavailable(
            "native Jobs deployment-mode schema initialization failed") from exc


class NativeJobsDeploymentMode:
    """One durable, operator-controlled legacy/durable marker.

    ``db`` is the host ``Database`` (or a duck type exposing ``transaction``,
    ``one``, ``all`` and ``execute``).  All writes use the host's existing
    ``BEGIN IMMEDIATE`` transaction; this class never opens a second host
    connection and never awaits while a transaction is open.

    ``enabled`` defaults to false.  A disabled instance refuses every transition
    before touching the database.  Read-only diagnostics (``snapshot``,
    ``require_mode``, ``unresolved_count``) remain available so an operator can
    see the authoritative mode and unresolved admission rows even when the
    write path is off; disabling the feature never clears a row.
    """

    def __init__(self, db, *, enabled: bool = DEFAULT_ENABLED, clock=None):
        if db is None:
            raise TypeError("a host database is required")
        if type(enabled) is not bool:
            raise ValueError("enabled must be a bool")
        self.db = db
        self.enabled = enabled
        self._clock = clock or _timestamp

    # -- read-only --------------------------------------------------------
    def _state(self) -> ModeRecord | None:
        try:
            _require_marker_schema(self.db)
            return _read_row(self.db)
        except ModeError:
            raise
        except Exception as exc:
            raise ModeUnavailable(
                "native Jobs deployment-mode read failed") from exc

    def snapshot(self) -> ModeRecord | None:
        """Return the authoritative record without changing anything.

        ``None`` means the table exists but no explicit bootstrap has happened;
        callers that need a usable mode must treat it as ``ModeMissing``.
        """
        return self._state()

    def require_mode(self, expected_mode: str, *,
                     fence: int | None = None) -> ModeRecord:
        """Mixed-mode refusal: the marker must match this host's expectation.

        A host configured for ``legacy`` must not run against a ``durable``
        marker, and vice versa.  Passing ``fence`` additionally refuses a stale
        cached view: the marker's monotonic fence must still be the one observed
        by the caller.  This check is read-only and works even when the write
        path is disabled.
        """
        if type(expected_mode) is not str or expected_mode not in MODES:
            raise ValueError("expected_mode must be legacy or durable")
        if fence is not None and (type(fence) is not int or fence < 1):
            raise ValueError("fence must be a positive integer")
        record = self._state()
        if record is None:
            raise ModeMissing(
                "native Jobs deployment mode has not been explicitly bootstrapped")
        if record.mode != expected_mode:
            raise ModeMismatch(
                "native Jobs deployment mode does not match this host",
                expected_mode=expected_mode,
                actual_mode=record.mode,
                expected_fence=fence,
                actual_fence=record.fence,
            )
        if fence is not None and record.fence != fence:
            raise ModeMismatch(
                "native Jobs deployment-mode fence changed since it was observed",
                expected_mode=expected_mode,
                actual_mode=record.mode,
                expected_fence=fence,
                actual_fence=record.fence,
            )
        return record

    def _active_admission_count(self) -> int:
        """Count active admission rows and validate every state.

        A missing or partial admission schema is a ``ModeSchemaError``: durable
        migration cannot proceed without the admission fence.  Malformed rows
        fail closed instead of being counted as inactive.
        """
        try:
            admission.require_schema(self.db)
            rows = self.db.all(
                f"SELECT state,released_at FROM {admission.TABLE}")
        except admission.AdmissionError as exc:
            raise ModeSchemaError(
                "native Jobs admission schema is not initialized or is invalid"
            ) from exc
        except ModeError:
            raise
        except Exception as exc:
            raise ModeUnavailable(
                "native Jobs admission read failed") from exc
        active = 0
        for row in rows:
            state = row["state"]
            released_at = row["released_at"]
            if state not in admission.STATES:
                raise ModeInvalid(
                    "native Jobs admission row has an unknown state")
            if state == admission.STATE_ACTIVE and released_at is not None:
                raise ModeInvalid(
                    "native Jobs active admission row has a release timestamp")
            if state == admission.STATE_RELEASED and released_at is None:
                raise ModeInvalid(
                    "native Jobs released admission row has no release timestamp")
            if state == admission.STATE_ACTIVE:
                active += 1
        return active

    def unresolved_count(self) -> int:
        """Read-only count of active admission rows (never auto-released)."""
        return self._active_admission_count()

    # -- explicit operator transitions -----------------------------------
    def _require_writes_enabled(self) -> None:
        if not self.enabled:
            raise ModeDisabled("native Jobs deployment-mode migration is disabled")

    def _blocked_by_admissions(self) -> int:
        try:
            active = self._active_admission_count()
        except ModeSchemaError as exc:
            raise MigrationBlocked(
                "native Jobs admission schema must be initialized before "
                "changing deployment mode",
                reason="admission_schema_missing",
            ) from exc
        if active:
            raise MigrationBlocked(
                "unresolved native Jobs admission rows block a mode change",
                reason="unresolved_admissions",
                active_admissions=active,
            )
        return active

    def _require_admission_schema(self) -> None:
        """A durable marker without the reusable admission schema is invalid."""
        try:
            admission.require_schema(self.db)
        except admission.AdmissionError as exc:
            raise MigrationBlocked(
                "native Jobs admission schema must be initialized while the "
                "deployment mode is durable",
                reason="admission_schema_missing",
            ) from exc

    def _blocked_if_admission_rows_exist(self) -> int:
        """Refuse a legacy-only state while unresolved admission rows exist.

        A legacy marker may coexist with no admission table (a pure legacy
        deployment).  If the reusable table does exist, every row must be valid
        and none may be ``active``: bootstrap or an idempotent legacy result
        must not legitimise an unresolved durable writer.
        """
        if admission.TABLE not in _tables(self.db):
            return 0
        return self._blocked_by_admissions()

    def bootstrap_legacy(self, approval: MigrationApproval) -> MigrationResult:
        """Explicitly install the initial ``legacy`` marker.

        Only an absent marker is bootstrapped with ``expected_revision`` of
        ``None`` or ``0``.  Re-running with the current revision is an
        idempotent ``unchanged`` result; a different revision is stale and a
        non-legacy marker is a conflict.  No admission row is read or changed.
        """
        self._require_writes_enabled()
        if type(approval) is not MigrationApproval:
            raise TypeError("an explicit migration approval is required")
        stamp = self._clock()
        result = None
        try:
            with self.db.transaction():
                _require_marker_schema(self.db)
                current = _read_row(self.db)
                if current is None:
                    if approval.expected_revision not in (None, 0):
                        raise MigrationStale(
                            "deployment-mode marker is absent",
                            expected_revision=approval.expected_revision,
                            actual_revision=0,
                        )
                    self._blocked_if_admission_rows_exist()
                    revision = fence = 1
                    cursor = self.db.execute(
                        f"INSERT INTO {TABLE}"
                        "(id,mode,revision,fence,transition,updated_at,"
                        "updated_by,evidence) VALUES(1,?,?,?,?,?,?,?)",
                        (MODE_LEGACY, revision, fence, TRANSITION_BOOTSTRAP,
                         stamp, approval.operator, approval.evidence),
                    )
                    if cursor.rowcount != 1:
                        raise ModeUnavailable(
                            "native Jobs deployment-mode bootstrap was not atomic")
                    written = _expect(
                        _read_row(self.db), mode=MODE_LEGACY,
                        revision=revision, fence=fence,
                        transition=TRANSITION_BOOTSTRAP)
                    result = MigrationResult(
                        mode=written.mode, previous_mode=MODE_LEGACY,
                        revision=written.revision, fence=written.fence,
                        transition=written.transition, outcome="bootstrapped")
                else:
                    if approval.expected_revision is None:
                        raise MigrationConflict(
                            "deployment-mode marker already exists; an explicit "
                            "expected revision is required",
                            mode=current.mode, reason="marker_present",
                        )
                    if approval.expected_revision != current.revision:
                        raise MigrationStale(
                            "deployment-mode bootstrap did not match the "
                            "current revision",
                            expected_revision=approval.expected_revision,
                            actual_revision=current.revision,
                        )
                    if current.mode != MODE_LEGACY:
                        raise MigrationConflict(
                            "deployment-mode marker is already durable",
                            mode=current.mode, reason="wrong_mode",
                        )
                    self._blocked_if_admission_rows_exist()
                    result = MigrationResult(
                        mode=current.mode, previous_mode=current.mode,
                        revision=current.revision, fence=current.fence,
                        transition=current.transition, outcome="unchanged")
        except ModeError:
            raise
        except Exception as exc:
            raise ModeUnavailable(
                "native Jobs deployment-mode bootstrap failed") from exc
        return result

    def migrate_to_durable(self, approval: MigrationApproval) -> MigrationResult:
        """Operator-approved ``legacy`` -> ``durable`` transition.

        Preconditions, all checked in one ``BEGIN IMMEDIATE`` transaction:

        * the marker is explicitly bootstrapped to ``legacy``;
        * ``approval.expected_revision`` equals the current revision;
        * the operator attests that legacy runtime creation is fenced;
        * the reusable admission schema exists and has no ``active`` row.

        An already-durable marker at the expected revision is an idempotent
        ``unchanged`` result and does not advance the revision or fence.  A
        released admission row is retained as evidence and does not block.
        """
        self._require_writes_enabled()
        if type(approval) is not MigrationApproval:
            raise TypeError("an explicit migration approval is required")
        if approval.expected_revision is None:
            raise ValueError(
                "an explicit expected_revision is required to migrate")
        if not approval.legacy_runtime_creation_fenced:
            raise MigrationBlocked(
                "operator approval must attest that legacy runtime creation "
                "is fenced before durable activation",
                reason="legacy_runtime_creation_not_fenced",
            )
        stamp = self._clock()
        result = None
        try:
            with self.db.transaction():
                _require_marker_schema(self.db)
                current = _read_row(self.db)
                if current is None:
                    raise ModeMissing(
                        "native Jobs deployment mode has not been bootstrapped")
                if approval.expected_revision != current.revision:
                    raise MigrationStale(
                        "deployment-mode migration did not match the current "
                        "revision",
                        expected_revision=approval.expected_revision,
                        actual_revision=current.revision,
                    )
                if current.mode == MODE_DURABLE:
                    self._require_admission_schema()
                    result = MigrationResult(
                        mode=current.mode, previous_mode=current.mode,
                        revision=current.revision, fence=current.fence,
                        transition=current.transition, outcome="unchanged")
                elif current.mode != MODE_LEGACY:
                    raise ModeInvalid(
                        "native Jobs deployment-mode record has an unknown mode")
                else:
                    self._blocked_by_admissions()
                    revision = current.revision + 1
                    fence = current.fence + 1
                    if revision > MAX_COUNTER or fence > MAX_COUNTER:
                        raise ModeUnavailable(
                            "native Jobs deployment-mode counter exhausted")
                    cursor = self.db.execute(
                        f"UPDATE {TABLE} SET mode=?,revision=?,fence=?,"
                        "transition=?,updated_at=?,updated_by=?,evidence=? "
                        "WHERE id=1 AND mode=? AND revision=?",
                        (MODE_DURABLE, revision, fence, TRANSITION_ACTIVATE,
                         stamp, approval.operator, approval.evidence,
                         MODE_LEGACY, current.revision),
                    )
                    if cursor.rowcount != 1:
                        raise MigrationStale(
                            "deployment-mode activation compare-and-swap lost",
                            expected_revision=approval.expected_revision,
                            actual_revision=current.revision,
                        )
                    written = _expect(
                        _read_row(self.db), mode=MODE_DURABLE,
                        revision=revision, fence=fence,
                        transition=TRANSITION_ACTIVATE)
                    result = MigrationResult(
                        mode=written.mode, previous_mode=MODE_LEGACY,
                        revision=written.revision, fence=written.fence,
                        transition=written.transition, outcome="activated")
        except ModeError:
            raise
        except Exception as exc:
            raise ModeUnavailable(
                "native Jobs deployment-mode activation failed") from exc
        return result

    def rollback_to_legacy(self, approval: MigrationApproval) -> MigrationResult:
        """Operator-approved ``durable`` -> ``legacy`` transition.

        Preconditions, all checked in one ``BEGIN IMMEDIATE`` transaction:

        * the marker is explicitly bootstrapped to ``durable``;
        * ``approval.expected_revision`` equals the current revision;
        * the operator attests that durable writer creation is fenced;
        * the admission schema exists and has no ``active`` row.

        The admission table and every row are retained; this method only changes
        the marker.  An already-legacy marker at the expected revision is an
        idempotent ``unchanged`` result.
        """
        self._require_writes_enabled()
        if type(approval) is not MigrationApproval:
            raise TypeError("an explicit migration approval is required")
        if approval.expected_revision is None:
            raise ValueError(
                "an explicit expected_revision is required to roll back")
        if not approval.durable_writer_creation_fenced:
            raise MigrationBlocked(
                "operator approval must attest that durable writer creation "
                "is fenced before rollback",
                reason="durable_writer_creation_not_fenced",
            )
        stamp = self._clock()
        result = None
        try:
            with self.db.transaction():
                _require_marker_schema(self.db)
                current = _read_row(self.db)
                if current is None:
                    raise ModeMissing(
                        "native Jobs deployment mode has not been bootstrapped")
                if approval.expected_revision != current.revision:
                    raise MigrationStale(
                        "deployment-mode rollback did not match the current "
                        "revision",
                        expected_revision=approval.expected_revision,
                        actual_revision=current.revision,
                    )
                if current.mode == MODE_LEGACY:
                    self._blocked_if_admission_rows_exist()
                    result = MigrationResult(
                        mode=current.mode, previous_mode=current.mode,
                        revision=current.revision, fence=current.fence,
                        transition=current.transition, outcome="unchanged")
                elif current.mode != MODE_DURABLE:
                    raise ModeInvalid(
                        "native Jobs deployment-mode record has an unknown mode")
                else:
                    self._blocked_by_admissions()
                    revision = current.revision + 1
                    fence = current.fence + 1
                    if revision > MAX_COUNTER or fence > MAX_COUNTER:
                        raise ModeUnavailable(
                            "native Jobs deployment-mode counter exhausted")
                    cursor = self.db.execute(
                        f"UPDATE {TABLE} SET mode=?,revision=?,fence=?,"
                        "transition=?,updated_at=?,updated_by=?,evidence=? "
                        "WHERE id=1 AND mode=? AND revision=?",
                        (MODE_LEGACY, revision, fence, TRANSITION_ROLLBACK,
                         stamp, approval.operator, approval.evidence,
                         MODE_DURABLE, current.revision),
                    )
                    if cursor.rowcount != 1:
                        raise MigrationStale(
                            "deployment-mode rollback compare-and-swap lost",
                            expected_revision=approval.expected_revision,
                            actual_revision=current.revision,
                        )
                    written = _expect(
                        _read_row(self.db), mode=MODE_LEGACY,
                        revision=revision, fence=fence,
                        transition=TRANSITION_ROLLBACK)
                    result = MigrationResult(
                        mode=written.mode, previous_mode=MODE_DURABLE,
                        revision=written.revision, fence=written.fence,
                        transition=written.transition, outcome="rolled_back")
        except ModeError:
            raise
        except Exception as exc:
            raise ModeUnavailable(
                "native Jobs deployment-mode rollback failed") from exc
        return result
