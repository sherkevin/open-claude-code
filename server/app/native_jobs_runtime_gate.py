"""Fail-closed product gate for native Harness runtime construction.

This is the product integration of the isolated deployment-mode contract in
:mod:`app.native_jobs_deployment_mode`.  It performs one read-only check
immediately before an actor constructs/connects a native Harness runtime; it
does not create schema, bootstrap a marker, change a mode, admit a writer, or
touch an admission row.

Rules
-----
* ``AGENT_NATIVE_JOBS_DEPLOYMENT_MODE`` unset (the default) means a legacy
  expectation.  An unmigrated database with no marker table therefore keeps
  the existing native Harness behavior.
* An explicit ``legacy``/``durable`` configuration is strict: the marker table
  must already exist and be valid.  A missing table, missing row, partial or
  malformed table, or a mode mismatch fails closed.
* A valid ``durable`` marker never admits a host whose configuration is unset
  or ``legacy`` -- that host expects legacy and must fail closed.
* A matching ``durable`` marker plus explicit ``durable`` configuration is
  accepted only for the parent ``SessionActor`` path (``allow_durable=True``).
  That caller must acquire the durable writer claim before the factory/connect;
  the claim re-validates the same mode/fence inside its own transaction.  Every
  other path (Harness child creation, a future producer, an unconfigured
  caller) is still refused, so this gate never silently falls back to the
  legacy runtime under a durable marker.
* SDK/``claude`` and every other executor bypass this function entirely.

The check is deliberately before construction, so a rejection never calls the
runtime factory and never opens a process.  It is **not** a quiescence proof:
the read happens before the spawn, it cannot stop an already-running old
binary, and another process can change the marker after the read but before
the spawn.  Operators must create/activate a mode only while every legacy
creation path is offline and must treat that offline quiescence as mandatory;
this gate cannot close that check-to-spawn race.
"""
from __future__ import annotations

import logging

from .native_jobs_admission import TABLE as ADMISSION_TABLE
from .native_jobs_deployment_mode import (
    MODE_DURABLE,
    MODE_LEGACY,
    TABLE,
    ModeError,
    ModeMissing,
    NativeJobsDeploymentMode,
)
from .security import AppError

log = logging.getLogger(__name__)

#: The configuration this host expects when the explicit setting is absent.
DEFAULT_MODE = MODE_LEGACY
#: Values accepted from :class:`app.config.Settings`.
CONFIGURED_MODES = (MODE_LEGACY, MODE_DURABLE)

ERROR_MISSING = "NATIVE_JOBS_DEPLOYMENT_GATE_MISSING"
ERROR_INVALID = "NATIVE_JOBS_DEPLOYMENT_GATE_INVALID"
ERROR_MISMATCH = "NATIVE_JOBS_DEPLOYMENT_GATE_MISMATCH"
ERROR_DURABLE_UNWIRED = "NATIVE_JOBS_DEPLOYMENT_GATE_DURABLE_UNWIRED"

_MISSING_MESSAGE = "原生任务部署模式尚未完成显式初始化，执行器暂不可用"
_INVALID_MESSAGE = "原生任务部署模式状态无法核验，执行器暂不可用"
_MISMATCH_MESSAGE = "此主机的原生任务部署模式与数据库记录不一致，执行器暂不可用"
_DURABLE_MESSAGE = "原生任务 durable 模式尚未授权此执行路径，执行器暂不可用"


def _reject(code: str, message: str) -> AppError:
    return AppError(503, code, message)


def configured_mode(settings) -> tuple[str, bool]:
    """Return ``(expected_mode, explicit)`` for this host.

    ``explicit`` distinguishes an unset deployment default from an operator
    who deliberately chose a mode.  Unset stays legacy-compatible with an
    unmigrated database; an explicit value requires an initialized marker.
    """
    raw = getattr(settings, "native_jobs_deployment_mode", "")
    if not isinstance(raw, str):
        raise _reject(ERROR_INVALID, _INVALID_MESSAGE)
    raw = raw.strip().lower()
    if raw not in ("",) + CONFIGURED_MODES:
        raise _reject(ERROR_INVALID, _INVALID_MESSAGE)
    return (raw or DEFAULT_MODE), raw != ""


def _schema_object_present(db, name: str) -> bool:
    """Probe the schema without creating anything.

    Any object with the marker name counts as "present": a view or otherwise
    non-table object is then rejected by the strict reader instead of being
    mistaken for an unmigrated database.
    """
    return bool(db.all(
        "SELECT name FROM sqlite_master WHERE name=? COLLATE NOCASE",
        (name,),
    ))


def require_native_jobs_runtime_allowed(service, config, *,
                                        allow_durable: bool = False):
    """Fail closed unless this host may construct a native Harness runtime.

    ``config`` is the conversation runtime configuration that
    ``SessionActor.ensure_runtime`` is about to use.  A non-Harness executor
    returns immediately, preserving SDK and other executors.  The function
    only reads: it never runs DDL, never bootstraps a marker and never mutates
    an admission row.

    ``allow_durable`` is true only for the parent ``SessionActor`` path.  It
    permits a matching explicit ``durable`` configuration and marker to
    continue, but the caller must then acquire the durable writer claim before
    the factory/connect: that claim re-validates the authoritative mode/fence
    inside its own ``BEGIN IMMEDIATE`` transaction.  The default false keeps
    Harness child creation and every other path refused while the marker is
    durable.
    """
    if type(allow_durable) is not bool:
        raise ValueError("allow_durable must be a bool")
    if not isinstance(config, dict) or config.get("runtime_type") != "harness":
        return None
    expected_mode, explicit = configured_mode(service.settings)
    db = service.db
    try:
        present = _schema_object_present(db, TABLE)
        admission_present = _schema_object_present(db, ADMISSION_TABLE)
    except Exception as exc:  # noqa: BLE001 - any read failure is a closed gate
        log.warning("Native Jobs deployment-mode schema probe failed: %s",
                    type(exc).__name__)
        raise _reject(ERROR_INVALID, _INVALID_MESSAGE) from exc
    if not present:
        if admission_present:
            raise _reject(ERROR_INVALID, _INVALID_MESSAGE)
        if explicit:
            log.warning("Native Jobs deployment mode is explicitly configured "
                        "but the marker table is absent")
            raise _reject(ERROR_MISSING, _MISSING_MESSAGE)
        # Unmigrated database and the default legacy expectation: preserve the
        # existing native Harness behavior without an implicit bootstrap.
        return None
    store = NativeJobsDeploymentMode(db, enabled=False)
    try:
        record = store.snapshot()
    except ModeMissing as exc:
        raise _reject(ERROR_MISSING, _MISSING_MESSAGE) from exc
    except ModeError as exc:
        log.warning("Native Jobs deployment-mode marker is unusable: %s",
                    exc.code)
        raise _reject(ERROR_INVALID, _INVALID_MESSAGE) from exc
    if record is None:
        raise _reject(ERROR_MISSING, _MISSING_MESSAGE)
    if record.mode != expected_mode:
        log.warning("Native Jobs deployment-mode mismatch: configured=%s "
                    "marker=%s", expected_mode, record.mode)
        raise _reject(ERROR_MISMATCH, _MISMATCH_MESSAGE)
    if record.mode == MODE_DURABLE:
        if not allow_durable:
            # Child creation, a producer path or any caller that did not opt in
            # must never spawn under a durable marker.
            log.warning("Native Jobs deployment mode is durable but this "
                        "runtime creation path is not authorized for it")
            raise _reject(ERROR_DURABLE_UNWIRED, _DURABLE_MESSAGE)
        # The parent actor acquires the durable writer claim next; that claim
        # re-validates this exact mode and fence in its BEGIN IMMEDIATE
        # transaction before the factory/connect.  This read alone is not the
        # decision.
        return record
    if admission_present:
        try:
            unresolved = store.unresolved_count()
        except ModeError as exc:
            raise _reject(ERROR_INVALID, _INVALID_MESSAGE) from exc
        if unresolved:
            raise _reject(ERROR_INVALID, _INVALID_MESSAGE)
    return record
