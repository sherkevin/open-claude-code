"""One-time member reminders. Delivery is a durable private mailbox row, never a model turn."""
import base64
import re
import secrets
from uuid import UUID
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import AwareDatetime, Field

from .conversation_schedules import ScheduleCreate, prepare_schedule
from .db import now, uid
from .models import InputModel
from .security import AppError

MARKER = "xiaoguanbao-reminder-messages"

# Caller supplies an assistant alias a and a live user alias u. Only private, bound,
# enabled instruction Skills participate; a matching name on another account is insufficient.
ELIGIBLE = """u.enabled=1 AND a.owner_id=u.id AND a.scope='private'
    AND a.enabled=1 AND a.deleted=0 AND EXISTS (
        SELECT 1 FROM skills k JOIN json_each(a.skill_ids) b ON k.id=b.value
        WHERE k.name=? AND k.owner_id=u.id AND k.scope='private'
        AND k.enabled=1 AND k.deleted=0 AND json_array_length(k.required_tools)=0)"""
FROM_PLAN = """FROM private_reminder_plans p
    JOIN conversations c ON c.id=p.conversation_id AND c.user_id=p.owner_id AND c.assistant_id=p.assistant_id
    JOIN assistants a ON a.id=p.assistant_id JOIN users u ON u.id=p.owner_id
    LEFT JOIN private_reminder_messages m ON m.plan_id=p.id"""
VISIBLE = "c.archived=0 AND c.runtime_type='harness' AND " + ELIGIBLE
FIELDS = """p.reminder_code,coalesce(m.body,p.text) AS text,p.status,p.scheduled_at,p.created_at,
    m.title,m.delivered_at,m.read_at,p.conversation_id"""

class ReminderCreate(InputModel):
    text: str = Field(min_length=1, max_length=2000)
    scheduled_at: AwareDatetime
    request_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


def eligible(service, user, cid=None):
    if service.policy.is_trial:
        return False
    if cid is None:
        row = service.db.one("SELECT 1 FROM assistants a JOIN users u ON u.id=a.owner_id "
                             "WHERE u.id=? AND " + ELIGIBLE + " LIMIT 1", (user["id"], MARKER))
    else:
        service.require("conversations", cid, user)
        row = service.db.one("SELECT 1 FROM conversations c JOIN users u ON u.id=c.user_id "
                             "JOIN assistants a ON a.id=c.assistant_id WHERE c.id=? AND u.id=? AND "
                             + VISIBLE, (cid, user["id"], MARKER))
    return bool(row)


def require_scope(service, user, cid):
    if not eligible(service, user, cid):
        raise AppError(403, "REMINDER_DISABLED", "这个助手尚未开通个人站内提醒")


def private_row(service, user, identity):
    # Some internal Kaiwu IDs were copied as hyphenated UUIDs. Always scope that
    # lookup to this account; foreign platform IDs are never resolved.
    try:
        legacy_id = UUID(identity).hex
    except ValueError:
        legacy_id = ""
    row = service.db.one("SELECT p.id," + FIELDS + " " + FROM_PLAN + " WHERE p.owner_id=? AND "
                         "(p.reminder_code=upper(?) OR p.id=?) AND " + VISIBLE,
                         (user["id"], identity, legacy_id, MARKER))
    if not row:
        raise AppError(404, "REMINDER_NOT_FOUND", "未找到可使用的个人提醒")
    return row


def public(row):
    return {k: v for k, v in row.items() if k != "id"}


def create(service, user, cid, body):
    text = body.text.strip()
    if not text:
        raise AppError(422, "REMINDER_EMPTY", "请输入提醒的文字")
    stamp = body.scheduled_at.astimezone(timezone.utc).isoformat()
    def replay():
        old = service.db.one("SELECT id,conversation_id,text,scheduled_at FROM private_reminder_plans "
                             "WHERE owner_id=? AND request_id=?", (user["id"], body.request_id))
        if not old:
            return None
        if (old["conversation_id"], old["text"], old["scheduled_at"]) != (cid, text, stamp):
            raise AppError(409, "REMINDER_REQUEST_CONFLICT", "该确认已经用于另一条提醒，请检查我的提醒")
        return public(private_row(service, user, old["id"]))

    require_scope(service, user, cid)
    prior = replay()
    if prior:
        return prior
    # Reuse existing timing, nonempty-text and prompt-safety validation. Never put
    # this plan in the generic conversation FIFO (including after software rollback).
    prepare_schedule(service, user, cid, ScheduleCreate(text=text, scheduled_at=body.scheduled_at))
    with service.db.transaction():
        require_scope(service, user, cid)
        prior = replay()
        if prior:
            return prior
        if body.scheduled_at <= datetime.now(timezone.utc):
            raise AppError(409, "REMINDER_DUE", "请确认未来的提醒时间")
        n = service.db.one("SELECT count(*) AS n FROM private_reminder_plans "
                           "WHERE owner_id=? AND status='scheduled'", (user["id"],))["n"]
        if n >= 20:
            raise AppError(409, "REMINDER_LIMIT", "最多可以设置 20 条待送达的个人提醒")
        cid_row = service.require("conversations", cid, user)
        identity = uid()
        # A DB unique constraint and serialized write transaction guard the short code.
        while True:
            suffix = base64.b32encode(secrets.token_bytes(5)).decode()
            code = "TX-" + suffix[:4] + "-" + suffix[4:]
            if not service.db.one("SELECT 1 FROM private_reminder_plans WHERE reminder_code=?", (code,)):
                break
        service.db.execute("""INSERT INTO private_reminder_plans
            (id,reminder_code,owner_id,assistant_id,conversation_id,request_id,text,scheduled_at,status,created_at)
            VALUES(?,?,?,?,?,?,?,?,'scheduled',?)""",
            (identity,code,user["id"],cid_row["assistant_id"],cid,body.request_id,text,stamp,now()))
        return public(private_row(service, user, code))


def deliver_due(service):
    if service.policy.is_trial:
        return
    db = service.db
    candidates = db.all("SELECT id FROM private_reminder_plans WHERE status='scheduled' AND scheduled_at<=? "
                        "ORDER BY scheduled_at,id LIMIT 50", (now(),))
    for candidate in candidates:
        with db.transaction():
            row = db.one("SELECT * FROM private_reminder_plans WHERE id=? AND status='scheduled' AND scheduled_at<=?",
                         (candidate["id"], now()))
            if not row:
                continue
            visible = db.one("SELECT p.id " + FROM_PLAN + " WHERE p.id=? AND " + VISIBLE, (row["id"], MARKER))
            if not visible:
                db.execute("UPDATE private_reminder_plans SET status='failed' WHERE id=?", (row["id"],))
                continue
            db.execute("INSERT INTO private_reminder_messages(plan_id,title,body,delivered_at) VALUES(?,?,?,?)",
                       (row["id"], "站内提醒 " + row["reminder_code"], row["text"], now()))
            db.execute("UPDATE private_reminder_plans SET status='delivered' WHERE id=?", (row["id"],))


def list_items(service, user, view, q, unread_only, limit, offset):
    where = ["p.owner_id=?", VISIBLE]
    params = [user["id"], MARKER]
    if view == "messages":
        where.append("m.plan_id IS NOT NULL AND p.status='delivered'")
        if unread_only:
            where.append("m.read_at IS NULL")
    if q.strip():
        needle = q.strip().lower()
        where.append("(instr(lower(p.reminder_code),?) OR instr(lower(coalesce(m.body,p.text)),?) OR instr(lower(coalesce(m.title,'')),?))")
        params.extend((needle,needle,needle))
    order = "m.delivered_at" if view == "messages" else "p.created_at"
    rows = service.db.all("SELECT " + FIELDS + " " + FROM_PLAN + " WHERE " + " AND ".join(where)
                          + " ORDER BY " + order + " DESC,p.id DESC LIMIT ? OFFSET ?", (*params,limit+1,offset))
    return {"items":rows[:limit],"next_offset":offset+limit if len(rows)>limit else None}


def change(service, user, identity, action):
    with service.db.transaction():
        row = private_row(service, user, identity)
        if action == "cancel":
            if row["status"] not in {"scheduled","cancelled"}:
                raise AppError(409, "REMINDER_FINISHED", "提醒已经结束，请查看站内消息")
            service.db.execute("UPDATE private_reminder_plans SET status='cancelled' WHERE id=?", (row["id"],))
        else:
            if not row["delivered_at"]:
                raise AppError(409, "REMINDER_NOT_DELIVERED", "提醒尚未送达")
            service.db.execute("UPDATE private_reminder_messages SET read_at=coalesce(read_at,?) WHERE plan_id=?",
                               (now(),row["id"]))
        return public(private_row(service, user, identity))


# Literal commands only open the member's own form. A due-time snapshot or a model
# generated answer is never inferred or re-executed by this adapter.
CODE = re.compile(r"(?<![A-Za-z0-9])TX-[A-Z2-7]{4}-[A-Z2-7]{4}(?![A-Za-z0-9])", re.I)
CREATE_INTENT = re.compile(r"^(?:请|麻烦)?(?:帮我)?(?:提醒我|(?:设(?:置)?|建(?:立)?|创(?:建)?|添加)(?:一[条个次])?(?:定时|站内|一次性|个人)?提醒|(?:今天|明[天早晚]|后天|下周|周[一二三四五六日天]|星期[一二三四五六日天]|[0-9零一二两三四五六七八九十]+(?:分钟|小时|点|天))[^。！？\n]{0,18}提醒我)")
FIND_INTENT = re.compile(r"^(?:请|麻烦)?(?:帮我)?(?:查(?:找|询|看)?|找|搜索|打开)(?:一下)?(?:我的)?(?:提醒|站内消息)")
CANCEL_INTENT = re.compile(r"^(?:请|麻烦)?(?:帮我)?(?:撤销|取消)(?:一下)?(?:我的)?(?:提醒|站内提醒|TX-)", re.I)
PERIODIC = re.compile(r"每(?:天|日|周|星期|月|年|个工作日)|定期|周期")


def chat_intent(text):
    text = text.strip()
    if PERIODIC.search(text) or len(text) > 2000:
        return None
    if CANCEL_INTENT.match(text):
        return "cancel"
    if FIND_INTENT.match(text):
        return "find"
    if CREATE_INTENT.match(text):
        return "create"
    return None


def chat_reply(service, run, text, intent):
    user = service.require("users",run["user_id"])
    if not eligible(service,user,run["conversation_id"]):
        return None
    if intent == "create":
        return "请点聊天标题栏的“提醒我”，确认提醒时间和要显示的文字。确认后会得到提醒编号；到时可在“任务与提醒”里的“我的提醒”中查看站内消息。"
    found = CODE.search(text)
    if not found:
        return "请到“任务与提醒”里的“我的提醒”，按编号或关键词查找。待送达的提醒可在计划中取消；查已读消息时请关闭“只看未读”。"
    try:
        row = private_row(service,user,found.group(0))
    except AppError as exc:
        if exc.status != 404:
            raise
        return "在你当前有权限查看的个人提醒里没有找到这个编号。请在“任务与提醒”里的“我的提醒”中核对。"
    code = row["reminder_code"]
    if row["status"] == "delivered" and row["delivered_at"] and row["title"]:
        return f"提醒 {code} 已送达。请在“任务与提醒”里的“我的提醒”中按编号搜索站内消息。若已读，请关闭“只看未读”。"
    if row["status"] == "scheduled":
        if intent == "cancel":
            return f"提醒 {code} 仍在待送达计划中。请到“任务与提醒”里的“我的提醒”按这个编号找到计划，并确认取消。"
        return f"提醒 {code} 已建立，尚未送达。目前可以在“我的提醒”中查计划。"
    if row["status"] == "cancelled":
        return f"提醒 {code} 已取消。"
    return f"提醒 {code} 没有送达，请到“我的提醒”查看计划状态并核对助手的使用权限。"


def create_reminder_router(svc, authenticated):
    router = APIRouter(prefix="/api/v1")

    @router.get("/reminders/capability")
    def member_capability(service=Depends(svc), user=Depends(authenticated)):
        return {"enabled":eligible(service,user)}

    @router.get("/conversations/{cid}/reminders/capability")
    def chat_capability(cid:str, service=Depends(svc), user=Depends(authenticated)):
        return {"enabled":eligible(service,user,cid)}

    @router.post("/conversations/{cid}/reminders", status_code=201)
    def add_reminder(cid:str, body:ReminderCreate, service=Depends(svc), user=Depends(authenticated)):
        return create(service,user,cid,body)

    @router.get("/reminders")
    def reminders(response:Response, view:Literal["plans","messages"]="plans",
                  q:str=Query("",max_length=200), unread_only:bool=False, limit:int=Query(50,ge=1,le=100),
                  offset:int=Query(0,ge=0,le=100000), service=Depends(svc), user=Depends(authenticated)):
        response.headers["Cache-Control"]="no-store"
        return list_items(service,user,view,q,unread_only,limit,offset)

    @router.post("/reminders/{identity}/cancel")
    def cancel(identity:str,service=Depends(svc),user=Depends(authenticated)):
        return change(service,user,identity,"cancel")

    @router.post("/reminders/{identity}/read")
    def read(identity:str,service=Depends(svc),user=Depends(authenticated)):
        return change(service,user,identity,"read")

    return router
