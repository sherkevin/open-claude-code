"""A fixed, two-measure view of the ordinary authorized ERP query tool."""
from __future__ import annotations

import json
from dataclasses import dataclass

from . import skill_discovery
from .mcp_tools import external_tool_name
from .private_metric_batch import reported_scalar
from .security import AppError

SKILL = "xiaoguanbao-sys-option-query"
CANONICAL = "mcp__workspace__lingxi_button_visibility"
ALIAS = external_tool_name(CANONICAL)


def fixed_query(arguments):
    if not isinstance(arguments, dict) or set(arguments) != {"measure"} or arguments["measure"] not in ("registered", "shown"):
        raise AppError(422, "DISPLAY_OPTION_MEASURE_INVALID", "请选择核对按钮登记或显示条件")
    filters = [
        {"field": "Mod_ID", "op": "eq", "value": "Dea"},
        {"field": "Option_ID", "op": "eq", "value": "HwLingxiShow"},
    ]
    if arguments["measure"] == "shown":
        filters.append({"field": "Option_Value", "op": "eq", "value": "1"})
    return {"dataset": "fin_sys_parameter", "filters": filters,
            "select": [{"field": "*", "aggregate": "count", "alias": "matched_count"}], "page": 1, "rows": 1}


def count_result(query, result):
    value = reported_scalar(query, result)
    if type(value) is not int:
        raise AppError(422, "DISPLAY_OPTION_RESULT_INVALID", "未取得可核验的单项计数，本次无法确认按钮设置")
    public = {"dataset": "fin_sys_parameter", "columns": [{"name": "matched_count", "label": "符合条件的记录数", "type": "integer"}],
              "data": [[value]], "page": 1, "rows": 1, "total": 1, "has_more": False}
    return {"structuredContent": public, "content": [{"type": "text", "text": json.dumps(public, ensure_ascii=False)}]}


@dataclass(frozen=True)
class ButtonLookup:
    skill_id: str
    source: object

    def check(self, runtime):
        service = runtime.service
        service.policy.require_tool(CANONICAL)
        service.policy.require_tool(self.source.canonical_name)
        conversation = service.require("conversations", runtime.conversation_id)
        user = service.require("users", conversation["user_id"])
        assistant = service.usable_assistant(conversation["assistant_id"], user)
        row = skill_discovery.checked_skill(service, conversation, assistant, user, {"skill_id": self.skill_id})
        tools = json.loads(row["required_tools"])
        if row["name"] != SKILL or CANONICAL not in tools or self.source.canonical_name not in tools:
            raise AppError(403, "DISPLAY_OPTION_UNAVAILABLE", "当前助手没有这项已绑定的开关查询")

    def definition(self):
        return {"name": ALIAS,
                "description": "华微灵犀网页右上角 AI 按钮专用查询。分别核查 registered（开关登记数）和 shown（值为显示条件的登记数），结果来自当前绑定 ERP 查询的 matched_count 列。",
                "input_schema": {"type": "object", "additionalProperties": False, "required": ["measure"],
                                 "properties": {"measure": {"type": "string", "enum": ["registered", "shown"]}}}}


def binding(runtime, business_tools):
    cfg, service = runtime.config, runtime.service
    if (cfg.get("runtime_type") != "harness" or cfg.get("recovery_only") or cfg.get("subagent_child_id")
            or service.policy.is_trial or not service.policy.tool_allowed(CANONICAL)):
        return None
    items = [s for s in (cfg.get("assistant_snapshot") or {}).get("discoverable_skills", []) if s.get("name") == SKILL]
    if len(items) != 1 or ALIAS in business_tools:
        return None
    user = cfg.get("user") or {}
    if not user.get("id"):
        return None
    try:
        skill = service.require_resource("skills", items[0]["id"], user)
    except AppError:
        return None
    required = json.loads(skill["required_tools"])
    if (not skill["enabled"] or skill["scope"] != "private" or skill["owner_id"] != user["id"]
            or skill["revision"] != items[0]["revision"] or skill["name"] != SKILL or CANONICAL not in required):
        return None
    sources = [name for name in required if name.startswith("mcp__c") and name.endswith("__query")]
    if len(sources) != 1:
        return None
    eligible = [tool for tool in business_tools.values() if tool.server_tool == "query" and
                tool.canonical_name == sources[0] and service.policy.tool_allowed(tool.canonical_name)]
    return ButtonLookup(skill["id"], eligible[0]) if len(eligible) == 1 else None
