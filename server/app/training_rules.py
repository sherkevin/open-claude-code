"""Explicit private chat preferences saved as versioned instruction-only Skills."""
import json
import re

from fastapi import APIRouter, Depends
from pydantic import Field

from .db import now
from .models import InputModel
from .security import AppError
from .skills import _save_skill_locked, skill_view

# Member selects the displayed text, never a model-proposed string or a query result.
RULES = {
    "comparison": ("多项数据比较", {
        "table": "比较多项数据时，优先使用带列名的表格。",
        "list": "比较多项数据时，按项目分别列点。",
    }),
    "missing": ("查询缺项", {
        "separate": "查询有缺项时，分别列出已查到和未查到的项目。",
        "inline": "查询有缺项时，在对应项目旁说明原因。",
    }),
    "units": ("数字与单位", {
        "each": "列出数量时，在每个数值旁标出已确认的单位。",
        "column": "用表格展示数量时，把已确认的单位单独列为一列。",
    }),
}
INTENT = re.compile(r"^(?:请(?:帮我)?)?(?:把(?:以下|下面|这条)?(?:偏好|要求)?(?:保存|记)(?:为|成)(?:私有|长期|个人)?规则|(?:保存|记)(?:为|成)(?:私有|长期|个人)?规则)(?:[：:，,。！!\s]|$)")


TAIL_INTENT = re.compile(r"[。；;！!\n]\s*(?:请(?:帮我)?)?(?:记成|保存为)(?:长期|个人)?规则[。！!]?\s*$")


MARKER = "preserve-training-as-skills"


def enabled_for(service, assistant, user):
    if assistant.get("scope") != "private" or assistant.get("owner_id") != user["id"]:
        return False
    return bool(service.db.one("SELECT 1 FROM skills s JOIN json_each(?) b ON b.value=s.id "
                               "WHERE s.name=? AND s.owner_id=? AND s.scope='private' AND s.enabled=1 "
                               "AND s.deleted=0 AND json_array_length(s.required_tools)=0 LIMIT 1",
                               (assistant["skill_ids"], MARKER, user["id"])))


def requested(text):
    text = text.strip()
    return bool(INTENT.match(text) or TAIL_INTENT.search(text))


def review_reply(service, run, message):
    if not requested(message["text"]):
        return None
    user = service.require("users", run["user_id"])
    try:
        context(service, user, run["conversation_id"], message["id"])
    except AppError as exc:
        if exc.status in (403, 422):
            return None
        raise
    return "请点击你这条消息下方的“保存为个人规则”，选择适用场景和规则，再确认保存。"


class TrainingCommit(InputModel):
    topic: str = Field(max_length=40)
    choice: str = Field(max_length=40)
    confirmed: bool = Field(strict=True)
    expected_revision: int = Field(ge=0, strict=True)
    expected_assistant_revision: int = Field(ge=1, strict=True)


def context(service, user, cid, mid):
    conv = service.require("conversations", cid, user)
    assistant = service.usable_assistant(conv["assistant_id"], user)
    if (service.policy.is_trial or conv["user_id"] != user["id"] or conv["runtime_type"] != "harness"
            or conv["archived"] or not enabled_for(service, assistant, user)):
        raise AppError(403, "TRAINING_SCOPE", "只能为自己的私有助手保存规则")
    message = service.db.one("SELECT m.text FROM messages m JOIN runs r ON r.id=m.run_id "
                             "AND r.conversation_id=m.conversation_id AND r.user_id=? AND r.message_id=m.id "
                             "WHERE m.id=? AND m.conversation_id=? AND m.role='user'", (user["id"], mid, cid))
    if not message or not requested(message["text"]):
        raise AppError(422, "TRAINING_INTENT_MISSING", "请在本人消息开头写“记成规则：”")
    return assistant


def previous(service, assistant_id, user, topic):
    origin = service.db.one("SELECT * FROM private_chat_rules WHERE assistant_id=? AND topic=? "
                            "ORDER BY rowid DESC LIMIT 1", (assistant_id, topic))
    if not origin:
        return None, None
    row = service.db.one("SELECT * FROM skills WHERE id=?", (origin["skill_id"],))
    if not row or row["owner_id"] != user["id"] or row["scope"] != "private":
        raise AppError(409, "TRAINING_RULE_CHANGED", "这条规则的归属已变化，请在技能管理中检查")
    return origin, row


def preview(service, user, cid, mid):
    assistant = context(service, user, cid, mid)
    topics = []
    for key, (label, options) in RULES.items():
        origin, row = previous(service, assistant["id"], user, key)
        topics.append({"id": key, "label": label, "choices": options,
                       "revision": row["revision"] if row else 0,
                       "approved_at": origin["approved_at"] if origin else None,
                       "current": origin["choice"] if row and row["enabled"] and not row["deleted"]
                       and origin["skill_revision"] == row["revision"] else None})
    return {"assistant_name": assistant["name"], "assistant_revision": assistant["revision"], "topics": topics}


def save(service, user, cid, mid, body):
    if not body.confirmed or body.topic not in RULES or body.choice not in RULES[body.topic][1]:
        raise AppError(422, "TRAINING_CONFIRMATION", "请选择并确认要保存的规则")
    label, choices = RULES[body.topic]
    rule = choices[body.choice]
    with service.db.transaction():
        assistant = context(service, user, cid, mid)
        origin, row = previous(service, assistant["id"], user, body.topic)
        bound = json.loads(assistant["skill_ids"])
        if (origin and origin["message_id"] == mid and origin["choice"] == body.choice and row["enabled"]
                and not row["deleted"] and origin["skill_revision"] == row["revision"] and row["id"] in bound):
            return {"id": row["id"], "revision": row["revision"], "rule": rule}
        if assistant["revision"] != body.expected_assistant_revision or (row["revision"] if row else 0) != body.expected_revision:
            raise AppError(409, "TRAINING_RULE_CONFLICT", "助手或规则刚刚有更新，请重新查看并确认")
        if row and row["deleted"]:
            bound = [item for item in bound if item != row["id"]]
            row = None  # The member confirmed creating a fresh rule after deletion.
        if not row and any(other["name"] == "个人规则 · " + label for other in service.db.all(
                "SELECT s.name FROM assistants a, json_each(a.skill_ids) b JOIN skills s ON s.id=b.value "
                "WHERE a.id=? AND s.deleted=0", (assistant["id"],))):
            raise AppError(409, "TRAINING_RULE_CHANGED", "助手已有同名技能，请先在技能管理中明确处理")
        approved = None
        if row:
            version = service.db.one("SELECT snapshot FROM skill_versions WHERE skill_id=? AND revision=?",
                                     (row["id"], origin["skill_revision"]))
            approved = json.loads(version["snapshot"]) if version else None
        if row and (not approved or row["name"] != approved["name"] or row["description"] != approved["description"]
                    or json.loads(row["required_tools"]) or json.loads(row["resources"])
                    or row["instructions"] != choices[origin["choice"]]):
            raise AppError(409, "TRAINING_RULE_CHANGED", "该技能已在技能管理中修改或删除，请在那里检查后再保存")
        result = _save_skill_locked(service, {"name": "个人规则 · " + label,
            "description": "适用于" + assistant["name"][:120] + "的" + label + "答复。",
            "instructions": rule, "scope": "private", "enabled": True, "required_tools": [], "resources": {},
            **({"expected_revision": row["revision"]} if row else {})}, user, row["id"] if row else None)
        if result["id"] not in bound:
            service.save_assistant({"skill_ids": [*bound, result["id"]], "expected_revision": assistant["revision"]},
                                   assistant["id"], user=user)
        service.db.execute("INSERT INTO private_chat_rules(assistant_id,topic,skill_id,skill_revision,choice,source_conversation_id,message_id,approved_at) "
                           "VALUES(?,?,?,?,?,?,?,?)", (assistant["id"], body.topic, result["id"], result["revision"],
                                                       body.choice, cid, mid, now()))
    return {"id": result["id"], "revision": result["revision"], "rule": rule}


def defaults(service, assistant, user, selected):
    """Only the owner's approved, current, still-bound revisions enter a new chat's prompt."""
    if assistant.get("scope") != "private" or assistant.get("owner_id") != user["id"]:
        return selected
    ids = set(json.loads(assistant["skill_ids"])) - {s["id"] for s in selected}
    if not ids or not enabled_for(service, assistant, user):
        return selected
    rows = service.db.all("SELECT s.*, r.topic, r.choice FROM private_chat_rules r JOIN skills s ON "
                          "s.id=r.skill_id AND s.revision=r.skill_revision WHERE r.assistant_id=? "
                          "AND s.owner_id=? AND s.scope='private' AND s.deleted=0 AND s.enabled=1 ORDER BY r.topic",
                          (assistant["id"], user["id"]))
    extra = [skill_view(row, user) for row in rows if row["id"] in ids and not json.loads(row["required_tools"])
             and not json.loads(row["resources"]) and row["instructions"] == RULES.get(row["topic"], ("", {}))[1].get(row["choice"])]
    return [*selected, *extra]


def router(service_dependency, authenticated):
    routes = APIRouter(prefix="/api/v1/conversations/{cid}/messages/{mid}/training-rule")
    @routes.get("")
    def get(cid: str, mid: str, user=Depends(authenticated), service=Depends(service_dependency)):
        return preview(service, user, cid, mid)
    @routes.post("")
    def commit(cid: str, mid: str, body: TrainingCommit, user=Depends(authenticated), service=Depends(service_dependency)):
        return save(service, user, cid, mid, body)
    return routes
