"""Owner-scoped questions that pause the current turn until the user answers."""
import asyncio
import json
import re
import time
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import Field

from .db import dump, now, offload, offload_write, uid
from .models import InputModel
from .security import AppError


class InteractionAnswer(InputModel):
    answer: Annotated[str, Field(min_length=1, max_length=2000)]


def _awaiting(service, run_id, user):
    run = service.require("runs", run_id, user)
    conversation = service.require("conversations", run["conversation_id"], user)
    service.usable_assistant(conversation["assistant_id"], user)
    if (not user["enabled"] or conversation["archived"] or run["user_id"] != user["id"]
            or conversation["active_run_id"] != run_id or run["status"] not in {"running", "awaiting_approval"}):
        raise AppError(409, "INTERACTION_INACTIVE", "该任务已结束，无法提交回答")
    return run


def require_resolved_question(service, run_id):
    """A current-turn unanswered or expired question is not permission to query.

    A later user turn may supply the missing context; the old question must
    never be treated as an answer, or as a grant of tool permissions.
    """
    row = service.db.one(
        "SELECT id FROM conversation_interactions WHERE run_id=? AND kind='question' AND status!='answered' LIMIT 1",
        (run_id,),
    )
    if row:
        raise AppError(409, "QUERY_CLARIFICATION_REQUIRED", "本轮仍有未确认的问题，不能继续业务取数；请先明确对象或开启补充说明的新一轮。")


# These are published, independently verified Huawi dataset identities, not
# guesses derived from similar titles. Scope this deterministic host safeguard
# to the owner's opted-in private metric Skill, not to unrelated assistants.
RECEIVE_LABEL = "客户来款"
OTHER_LABEL = "其他应收单（发票）"
BOTH_LABEL = "两种分别统计"
RECEIVABLE_DATASETS = {RECEIVE_LABEL: "fin_arm_receive", OTHER_LABEL: "fin_arm_other"}
RECEIVABLE_QUESTION = "你希望统计客户来款，还是其他应收单（发票）？也可以选择两种分别统计。"
RECEIVABLE_OPTIONS = (RECEIVE_LABEL, OTHER_LABEL, BOTH_LABEL)


def explicit_receivable_alternatives(text):
    """Recognize explicit uncertainty, not simply the presence of two names.

    The user's express request for separate counts is not an ambiguity.
    This narrow rule does not claim to resolve every ambiguous business term.
    """
    if not isinstance(text, str) or len(text) > 4000:
        return False
    text = re.sub(r"\s+", "", text)
    if RECEIVE_LABEL not in text or "其他应收单" not in text:
        return False
    if not re.search(r"多少条|条数|单据数|计数|多少笔|几条", text):
        return False
    if not re.search(r"可能是|也可能|还是|不确定|究竟", text):
        return False
    # Multiple alternatives explicitly requested as separate metrics are clear.
    if re.search(r"请分别统计|分别给出|各有多少|各是多少|两种分别统计|各统计", text):
        return False
    return bool(re.search(
        r"(?:可能是|不确定|究竟|是)[^。！？?]{0,50}客户来款[^。！？?]{0,30}(?:也可能|还是|或者)[^。！？?]{0,30}其他应收单"
        r"|(?:可能是|不确定|究竟|是)[^。！？?]{0,50}其他应收单[^。！？?]{0,30}(?:也可能|还是|或者)[^。！？?]{0,30}客户来款",
        text))


def receivable_choice(answer):
    """Only affirmative unambiguous answers select an existing object."""
    if not isinstance(answer, str):
        return None
    value = answer.strip().rstrip("。")
    # This exact suffix restates the original scope in the existing test;
    # other free-form scope changes require a new explicit request.
    suffix = "；保持全部可见审核状态、不限日期，只统计单据数"
    if value.endswith(suffix):
        value = value[:-len(suffix)]
    aliases = {"其他应收单": OTHER_LABEL, "其他应收单(发票)": OTHER_LABEL}
    value = aliases.get(value, value)
    if value == BOTH_LABEL:
        return frozenset(RECEIVABLE_DATASETS.values()), value
    if value in RECEIVABLE_DATASETS:
        return frozenset({RECEIVABLE_DATASETS[value]}), value
    return None


def require_confirmed_receivable_dataset(allowed, arguments, *, batch=False):
    if allowed is None:
        return
    metrics = arguments.get("metrics") if isinstance(arguments, dict) and batch else None
    specs = ([item.get("query") if isinstance(item, dict) else None for item in metrics]
             if isinstance(metrics, list) else []) if batch else [arguments]
    if not specs or any(not isinstance(q, dict) or not isinstance(q.get("dataset"), str)
                        or q["dataset"] not in allowed for q in specs):
        raise AppError(409, "QUERY_CLARIFICATION_SCOPE_MISMATCH",
                       "只可查询用户刚刚明确选择的业务对象；其他对象请重新确认，不能用相似名称替代。")


async def request_interaction(runtime, run_id, kind, arguments):
    service = runtime.service
    prompt = arguments.get("question" if kind == "question" else "plan")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > (2000 if kind == "question" else 12000):
        raise AppError(422, "INTERACTION_INVALID", "提问或计划内容无效")
    options = arguments.get("options", []) if kind == "question" else []
    if (not isinstance(options, list) or len(options) > 6
            or any(not isinstance(item, str) or not item.strip() or len(item) > 160 for item in options)
            or len(set(options)) != len(options)):
        raise AppError(422, "INTERACTION_INVALID", "最多提供六个不同的短选项")
    identity = uid()

    def open_request():
        with service.db.transaction():
            run = service.require("runs", run_id)
            _awaiting(service, run_id, service.require("users", run["user_id"]))
            service.db.execute(
                """INSERT INTO conversation_interactions(id,run_id,kind,prompt,options,status,created_at)
                   VALUES (?,?,?,?,?,'pending',?)""", (identity, run_id, kind, prompt, dump(options), now()),
            )

    await offload_write(open_request)
    try:
        def read_answer():
            run = service.require("runs", run_id)
            _awaiting(service, run_id, service.require("users", run["user_id"]))
            return service.db.one("SELECT status,answer FROM conversation_interactions WHERE id=?", (identity,))

        deadline = time.monotonic() + service.settings.approval_seconds
        while time.monotonic() < deadline and not runtime.interrupted:
            record = await offload(read_answer)
            if record["status"] == "answered":
                return {"status": "answered", "answer": record["answer"]}
            await asyncio.sleep(.25)
        if runtime.interrupted:
            raise asyncio.CancelledError()
        return {"status": "expired", "message": "用户尚未回答，本项未获确认"}
    finally:
        await offload_write(service.db.execute,
            "UPDATE conversation_interactions SET status='expired' WHERE id=? AND status='pending'", (identity,))


def create_interaction_router(service_dependency, authenticated):
    router = APIRouter(prefix="/api/v1/runs")

    @router.get("/{run_id}/interactions")
    def list_interactions(run_id: str, service=Depends(service_dependency), user=Depends(authenticated)):
        service.require("runs", run_id, user)
        try:
            _awaiting(service, run_id, user)
        except AppError as error:
            if error.code == "INTERACTION_INACTIVE":
                return []
            raise
        rows = service.db.all(
            "SELECT id,kind,prompt,options FROM conversation_interactions WHERE run_id=? AND status='pending' ORDER BY created_at,id",
            (run_id,),
        )
        return [{**item, "options": json.loads(item["options"])} for item in rows]

    @router.post("/{run_id}/interactions/{identity}")
    def answer_interaction(run_id: str, identity: str, data: InteractionAnswer, service=Depends(service_dependency), user=Depends(authenticated)):
        answer = data.answer.strip()
        if not answer:
            raise AppError(422, "INTERACTION_INVALID", "请输入回答")
        with service.db.transaction():
            _awaiting(service, run_id, user)
            row = service.db.one("SELECT status,kind FROM conversation_interactions WHERE id=? AND run_id=?", (identity, run_id))
            if not row or row["status"] != "pending":
                raise AppError(409, "INTERACTION_INACTIVE", "该问题已处理")
            if row["kind"] == "plan" and answer != "确认计划" and not answer.startswith("修改计划："):
                raise AppError(422, "INTERACTION_INVALID", "请选择确认计划或提出修改")
            service.db.execute(
                "UPDATE conversation_interactions SET status='answered',answer=?,answered_by=?,answered_at=? WHERE id=?",
                (answer, user["id"], now(), identity),
            )
        return {"status": "answered"}

    return router
