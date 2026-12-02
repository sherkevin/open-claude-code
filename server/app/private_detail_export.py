"""Host-side Excel export of a member's authorized, paged ERP detail query."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory, TemporaryFile
from uuid import uuid4

from . import skill_discovery
from .private_export_intent import requested_file
from .private_export_xlsx import row_xml, write_workbook
from .security import AppError, safe_name

SKILL = "lingxi-export-report"
NAME = "erp_report_export"
CANONICAL = "mcp__workspace__" + NAME
FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
MAX_ROWS, MAX_PAGES, PAGE_ROWS = 100000, 1000, 100
MAX_XML_BYTES = 100_000_000
DEFINITION = {
    "name": NAME,
    "description": "用户本轮明确要求导出全部明细为 Excel 时使用。按当前 ERP 身份在服务端翻页，把指定列写入本次对话的附件。先描述数据集，选择能唯一标识每行的稳定排序字段。普通查询或汇总请用原查询工具。",
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["title", "dataset", "select", "order_by"],
        "properties": {
            "title": {"type": "string"},
            "dataset": {"type": "string"},
            "select": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"field": {"type": "string"}},
                    "required": ["field"],
                },
            },
            "filters": {"type": "array", "items": {"type": "object"}},
            "order_by": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "field": {"type": "string"},
                        "direction": {"type": "string", "enum": ["asc", "desc"]},
                    },
                    "required": ["field", "direction"],
                },
            },
        },
    },
}


def require(condition, message):
    if not condition:
        raise AppError(422, "ERP_EXPORT_INCOMPLETE", message)


def field(value):
    return isinstance(value, str) and bool(FIELD.fullmatch(value))


def check_request(service, conversation, user):
    run = service.require("runs", conversation["active_run_id"], user)
    message = service.require("messages", run["message_id"])
    if (
        message["role"] != "user"
        or message["conversation_id"] != conversation["id"]
        or json.loads(run.get("execution_meta") or "{}").get("schedule_id")
        or not requested_file(message["text"])
    ):
        raise AppError(403, "ERP_EXPORT_REQUEST_REQUIRED", "请在当前对话中明确要求导出哪些明细")


def plan(value):
    require(
        isinstance(value, dict)
        and {"title", "dataset", "select", "order_by"} <= value.keys()
        and value.keys() <= {"title", "dataset", "select", "filters", "order_by"},
        "导出参数不完整",
    )
    title, dataset = value["title"], value["dataset"]
    require(
        isinstance(title, str)
        and 0 < len(title.strip()) <= 80
        and isinstance(dataset, str)
        and re.fullmatch(r"[A-Za-z0-9_.-]{1,50}", dataset),
        "请指定数据集和导出名称",
    )
    select, order = value["select"], value["order_by"]
    require(
        isinstance(select, list)
        and 0 < len(select) <= 128
        and all(type(s) is dict and set(s) == {"field"} and field(s["field"]) for s in select),
        "请选择要导出的明细列",
    )
    require(
        isinstance(order, list)
        and 0 < len(order) <= 16
        and all(
            type(s) is dict
            and set(s) == {"field", "direction"}
            and field(s["field"])
            and s["direction"] in ("asc", "desc")
            for s in order
        ),
        "请指定稳定且唯一的排序字段",
    )
    require(
        all(len({s["field"] for s in items}) == len(items) for items in (select, order)),
        "导出列或排序字段重复",
    )
    filters = value.get("filters", [])
    require(
        isinstance(filters, list)
        and len(filters) <= 64
        and len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode()) <= 32000,
        "导出条件超过范围",
    )
    return {
        "title": title.strip(),
        "dataset": dataset,
        "select": select,
        "order_by": order,
        "filters": filters,
    }


class DetailPages:
    def __init__(self, request, output, page_rows=PAGE_ROWS):
        self.request, self.output, self.size = request, output, page_rows
        self.selected = [s["field"] for s in request["select"]]
        self.keys = [s["field"] for s in request["order_by"]]
        self.fields = list(dict.fromkeys(self.selected + self.keys))
        self.headers = []
        self.widths = [10] * len(self.selected)
        self.seen = set()
        self.schema = self.total = None
        self.pages = self.count = self.written = 0
        self.complete = False

    def query(self):
        return {
            "dataset": self.request["dataset"],
            "filters": self.request["filters"],
            "order_by": self.request["order_by"],
            "select": [{"field": name} for name in self.fields],
            "page": self.pages + 1,
            "rows": self.size,
            "include_total": True,
        }

    def row(self, index, values):
        for cell in values:
            require(
                cell is None or type(cell) in (str, int, bool) or type(cell) is float and math.isfinite(cell),
                "字段内容无法无损保存到 Excel",
            )
            if isinstance(cell, str):
                require(
                    not re.search(r"[^\x09\x0A\x0D\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]", cell),
                    "字段中包含 Excel 不支持的字符",
                )
        if index <= 201:
            for i, value in enumerate(values):
                first_line = str(value if value is not None else "").split("\n", 1)[0]
                width = 2 + sum(2 if ord(ch) > 255 else 1 for ch in first_line)
                self.widths[i] = min(42, max(self.widths[i], width))
        data = row_xml(index, values, self.headers, self.selected).encode("utf-8")
        self.written += len(data)
        require(self.written <= MAX_XML_BYTES, "导出文件过大，请缩小范围")
        self.output.write(data)

    def capture(self, result):
        require(
            not self.complete
            and self.pages < MAX_PAGES
            and isinstance(result, Mapping)
            and not result.get("isError")
            and not result.get("is_error"),
            "未取得有效的 ERP 分页回执",
        )
        body = result.get("structuredContent")
        require(
            isinstance(body, dict)
            and body.get("dataset", self.request["dataset"]) == self.request["dataset"]
            and type(body.get("page")) is int
            and body["page"] == self.pages + 1
            and type(body.get("has_more")) is bool,
            "ERP 返回的数据集或页码与本次导出不一致",
        )
        total, columns, rows = body.get("total"), body.get("columns"), body.get("data")
        if "rows" in body:
            require(
                isinstance(rows, list) and type(body["rows"]) is int and body["rows"] in (len(rows), self.size),
                "ERP 回执的分页大小不一致",
            )
        require(
            type(total) is int and 0 <= total <= MAX_ROWS, "缺少可核对的总记录数，或超过十万行，请缩小范围"
        )
        require(
            isinstance(columns, list)
            and all(
                isinstance(c, dict) and field(c.get("name")) and isinstance(c.get("label", c["name"]), str)
                for c in columns
            ),
            "ERP 没有返回有效的列定义",
        )
        names = [c["name"] for c in columns]
        require(
            len(names) == len(set(names)) and set(names) == set(self.fields), "ERP 返回列与所选字段不一致"
        )
        require(
            self.pages == 0 or (self.total == total and columns == self.schema),
            "分页期间列定义或总数发生变化",
        )
        require(
            isinstance(rows, list)
            and len(rows) <= self.size
            and all(isinstance(r, list) and len(r) == len(names) for r in rows),
            "ERP 分页明细格式异常",
        )
        require(
            self.count + len(rows) <= total
            and (body["has_more"] == (self.count + len(rows) < total))
            and (not body["has_more"] or bool(rows)),
            "ERP 末页与总记录数不一致",
        )
        positions = [names.index(name) for name in self.selected]
        key_positions = [names.index(name) for name in self.keys]
        if not self.pages:
            self.schema, self.total = columns, total
            self.headers = [columns[i].get("label") or names[i] for i in positions]
            self.row(1, self.headers)
        for r in rows:
            key = [r[i] for i in key_positions]
            require(all(type(k) in (str, int, float) and k != "" for k in key), "排序字段缺少可靠的行标识")
            digest = sha256(
                json.dumps(key, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode()
            ).digest()
            require(digest not in self.seen, "跨页或页内出现重复行标识，请使用唯一排序或缩小范围")
            self.seen.add(digest)
            projected = [r[i] for i in positions]
            if self.request["dataset"].lower() == "mcpcustom" and "Province_Name" in self.selected:
                i = self.selected.index("Province_Name")
                if projected[i] is None or isinstance(projected[i], str) and not projected[i].strip():
                    projected[i] = "其他"
            self.count += 1
            self.row(self.count + 1, projected)
        self.pages += 1
        self.complete = not body["has_more"]
        receipt = {
            "dataset": self.request["dataset"],
            "page": self.pages,
            "returned_rows": len(rows),
            "total": total,
            "has_more": not self.complete,
        }
        return {
            "content": [{"type": "text", "text": json.dumps(receipt, ensure_ascii=False)}],
            "structuredContent": receipt,
        }


@dataclass(frozen=True)
class ExportBinding:
    skill_id: str
    source: object

    def check(self, runtime):
        service = runtime.service
        service.policy.require_tool(CANONICAL)
        service.policy.require_tool(self.source.canonical_name)
        conversation = service.require("conversations", runtime.conversation_id)
        user = service.require("users", conversation["user_id"])
        assistant = service.usable_assistant(conversation["assistant_id"], user)
        row = skill_discovery.checked_skill(
            service, conversation, assistant, user, {"skill_id": self.skill_id}
        )
        tools = json.loads(row["required_tools"])
        if (
            row["scope"] != "private"
            or row["owner_id"] != user["id"]
            or row["name"] != SKILL
            or not {CANONICAL, self.source.canonical_name} <= set(tools)
        ):
            raise AppError(403, "ERP_EXPORT_UNAVAILABLE", "当前用户没有这项导出权限")
        return self.source.current()["revision"]


def binding(runtime, business):
    cfg = runtime.config
    if (
        cfg.get("runtime_type") != "harness"
        or cfg.get("recovery_only")
        or cfg.get("subagent_child_id")
        or runtime.service.policy.is_trial
    ):
        return None
    skills = [
        s
        for s in (cfg.get("assistant_snapshot") or {}).get("discoverable_skills", [])
        if s.get("name") == SKILL
    ]
    if len(skills) != 1 or not runtime.service.policy.tool_allowed(CANONICAL) or NAME in business:
        return None
    try:
        skill = runtime.service.require_resource("skills", skills[0]["id"], cfg["user"])
        tools = json.loads(skill["required_tools"])
        sources = [v for v in business.values() if v.server_tool == "query" and v.canonical_name in tools]
        if (
            len(sources) != 1
            or not skill["enabled"]
            or skill["scope"] != "private"
            or skill["owner_id"] != cfg["user"]["id"]
            or skill["revision"] != skills[0]["revision"]
            or CANONICAL not in tools
            or not runtime.service.policy.tool_allowed(sources[0].canonical_name)
        ):
            return None
        return ExportBinding(skill["id"], sources[0])
    except AppError:
        return None


async def execute(request, staging, recheck, query_page, publish, *, max_file_bytes, page_rows=PAGE_ROWS):
    staging = Path(staging)
    staging.mkdir(mode=0o700, exist_ok=True)
    with TemporaryDirectory(dir=staging) as temporary:
        archive_path = Path(temporary) / "report.xlsx"

        async def write_pages():
            with TemporaryFile(dir=temporary) as rows_file:
                pages = DetailPages(request, rows_file, page_rows)
                while not pages.complete:
                    recheck()
                    before = pages.pages
                    await query_page(pages.query(), pages.capture)
                    require(pages.pages == before + 1, "这页查询没有取得已核验的回执")
                    recheck()
                if pages.count:
                    write_workbook(archive_path, rows_file, pages)
                return pages

        pages = await asyncio.wait_for(write_pages(), timeout=180)
        recheck()
        receipt = {"rows": pages.count, "pages": pages.pages, "total": pages.total}
        if not pages.count:
            return {**receipt, "status": "empty", "message": "当前条件没有可导出的明细。"}
        name = safe_name(request["title"]).removesuffix(".xlsx") + "-" + uuid4().hex[:12] + ".xlsx"
        size = archive_path.stat().st_size
        require(size <= max_file_bytes, "Excel 超出当前会话附件上限，请缩小范围")
        recheck()
        file_id = await publish(name, archive_path)
        require(isinstance(file_id, str) and file_id, "文件未能附到当前用户的消息中")
        return {
            **receipt,
            "file_id": file_id,
            "name": name,
            "format": "xlsx",
            "bytes": size,
            "status": "created",
        }
