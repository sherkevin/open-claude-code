"""Owner-scoped, feature-gated read-only native Jobs/Terminal status.

The host reads the pinned Node projection only for the exact idle, owned
Harness session already bound to a conversation. Both official receipts must be
for that session, fresh, available and structurally valid; a disabled feature,
an unavailable registry and an invalid or foreign receipt are distinct
failures, never an empty "all clear".

This module never starts a job, allocates a PTY, reads terminal output, sends
terminal input, executes a shell, calls a tool or prompts the model. An empty
live registry proves only that no live entry was reported at this observation;
it is not evidence that a process exited or that earlier work completed
durably. The response therefore carries ``completion_evidence: "none"``.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Response

from .harness_native_state import (
    JobsStateReceipt, LeaseStateError, PINNED_COMMIT, TerminalStateReceipt,
    state_from_receipts,
)
from .security import AppError


def require_native_state_session(service, cid, user, expected_session=None):
    """Owner, exact idle native session, memory and assistant gate for one read."""
    if service.policy.is_trial or not service.settings.harness_native_state_enabled:
        raise AppError(404, "NATIVE_STATE_DISABLED", "原生任务状态只读试点尚未开启")
    row = service.require("conversations", cid, user)
    if not service.require("users", user["id"])["enabled"]:
        raise AppError(403, "USER_DISABLED", "账号已停用")
    if row.get("runtime_type") != "harness" or not row.get("harness_session_id"):
        raise AppError(409, "NATIVE_STATE_SESSION_NOT_READY", "请先完成一次 Harness 对话")
    if row["archived"] or row["active_run_id"]:
        raise AppError(409, "NATIVE_STATE_SESSION_BUSY", "原生任务状态仅支持未归档的空闲会话")
    if expected_session is not None and row["harness_session_id"] != expected_session:
        raise AppError(409, "NATIVE_STATE_SESSION_CHANGED", "原生会话已变化，请刷新任务状态")
    if service.db.one(
            "SELECT conversation_id FROM conversation_memory_scopes "
            "WHERE conversation_id=? AND mutation_id IS NOT NULL", (cid,)):
        raise AppError(409, "MEMORY_BUSY", "记忆正在更新，请稍后重试")
    service.usable_assistant(row["assistant_id"], user)
    return row


def native_state_view(jobs, terminals, *, session_id: str, now_ms: int) -> dict:
    """Validate both receipts and return the status-only product projection.

    Raises the explicit product failures rather than degrading to an empty
    registry: unavailable receipts are 503, while malformed, foreign or stale
    receipts are 502. The caller must pass the session id it owns and the
    observation time used for the freshness decision.
    """
    try:
        jobs = jobs if isinstance(jobs, JobsStateReceipt) else JobsStateReceipt.model_validate(jobs)
        terminals = (terminals if isinstance(terminals, TerminalStateReceipt)
                     else TerminalStateReceipt.model_validate(terminals))
    except ValueError:
        raise AppError(502, "NATIVE_STATE_RECEIPT_INVALID",
                       "原生任务状态回执格式无效") from None
    if not jobs.available or not terminals.available:
        raise AppError(503, "NATIVE_STATE_UNAVAILABLE",
                       "原生任务状态服务不可用，未返回可核验状态")
    try:
        state = state_from_receipts(jobs, terminals, session_id=session_id, now_ms=now_ms)
    except LeaseStateError:
        raise AppError(502, "NATIVE_STATE_RECEIPT_INVALID",
                       "原生任务状态回执与会话、时效或可用性不符") from None
    return {
        "schema": "harness-native-state/v1",
        "source_commit": PINNED_COMMIT,
        "session_id": state.session_id,
        "observed_at": state.observed_at,
        "available": True,
        "live_only": True,
        # Only live process-local registry entries were read. Terminal entries
        # may carry their own exit status; an empty registry does not prove
        # that any process exited or that earlier work finished durably.
        "completion_evidence": "none",
        "jobs": [item.model_dump(exclude_unset=True) for item in jobs.jobs],
        "terminals": [item.model_dump(exclude_unset=True) for item in terminals.terminals],
        "live_jobs": state.live_jobs,
        "live_terminals": state.live_terminals,
        "execution_enabled": False,
    }


def create_native_state_router(svc, authenticated):
    router = APIRouter(prefix="/api/v1/conversations/{conversation_id}/native-state")

    @router.get("")
    async def get(conversation_id: str, response: Response,
                  service=Depends(svc), user=Depends(authenticated)):
        response.headers["Cache-Control"] = "no-store"
        return await service.manager.native_state(conversation_id, user)

    return router
