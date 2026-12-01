"""Owner-scoped, feature-gated native Jobs start admission and approval request.

The router exposes two deliberately non-executing seams:

* ``POST /approval-request`` creates one pending **dual-administrator** approval
  through the existing high-risk policy engine.  The caller supplies only the
  canonical intent, run and expected session; the approval id, normalized
  arguments, policy snapshot, allowlist and vote requirement are generated
  server-side and bound in one transaction.  A legacy or alternate approval
  cannot be substituted when the start route later consumes it.
* ``POST /start`` admits one canonical, owner-bound start intent and records it
  as **non-executing**.  It reuses the existing authoritative sources rather
  than introducing a scheduler or producer:

  * ``conversations`` -- exact owner and bound Harness session;
  * ``runs``         -- the request ledger row the intent belongs to;
  * ``approvals``    -- one already granted ``native_jobs_start`` approval whose
    immutable argument digest equals this canonical intent;
  * ``native_jobs_approval_request`` -- when the actual approval-request entry
    is enabled, the exact owner/session/run/intent/policy binding;
  * ``native_jobs_deployment_mode`` -- the authoritative ``durable`` marker,
    re-checked inside the same ``BEGIN IMMEDIATE`` transaction.

Both successful responses say ``execution_enabled=false``,
``dispatch="not_performed"``, ``producer="unavailable"``,
``containment="unproven"`` and ``completion_evidence="none"``.  This router
never starts a job, allocates a PTY, opens a shell, spawns a process, calls a
model or performs a network request.  ``require_dispatch_authorized`` is the
single fail-closed hook a future producer must call; it always refuses until
every writer has an exact exit/containment proof (P2-003af).

Both features are default-off: ``main.create_app`` mounts the router only when
``settings.harness_native_jobs_start_admission_enabled`` is true, and
``config.Settings`` refuses that switch unless the deployment mode is
explicitly ``durable``.  The approval-request routes additionally require
``settings.harness_native_jobs_approval_request_enabled``.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Response
from pydantic import Field

from .db import offload, offload_write
from .models import InputModel
from .native_jobs_approval_request import (
    NativeJobsApprovalRequest, ApprovalRequestConflict, ApprovalRequestDisabled,
    ApprovalRequestError, ApprovalRequestForeign, ApprovalRequestModeRefused,
    ApprovalRequestPolicy, ApprovalRequestRecord, ApprovalRequestRevoked,
)
from .native_jobs_deployment_mode import MODE_DURABLE, ModeError, require_current_mode
from .native_jobs_start_admission import (
    MAX_LABEL, NativeJobsStartAdmission, StartAdmissionConflict,
    StartAdmissionDisabled, StartAdmissionError, StartAdmissionExpired,
    StartAdmissionForeign, StartAdmissionModeRefused, StartAdmissionRecord,
    StartAdmissionRevoked,
)
from .security import AppError

SESSION_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$"
REQUEST_PATTERN = r"^[A-Za-z0-9_-]{8,128}$"
KIND_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$"


class NativeJobsStartIntent(InputModel):
    """One explicit, confirmed, non-executing start intent."""

    harness_session_id: str = Field(pattern=SESSION_PATTERN)
    client_request_id: str = Field(pattern=REQUEST_PATTERN)
    approval_id: str = Field(pattern=REQUEST_PATTERN)
    run_id: str = Field(pattern=REQUEST_PATTERN)
    kind: str = Field(pattern=KIND_PATTERN)
    label: str = Field(min_length=1, max_length=MAX_LABEL)
    confirm: Literal[True]


class NativeJobsApprovalRequestIntent(InputModel):
    """The caller supplies only the intent; approval data is server-generated.

    ``extra="forbid"`` on ``InputModel`` means an ``approval_id``,
    ``arguments``, ``status``, ``approver_ids`` or policy field is a 422, not a
    way to fabricate an approval.
    """

    harness_session_id: str = Field(pattern=SESSION_PATTERN)
    client_request_id: str = Field(pattern=REQUEST_PATTERN)
    run_id: str = Field(pattern=REQUEST_PATTERN)
    kind: str = Field(pattern=KIND_PATTERN)
    label: str = Field(min_length=1, max_length=MAX_LABEL)
    confirm: Literal[True]


def start_admission_enabled(service) -> bool:
    return bool(
        not service.policy.is_trial
        and getattr(service.settings,
                    "harness_native_jobs_start_admission_enabled", False)
    )


def approval_request_enabled(service) -> bool:
    return bool(
        not service.policy.is_trial
        and getattr(service.settings,
                    "harness_native_jobs_approval_request_enabled", False)
    )


def require_start_admission_enabled(service) -> None:
    if not start_admission_enabled(service):
        raise AppError(404, "NATIVE_JOBS_START_DISABLED",
                       "原生任务启动准入试点尚未开启")


def require_approval_request_enabled(service) -> None:
    if not approval_request_enabled(service):
        raise AppError(404, "NATIVE_JOBS_APPROVAL_REQUEST_DISABLED",
                       "原生任务审批申请试点尚未开启")


def _require_durable_mode(db) -> None:
    """Fail closed unless the authoritative marker is ``durable``."""
    try:
        require_current_mode(db, MODE_DURABLE)
    except ModeError as error:
        raise StartAdmissionModeRefused(
            "native Jobs deployment mode is not durable for this host",
            reason="deployment_mode",
        ) from error


def _error(error: StartAdmissionError) -> AppError:
    if isinstance(error, StartAdmissionDisabled):
        return AppError(404, "NATIVE_JOBS_START_DISABLED", "原生任务启动准入试点尚未开启")
    if isinstance(error, StartAdmissionForeign):
        # Do not leak whether a foreign conversation, run or approval exists.
        return AppError(404, "NATIVE_JOBS_START_NOT_FOUND", "资源不存在或无访问权限")
    if isinstance(error, StartAdmissionRevoked):
        return AppError(409, "NATIVE_JOBS_START_APPROVAL_REVOKED",
                        "原生任务启动审批已撤销或运行已取消")
    if isinstance(error, StartAdmissionExpired):
        return AppError(409, "NATIVE_JOBS_START_APPROVAL_EXPIRED",
                        "原生任务启动审批已过期，请重新申请")
    if isinstance(error, StartAdmissionConflict):
        if error.reason == "session_changed":
            return AppError(409, "NATIVE_JOBS_START_SESSION_CHANGED",
                            "原生会话已变化，请刷新后重试")
        return AppError(409, "NATIVE_JOBS_START_CONFLICT", "请求标识或审批已被占用")
    if isinstance(error, StartAdmissionModeRefused):
        return AppError(409, "NATIVE_JOBS_START_MODE_REFUSED",
                        "当前部署模式不允许原生任务启动")
    # Schema and persistence failures are unavailable, never a silent success.
    return AppError(503, "NATIVE_JOBS_START_UNAVAILABLE",
                    "原生任务启动准入暂不可用，未创建任何执行")


def _view(record: StartAdmissionRecord) -> dict:
    return {
        "schema": "native-jobs-start-admission/v1",
        "conversation_id": record.conversation_id,
        "client_request_id": record.client_request_id,
        "approval_id": record.approval_id,
        "run_id": record.run_id,
        "harness_session_id": record.harness_session_id,
        "request_digest": record.request_digest,
        "state": record.state,
        # The intent is admitted but deliberately non-executing.
        "execution_enabled": False,
        "dispatch": "not_performed",
        "producer": "unavailable",
        "containment": "unproven",
        "completion_evidence": "none",
        "replayed": record.replayed,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
    }


def _approval_error(error: ApprovalRequestError) -> AppError:
    if isinstance(error, ApprovalRequestDisabled):
        return AppError(404, "NATIVE_JOBS_APPROVAL_REQUEST_DISABLED",
                        "原生任务审批申请试点尚未开启")
    if isinstance(error, ApprovalRequestForeign):
        # Do not leak whether a foreign conversation or run exists.
        return AppError(404, "NATIVE_JOBS_APPROVAL_REQUEST_NOT_FOUND",
                        "资源不存在或无访问权限")
    if isinstance(error, ApprovalRequestPolicy):
        return AppError(409, "NATIVE_JOBS_APPROVAL_REQUEST_POLICY_REQUIRED",
                        "当前未启用可审批原生任务启动的双人策略")
    if isinstance(error, ApprovalRequestModeRefused):
        return AppError(409, "NATIVE_JOBS_APPROVAL_REQUEST_MODE_REFUSED",
                        "当前部署模式不允许申请原生任务审批")
    if isinstance(error, ApprovalRequestRevoked):
        return AppError(409, "NATIVE_JOBS_APPROVAL_REQUEST_REVOKED",
                        "运行已取消，不能申请原生任务启动审批")
    if isinstance(error, ApprovalRequestConflict):
        if error.reason == "session_changed":
            return AppError(409, "NATIVE_JOBS_APPROVAL_REQUEST_SESSION_CHANGED",
                            "原生会话已变化，请刷新后重试")
        return AppError(409, "NATIVE_JOBS_APPROVAL_REQUEST_CONFLICT",
                        "请求标识或规范意图已被占用")
    # Schema and persistence failures are unavailable, never a silent success.
    return AppError(503, "NATIVE_JOBS_APPROVAL_REQUEST_UNAVAILABLE",
                    "原生任务审批申请暂不可用，未创建任何审批")


def _approval_view(record: ApprovalRequestRecord) -> dict:
    return {
        "schema": "native-jobs-approval-request/v1",
        "conversation_id": record.conversation_id,
        "client_request_id": record.client_request_id,
        "approval_id": record.approval_id,
        "run_id": record.run_id,
        "harness_session_id": record.harness_session_id,
        "request_digest": record.request_digest,
        "tool_name": "native_jobs_start",
        "approval_mode": record.approval_mode,
        "required_approvals": record.required_approvals,
        "approval_policy_id": record.approval_policy_id,
        "approval_policy_revision": record.approval_policy_revision,
        "approval_policy_digest": record.approval_policy_digest,
        "approval_request_digest": record.approval_request_digest,
        "status": record.status,
        "expired": record.expired,
        "policy_current": record.policy_current,
        "votes": record.votes,
        "approver_ids": list(record.approver_ids),
        "provenance_verified": record.provenance_verified,
        # An approval request is never an execution.
        "execution_enabled": False,
        "dispatch": "not_performed",
        "producer": "unavailable",
        "containment": "unproven",
        "completion_evidence": "none",
        "replayed": record.replayed,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
    }


def _owner_context(service, conversation_id: str, user, session_id: str, *,
                   prefix: str) -> dict:
    conversation = service.require("conversations", conversation_id, user)
    owner = service.require("users", user["id"])
    if not owner["enabled"]:
        raise AppError(403, "USER_DISABLED", "账号已停用")
    if conversation.get("archived"):
        raise AppError(409, f"{prefix}_SESSION_BUSY",
                       "原生任务入口仅支持未归档会话")
    if (conversation.get("runtime_type") != "harness"
            or conversation.get("harness_session_id") != session_id):
        raise AppError(409, f"{prefix}_SESSION_CHANGED",
                       "原生会话已变化，请刷新后重试")
    return conversation


def _owner_gate(service, conversation_id: str, user, session_id: str) -> dict:
    require_start_admission_enabled(service)
    return _owner_context(service, conversation_id, user, session_id,
                          prefix="NATIVE_JOBS_START")


def _approval_owner_gate(service, conversation_id: str, user,
                         session_id: str) -> dict:
    require_approval_request_enabled(service)
    return _owner_context(service, conversation_id, user, session_id,
                          prefix="NATIVE_JOBS_APPROVAL_REQUEST")


def _approval_store(service) -> NativeJobsApprovalRequest:
    return NativeJobsApprovalRequest(
        service.db,
        enabled=True,
        snapshot=service.high_risk_approval.request_snapshot,
        policy_current=service.high_risk_approval._row_policy_current,
        ttl_seconds=int(service.settings.approval_seconds),
    )


def _require_durable_mode_for_approval(db) -> None:
    try:
        _require_durable_mode(db)
    except StartAdmissionModeRefused as error:
        raise ApprovalRequestModeRefused(
            "native Jobs deployment mode is not durable for this host",
            reason="deployment_mode",
        ) from error


def _request_approval(service, conversation_id: str, user,
                      body: NativeJobsApprovalRequestIntent):
    store = _approval_store(service)
    return store.request(
        conversation_id=conversation_id,
        client_request_id=body.client_request_id,
        kind=body.kind,
        label=body.label,
        run_id=body.run_id,
        user_id=user["id"],
        expected_session_id=body.harness_session_id,
        authorize=lambda: _require_durable_mode_for_approval(service.db),
    )


def _admit(service, conversation_id: str, user, body: NativeJobsStartIntent):
    store = NativeJobsStartAdmission(
        service.db, enabled=True,
        approval_current=service.high_risk_approval._row_policy_current)
    return store.admit(
        conversation_id=conversation_id,
        client_request_id=body.client_request_id,
        kind=body.kind,
        label=body.label,
        approval_id=body.approval_id,
        run_id=body.run_id,
        user_id=user["id"],
        expected_session_id=body.harness_session_id,
        authorize=lambda: _require_durable_mode(service.db),
        require_approval_request=approval_request_enabled(service),
    )


def create_native_jobs_start_router(svc, authenticated):
    router = APIRouter(prefix="/api/v1/conversations/{conversation_id}/native-jobs")

    @router.post("/start")
    async def start(conversation_id: str, body: NativeJobsStartIntent,
                    response: Response, service=Depends(svc),
                    user=Depends(authenticated)):
        response.headers["Cache-Control"] = "no-store"
        await offload(_owner_gate, service, conversation_id, user,
                      body.harness_session_id)
        try:
            record = await offload_write(_admit, service, conversation_id,
                                         user, body)
        except StartAdmissionError as error:
            raise _error(error) from None
        return _view(record)

    @router.get("/start/{client_request_id}")
    async def read(conversation_id: str, client_request_id: str,
                   response: Response, service=Depends(svc),
                   user=Depends(authenticated)):
        response.headers["Cache-Control"] = "no-store"
        require_start_admission_enabled(service)
        await offload(service.require, "conversations", conversation_id, user)
        store = NativeJobsStartAdmission(service.db, enabled=True)
        try:
            record = await offload(store.snapshot, conversation_id,
                                   client_request_id)
        except StartAdmissionError as error:
            raise _error(error) from None
        if record is None:
            raise AppError(404, "NATIVE_JOBS_START_NOT_FOUND", "资源不存在或无访问权限")
        return _view(record)

    @router.post("/approval-request")
    async def request_approval(conversation_id: str,
                               body: NativeJobsApprovalRequestIntent,
                               response: Response, service=Depends(svc),
                               user=Depends(authenticated)):
        response.headers["Cache-Control"] = "no-store"
        await offload(_approval_owner_gate, service, conversation_id, user,
                      body.harness_session_id)
        try:
            record = await offload_write(_request_approval, service,
                                         conversation_id, user, body)
        except ApprovalRequestError as error:
            raise _approval_error(error) from None
        return _approval_view(record)

    @router.get("/approval-request/{client_request_id}")
    async def read_approval_request(conversation_id: str,
                                    client_request_id: str,
                                    response: Response, service=Depends(svc),
                                    user=Depends(authenticated)):
        response.headers["Cache-Control"] = "no-store"
        require_approval_request_enabled(service)
        await offload(service.require, "conversations", conversation_id, user)
        store = _approval_store(service)
        try:
            record = await offload(store.snapshot, conversation_id,
                                   client_request_id)
        except ApprovalRequestError as error:
            raise _approval_error(error) from None
        if record is None:
            raise AppError(404, "NATIVE_JOBS_APPROVAL_REQUEST_NOT_FOUND",
                           "资源不存在或无访问权限")
        return _approval_view(record)

    return router
