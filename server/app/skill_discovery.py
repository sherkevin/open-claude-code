"""On-demand reading of a versioned Skill explicitly opted in by its owner."""
import json

from .security import AppError
from .skills import assistant_skills

NAME = "read_bound_skill"
CANONICAL = f"mcp__workspace__{NAME}"
PAGE_CHARS = 3200


def catalog_for_run(service, assistant, user):
    if assistant.get("scope") != "private" or assistant.get("owner_id") != user["id"]:
        return []
    return [{"id": skill["id"], "name": skill["name"], "revision": skill["revision"],
             "description": skill["description"][:160]}
            for skill in assistant_skills(service, assistant, user)
            if skill["scope"] == "private" and skill["owner_id"] == user["id"]
            and CANONICAL in skill["required_tools"]]


def checked_skill(service, conversation, assistant, user, arguments):
    from .run_recovery import require_tool_execution

    error = AppError(403, "SKILL_UNAVAILABLE", "本次任务无法读取这个 Skill，请刷新后重试")
    if (service.policy.is_trial or conversation.get("runtime_type") != "harness"
            or conversation["archived"] or not conversation.get("active_run_id")
            or assistant["scope"] != "private" or assistant["owner_id"] != user["id"]):
        raise error
    run = service.require("runs", conversation["active_run_id"], user)
    if (run["status"] not in {"running", "awaiting_approval"} or run["conversation_id"] != conversation["id"]
            or run["user_id"] != user["id"]):
        raise error
    require_tool_execution(run)
    snapshot = json.loads(run.get("capability_snapshot") or "{}")
    skill_id = arguments.get("skill_id")
    pinned = next((s for s in snapshot.get("discoverable_skills", []) if s["id"] == skill_id), None)
    if not pinned or skill_id not in json.loads(assistant.get("skill_ids") or "[]"):
        raise error
    skill = service.require_resource("skills", skill_id, user)
    if (not skill["enabled"] or skill["revision"] != pinned["revision"] or skill["scope"] != "private"
            or skill["owner_id"] != user["id"] or CANONICAL not in json.loads(skill["required_tools"])):
        raise error
    return skill


def read_page(skill, arguments):
    resources = json.loads(skill["resources"])
    key = arguments.get("resource")
    if key is not None and (not isinstance(key, str) or key not in resources):
        raise AppError(422, "SKILL_RESOURCE_INVALID", "请使用此 Skill 列出的参考资料名")
    content = skill["instructions"] if key is None else resources[key]
    offset = arguments.get("offset", 0)
    if type(offset) is not int or not 0 <= offset <= len(content):
        raise AppError(422, "SKILL_OFFSET_INVALID", "请使用上一页返回的读取位置")
    end = min(offset + PAGE_CHARS, len(content))
    return {"name": skill["name"], "revision": skill["revision"], "resource": key,
            "resources": list(resources), "text": content[offset:end],
            "next_offset": end if end < len(content) else None}
