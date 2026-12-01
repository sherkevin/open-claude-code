"""Product wiring for one durable native Jobs writer claim per conversation.

This is the smallest integration of the isolated admission contract
(:mod:`app.native_jobs_admission`) and the authoritative deployment-mode marker
(:mod:`app.native_jobs_deployment_mode`) into the parent ``SessionActor`` native
Harness runtime.  It is enabled only when the host explicitly configures
``AGENT_NATIVE_JOBS_DEPLOYMENT_MODE=durable`` *and* the authoritative marker
says ``durable``.  An unset/legacy configuration, an absent marker and an
unmigrated database keep the existing legacy path untouched.

A claim is committed *before* the runtime factory and ``connect``:
``SessionActor.ensure_runtime`` acquires it first and only then constructs or
connects a runtime.  The claim transaction validates the authoritative
mode/fence through :func:`app.native_jobs_deployment_mode.require_current_mode`
inside the same ``BEGIN IMMEDIATE`` transaction as the admission insert/CAS.
There is no nested transaction and no await while that transaction is open, so
a concurrent mode transition either commits first (and the claim is refused) or
is refused because the active row already exists.  Two separate reads are never
used to decide the claim.

Release is deliberately narrow:

* only the exact ``WriterClaim`` created by this admission may release it
  (generation, owner token and host instance are compared in SQLite);
* the actor must also still own the exact runtime object whose captured
  ``owned_process`` object passed the P2-003y/z ``require_process_reaped``
  proof;
* when that close failed before the proof, the same-host
  :class:`app.runtime.NativeRuntimeFence` also keeps the exact claim at the
  manager after the actor retires; a later attempt may release only that claim
  after the *same runtime's* proof passes, and any failed or ambiguous release
  keeps the fence and refuses runtime creation;
* a factory/connect failure with an unknown process, cancellation, restart,
  elapsed time, PID inspection, an empty registry or a configuration switch
  never releases a row.

A release failure leaves the row ``active`` and blocks every later claim.  This
module has no recover/expire/reset/takeover/force-release API and performs no
automatic mode transition.  It creates no job, PTY, shell or child process: the
Harness child writer path and the actual Jobs/PTY producer remain refused.
"""
from __future__ import annotations

import logging
import uuid

from . import native_jobs_admission as admission
from .native_jobs_deployment_mode import (
    MODE_DURABLE,
    ModeError,
    ModeInvalid,
    ModeMismatch,
    ModeMissing,
    ModeSchemaError,
    ModeUnavailable,
    require_current_mode,
)
from .security import AppError

log = logging.getLogger(__name__)

#: One stable identity for this host process.  It is recorded in every claim,
#: compared again on release, and is not a lease: nothing renews or expires it.
HOST_INSTANCE = uuid.uuid4().hex

ERROR_DISABLED = "NATIVE_JOBS_WRITER_DISABLED"
ERROR_CONFLICT = "NATIVE_JOBS_WRITER_CONFLICT"
ERROR_MODE = "NATIVE_JOBS_WRITER_MODE"
ERROR_SCHEMA = "NATIVE_JOBS_WRITER_SCHEMA"
ERROR_UNAVAILABLE = "NATIVE_JOBS_WRITER_UNAVAILABLE"
ERROR_UNRESOLVED = "NATIVE_JOBS_WRITER_UNRESOLVED"

_DISABLED_MESSAGE = "原生任务持久写入未启用，执行器暂不可用"
_CONFLICT_MESSAGE = "此会话已有未解除的原生持久写入，执行器暂不可用"
_MODE_MESSAGE = "原生任务部署模式已变化，执行器暂不可用"
_SCHEMA_MESSAGE = "原生任务持久写入状态尚未初始化，执行器暂不可用"
_UNAVAILABLE_MESSAGE = "原生任务持久写入状态无法核验，执行器暂不可用"
_RELEASE_MESSAGE = "原生任务持久写入未能释放，执行器暂不可用"


def configured(settings) -> bool:
    """True only for an explicit ``durable`` host configuration.

    An unset value and an explicit ``legacy`` value both return false.  This is
    a pure configuration read; it never touches SQLite and never bootstraps,
    creates or changes a marker.  The value is normalized exactly like the
    product gate so both components agree on the same configuration.
    """
    raw = getattr(settings, "native_jobs_deployment_mode", "")
    return isinstance(raw, str) and raw.strip().lower() == MODE_DURABLE


def _mode_guard(db, expected_mode: str, expected_fence: int):
    """Build the synchronous guard executed inside the claim transaction.

    The guard only reads.  It raises :class:`AdmissionModeRefused` so the
    admission transaction aborts without writing a row and the product caller
    can map the refusal without depending on a second mode read.
    """

    def authorize():
        try:
            require_current_mode(db, expected_mode, fence=expected_fence)
        except ModeMissing as exc:
            raise admission.AdmissionModeRefused(
                "native Jobs deployment mode is not initialized",
                reason="missing",
            ) from exc
        except ModeMismatch as exc:
            raise admission.AdmissionModeRefused(
                "native Jobs deployment mode or fence changed before the claim",
                reason="mismatch",
            ) from exc
        except ModeInvalid as exc:
            raise admission.AdmissionModeRefused(
                "native Jobs deployment mode is invalid",
                reason="invalid",
            ) from exc
        except ModeSchemaError as exc:
            raise admission.AdmissionModeRefused(
                "native Jobs deployment mode schema is not usable",
                reason="schema",
            ) from exc
        except ModeUnavailable as exc:
            raise admission.AdmissionModeRefused(
                "native Jobs deployment mode cannot be read",
                reason="unavailable",
            ) from exc
        except ModeError as exc:
            raise admission.AdmissionModeRefused(
                "native Jobs deployment mode cannot be verified",
                reason="unavailable",
            ) from exc

    return authorize


def _expected_generation(store, conversation_id: str) -> int | None:
    """Return the compare-and-swap base observed for this conversation.

    The read is only a CAS base, never a safety decision: the in-transaction
    admission re-reads the row, refuses an active record and refuses a
    generation that moved between this read and the transaction.  A released
    row must be named explicitly, so a concurrent winner cannot be overwritten.
    """
    record = store.snapshot(conversation_id)
    if record is None:
        return None
    if record.state == admission.STATE_ACTIVE:
        raise admission.AdmissionConflict(
            "conversation already has an active native Jobs writer",
            conversation_id=conversation_id,
            generation=record.generation,
            state=record.state,
        )
    return record.generation


def acquire_durable_claim(service, conversation_id: str, *, fence: int,
                          holder: dict | None = None,
                          host_instance: str | None = None
                          ) -> admission.WriterClaim:
    """Commit the durable claim for one conversation before any runtime work.

    ``fence`` is the marker fence the caller observed.  It is re-validated
    inside the claim transaction; a stale observation is refused rather than
    reconciled.  ``holder`` is populated only after the transaction commits.
    """
    if not configured(service.settings):
        raise AppError(503, ERROR_DISABLED, _DISABLED_MESSAGE)
    if type(fence) is not int or fence < 1:
        raise ValueError("fence must be a positive integer")
    store = admission.NativeJobsWriterAdmission(
        service.db,
        enabled=True,
        host_instance=host_instance or HOST_INSTANCE,
    )
    try:
        expected = _expected_generation(store, conversation_id)
        return store.admit(
            conversation_id,
            expected_generation=expected,
            holder=holder,
            authorize=_mode_guard(service.db, MODE_DURABLE, fence),
        )
    except admission.AdmissionModeRefused as exc:
        raise AppError(409, ERROR_MODE, _MODE_MESSAGE) from exc
    except admission.AdmissionConflict as exc:
        raise AppError(409, ERROR_CONFLICT, _CONFLICT_MESSAGE) from exc
    except admission.AdmissionSchemaError as exc:
        raise AppError(503, ERROR_SCHEMA, _SCHEMA_MESSAGE) from exc
    except admission.AdmissionUnavailable as exc:
        raise AppError(503, ERROR_UNAVAILABLE, _UNAVAILABLE_MESSAGE) from exc
    except admission.AdmissionError as exc:
        raise AppError(503, ERROR_UNAVAILABLE, _UNAVAILABLE_MESSAGE) from exc


def release_durable_claim(service, claim: admission.WriterClaim
                          ) -> admission.ReleaseResult:
    """Release exactly this claim; never delete the row or infer an exit.

    The caller must already hold the P2-003y/z exact-process exit proof.  A
    stale, foreign or absent record is reported and never changed.  This
    function intentionally ignores the current configuration flag: a flag
    switch alone neither creates nor clears a claim, and only the exact owner
    of a proven-closed runtime may release it.
    """
    if type(claim) is not admission.WriterClaim:
        raise TypeError("an exact native Jobs writer claim is required")
    store = admission.NativeJobsWriterAdmission(
        service.db,
        enabled=True,
        host_instance=claim.host_instance,
    )
    try:
        return store.release(claim)
    except admission.AdmissionError as exc:
        raise AppError(503, ERROR_UNAVAILABLE, _RELEASE_MESSAGE) from exc
