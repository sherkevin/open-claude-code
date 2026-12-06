"""Local receipts for independent scalar queries made by an opted-in private Skill."""

import hashlib
import json
import math
from decimal import Decimal, InvalidOperation
import re
from dataclasses import dataclass, field, replace

from .huawi_aggregate_receipt import query_receipt_digest
from .security import AppError, public_tool_arguments

SKILL = "huawi-metric-batch"
NAME = "metric_batch_receipt"
CANONICAL = f"mcp__workspace__{NAME}"
MAX_METRICS = 16
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
AGGREGATES = {"count", "count_distinct", "sum", "avg", "min", "max"}


def selected(skills, user_id):
    return [s for s in skills if s.get("name") == SKILL and s.get("scope") == "private"
            and CANONICAL in s.get("required_tools", [])
            and user_id and s.get("owner_id") == user_id and s.get("enabled") is True]


def with_assistant_default(service, assistant, user, explicit):
    """Use the sole explicitly bound marker on the owner's own private assistant."""
    if assistant.get("scope") != "private" or assistant.get("owner_id") != user["id"]:
        return explicit
    if selected(explicit, user["id"]) or not json.loads(assistant.get("skill_ids") or "[]"):
        return explicit
    from .skills import assistant_skills
    matches = selected(assistant_skills(service, assistant, user), user["id"])
    return [*explicit, matches[0]] if len(matches) == 1 else explicit


def require_selected(service, conversation, user, assistant):
    if conversation.get("runtime_type") != "harness" or conversation["archived"] or not conversation.get("active_run_id"):
        raise AppError(403, "METRIC_BATCH_UNAVAILABLE", "指标结算需要当前授权的 Harness 任务")
    run = service.require("runs", conversation["active_run_id"], user)
    if run["status"] in ("running", "awaiting_approval"):
        ids = json.loads(assistant["skill_ids"])
        for snap in selected(json.loads(run.get("skill_snapshots") or "[]"), user["id"]):
            row = service.require_resource("skills", snap["id"], user)
            if (row["id"] in ids and row["enabled"] and row["scope"] == "private"
                    and row["owner_id"] == user["id"] and row["name"] == SKILL
                    and row["revision"] == snap["revision"]):
                return
    raise AppError(403, "METRIC_BATCH_UNAVAILABLE", "本轮没有选择有效的本人私有指标 Skill")


def definition(query_names):
    return {"name": NAME, "description": (
        '仅当问题确实需要多个彼此独立的单值聚合时才使用指标批次：先用 begin 冻结指标和各自的一笔 query。'
        '不接受分组查询和明细（包括 group_by、多个选择列或明细行）；同一数据集的分类计数、构成或图表，'
        '应先核对已发布字段和分组能力，再直接调用 query 做合法分组，只有确有必要且可核对时才另取总数。'
        '自动加载本 Skill 不表示所有问题都要套用批次，也不强制覆盖其他已授权能力。'
        '读取结束后，只需传 {"operation":"settle"} 结算本轮实际返回的数值；'
        'complete 为 false 时不得把部分结果或未知范围说成全量。此工具不向 ERP 发请求。'),
            "input_schema": {"type": "object", "additionalProperties": False, "required": ["operation"],
                "properties": {"operation": {"type": "string", "enum": ["begin", "settle"]},
                               "query_tool": {"type": "string", "enum": sorted(query_names)},
                               "metrics": {"type": "array", "description": (
                                   f"申报 1 至 {MAX_METRICS} 个彼此独立的单值指标；每项只能有一个聚合列，"
                                   "不接受 group_by 分组查询或明细"),
                                   "items": {"type": "object", "additionalProperties": False,
                                       "required": ["label", "query"], "properties": {
                                           "label": {"type": "string"},
                                           "query": {"type": "object", "description": (
                                               "一个独立单值聚合查询；不要传 group_by、多个 select 列或明细行")}}}}}}}


def invalid():
    return AppError(422, "METRIC_BATCH_INVALID",
                    "指标清单或查询参数不符合单值聚合约定：只接受彼此独立的单值聚合，"
                    "不接受分组查询或明细行；请直接调用 query 进行合法分组")


def canonical_query(query):
    return json.dumps(query, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def scalar_digest(run_id, call_id, query, value, precision):
    return hashlib.sha256(canonical_query([run_id, call_id, query, value, precision]).encode()).hexdigest()


def bounded_arguments(args):
    try:
        if isinstance(args, dict) and len(canonical_query(args).encode()) <= 55_000:
            return args
    except (ValueError, TypeError, RecursionError):
        pass
    raise invalid()


def identifier(value):
    return isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None


def declared_query(query):
    if isinstance(query, dict) and "group_by" in query:
        raise AppError(422, "METRIC_BATCH_INVALID",
                       "指标批次不接受分组查询；分类计数、构成或图表请直接调用 query 使用 group_by")
    if not isinstance(query, dict) or set(query) - {"dataset", "select", "filters", "include_total", "page", "rows"}:
        raise invalid()
    values = query.get("select")
    if not identifier(query.get("dataset")) or not isinstance(values, list) or len(values) != 1:
        raise invalid()
    item = values[0]
    if not isinstance(item, dict) or set(item) != {"field", "aggregate", "alias"}:
        raise invalid()
    if (not identifier(item["alias"]) or not isinstance(item["aggregate"], str) or item["aggregate"] not in AGGREGATES
            or not (identifier(item["field"]) or (item["field"] == "*" and item["aggregate"] == "count"))):
        raise invalid()
    if (type(query.get("page", 1)) is not int or query.get("page", 1) != 1
            or type(query.get("rows", 20)) is not int or not 1 <= query.get("rows", 20) <= 1000
            or type(query.get("include_total", False)) is not bool or not isinstance(query.get("filters", []), list)):
        raise invalid()
    filters = query.get("filters", [])
    if len(filters) > 24 or any(not isinstance(f, dict) or set(f) - {"field", "op", "value"}
                                or not identifier(f.get("field")) or not identifier(f.get("op"))
                                for f in filters):
        raise invalid()
    return canonical_query(query)


def reported_scalar(query, result):
    """Bind the declared alias to one structured cell from this successful call."""
    if (not isinstance(result, dict) or "structured_content" in result
            or any(result.get(k, False) is not False for k in ("isError", "is_error"))):
        return None
    value = result.get("structuredContent")
    if (not isinstance(value, dict) or set(value) - {"dataset", "columns", "data", "page", "rows", "total", "has_more", "truncated"}
            or value.get("dataset") != query["dataset"] or value.get("has_more") is not False
            or value.get("truncated", False) is not False or type(value.get("page")) is not int or value["page"] != 1
            or type(value.get("rows")) is not int or not 1 <= value["rows"] <= 1000
            or ("rows" in query and query["rows"] != value["rows"])
            or ("total" in value and (type(value["total"]) is not int or value["total"] != 1))):
        return None
    select = query["select"][0]
    columns, rows = value.get("columns"), value.get("data")
    if (not isinstance(columns, list) or len(columns) != 1 or not isinstance(columns[0], dict)
            or set(columns[0]) != {"name", "label", "type"} or columns[0]["name"] != select["alias"]
            or not isinstance(columns[0]["label"], str) or not isinstance(columns[0]["type"], str)
            or not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], list) or len(rows[0]) != 1):
        return None
    cell = rows[0][0]
    dtype = columns[0]["type"].lower()
    if dtype not in {"integer", "int", "long", "bigint", "number", "decimal", "numeric", "float", "double"}:
        return None
    if select["aggregate"] in {"count", "count_distinct"}:
        return cell if type(cell) is int and 0 <= cell <= 2**53 - 1 else None
    if type(cell) is int and abs(cell) <= 2**53 - 1:
        return cell
    if type(cell) is float and math.isfinite(cell):
        return repr(cell)
    if type(cell) is str and len(cell) <= 80 and re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", cell):
        return cell
    return None


class NumberLiteral(str):
    """JSON numeric token from an upstream text block before SDK-body normalization."""


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


@dataclass
class Metric:
    label: str
    query: dict
    state: str = "not_called"
    event: str | None = None
    value: int | str | None = None
    decimal_text: str | None = None
    precision: str | None = None
    conflicting_decimal: bool = False
    approval_denied: bool = False

    def observe_raw_scalar(self, body):
        # Only one number is retained. The actual SDK structured cell remains mandatory.
        if self.state != "pending" or reported_scalar(self.query, body) is None:
            return
        structured = body["structuredContent"]
        cell = structured["data"][0][0]
        if type(cell) is not float:
            return
        shape = {k: v for k, v in structured.items() if k != "data"}
        for block in body.get("content", []):
            if not isinstance(block, dict) or block.get("type") != "text":
                continue
            text = block.get("text")
            if not isinstance(text, str) or len(text) > 12_000:
                continue
            try:
                mirror = json.loads(text.removeprefix("structuredContent:").strip(),
                                    parse_float=NumberLiteral, object_pairs_hook=unique_object)
            except (ValueError, RecursionError):
                continue
            if not isinstance(mirror, dict):
                continue
            try:
                if canonical_query({k: v for k, v in mirror.items() if k != "data"}) != canonical_query(shape):
                    continue
            except (ValueError, TypeError, RecursionError):
                continue
            data = mirror.get("data")
            if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], list) or len(data[0]) != 1:
                self.conflicting_decimal = True
                continue
            raw = data[0][0]
            if type(raw) is int and raw == cell:
                continue
            try:
                agrees = type(raw) is NumberLiteral and len(raw) <= 80 and Decimal(raw) == Decimal(repr(cell))
            except InvalidOperation:
                agrees = False
            if not agrees or (self.decimal_text is not None and self.decimal_text != raw):
                self.conflicting_decimal = True
                continue
            self.decimal_text = str(raw)


@dataclass
class MetricBatch:
    run_id: str = ""
    source: str = ""
    source_revision: int | None = None
    metrics: dict[str, Metric] = field(default_factory=dict)

    def start(self, run_id, args, tools):
        if (set(args) != {"operation", "query_tool", "metrics"} or not isinstance(args["query_tool"], str)
                or args["query_tool"] not in tools or tools[args["query_tool"]].server_tool != "query"
                or not isinstance(args["metrics"], list) or not 1 <= len(args["metrics"]) <= MAX_METRICS):
            raise invalid()
        if self.run_id == run_id:
            raise AppError(409, "METRIC_BATCH_ALREADY_STARTED", "本轮指标清单已冻结")
        # A shortened audit view cannot prove which filters the batch used.
        if public_tool_arguments(CANONICAL, args) != args:
            raise AppError(422, "METRIC_BATCH_ARGUMENTS_TRUNCATED",
                           "筛选条件超出汇总核验范围。请保留全部原始条件逐项查询，不要截短、拆分累加或重复提交汇总。")
        metrics, labels = {}, set()
        for item in args["metrics"]:
            if not isinstance(item, dict) or set(item) != {"label", "query"}:
                raise invalid()
            label = item["label"]
            if not isinstance(label, str) or not label.strip() or len(label) > 80 or any(ord(c) < 32 for c in label):
                raise invalid()
            try:
                signature = declared_query(item["query"])
                signature_bytes = signature.encode("utf-8")
            except (ValueError, TypeError, RecursionError, UnicodeError):
                raise invalid() from None
            if signature in metrics or label in labels or len(signature_bytes) > 4096:
                raise invalid()
            labels.add(label)
            metrics[signature] = Metric(label, json.loads(signature))
        source_revision = tools[args["query_tool"]].current()["revision"]
        self.run_id, self.source, self.source_revision = run_id, args["query_tool"], source_revision
        self.metrics = metrics

    def planned_count_arguments(self, run_id, source, query):
        """Restore an explicitly declined total before approval and dispatch.

        Some clients omit false-valued optional switches. Use only the exact
        frozen count on this source and run. Never infer a provider default or
        reconcile different filters after the request has already been sent.
        """
        if run_id != self.run_id or source != self.source or not isinstance(query, dict) or "include_total" in query:
            return query
        try:
            if canonical_query(query) in self.metrics:
                return query
            explicit = {**query, "include_total": False}
            metric = self.metrics.get(canonical_query(explicit))
        except (ValueError, TypeError, RecursionError):
            return query
        if metric is None or metric.query["select"][0]["aggregate"] not in {"count", "count_distinct"}:
            return query
        return explicit

    def register_call(self, run_id, source, query, event):
        if run_id != self.run_id or source != self.source:
            return None
        try:
            metric = self.metrics.get(canonical_query(query))
        except (ValueError, TypeError, RecursionError):
            return None
        if metric is None:
            return None
        if metric.state != "not_called":
            metric.state, metric.value, metric.event = "multiple_calls", None, None
            return None
        metric.state, metric.event = "pending", event
        return metric

    def finish_call(self, metric, success, result, *, approval_denied=False):
        if metric is None or metric.state != "pending":
            return
        metric.value = reported_scalar(metric.query, result) if success and not metric.conflicting_decimal else None
        if metric.value is not None:
            cell = result["structuredContent"]["data"][0][0]
            if type(cell) is float:
                metric.precision = "sdk_decoded_number"
                if metric.decimal_text is not None:
                    metric.value, metric.precision = metric.decimal_text, "upstream_text_decimal_literal"
            elif type(cell) is str:
                metric.precision = "structured_numeric_string"
            else:
                metric.precision = "structured_integer"
        if not success:
            metric.state = "failed"
            metric.approval_denied = approval_denied
        elif metric.value is None:
            metric.state = "unverified"
        else:
            metric.state = "returned"

    def scalar_proof(self, metric, result, facts):
        # The batch and the count projector accept different result shapes.
        # Bind values lacking a count receipt to the independent query event.
        observed = replace(metric)
        self.finish_call(observed, True, result)
        if observed.state == "unverified":
            return {"metric_scalar_unverified": True}
        if observed.state != "returned" or "count_receipt" in facts:
            return {}
        return {"metric_scalar_sha256": scalar_digest(
            self.run_id, observed.event, observed.query, observed.value, observed.precision)}

    def completion_metadata(self, operation, receipt):
        metadata = {"metric_batch_receipt": receipt}
        if operation != "settle":
            return metadata
        from .business_results import project_business_result
        reasons = {
            "not_called": "尚未发起该项查询",
            "pending": "查询尚未完成",
            "failed": "查询未成功，未取得数值",
            "multiple_calls": "同一指标有多次调用，无法唯一绑定",
            "unverified": "返回内容未能核对为该指标的唯一数值",
        }
        denied = {item.label for item in self.metrics.values() if item.approval_denied}
        rows = []
        for item in receipt["metrics"]:
            returned = item["status"] == "returned"
            note = reasons.get(item["status"])
            if item["status"] == "failed" and item["label"] in denied:
                note = "本次查询未获批准"
            if item.get("value_precision") == "sdk_decoded_number":
                note = "按接口解码数值显示，原始小数位数未提供"
            rows.append({"metric": item["label"], "status": "已取得" if returned else "未取齐",
                         "value": str(item["value"]) if returned else None, "note": note})
        acquired = sum(row["status"] == "已取得" for row in rows)
        table = {"title": "本次指标", "complete": receipt["complete"], "total_rows": len(rows),
                 "summary": f"本次查询取得 {acquired}/{len(rows)} 项指标。",
                 "columns": [{"key": key, "label": label, "type": "string"} for key, label in
                             (("metric", "指标"), ("status", "状态"), ("value", "数值"), ("note", "说明"))],
                 "rows": rows}
        projection = project_business_result({"structuredContent": table})
        if projection is not None:
            metadata["business_result"] = projection
        return metadata

    def validate_settlement(self, run_id, args):
        if (args.get("operation") != "settle" or run_id != self.run_id or not self.metrics
                or set(args) - {"operation", "query_tool", "metrics"}
                or ("query_tool" in args and args["query_tool"] != self.source)):
            raise invalid()
        if "metrics" not in args:
            return
        items = args["metrics"]
        if not isinstance(items, list) or len(items) != len(self.metrics):
            raise invalid()
        # Compare lossless JSON by label and full query. An optional echo can
        # reorder metrics or object keys without changing the frozen display order.
        expected = {canonical_query({"label": metric.label, "query": metric.query})
                    for metric in self.metrics.values()}
        try:
            actual = {canonical_query(item) for item in items}
        except (ValueError, TypeError, RecursionError):
            raise invalid() from None
        if actual != expected:
            raise invalid()

    def execute(self, run_id, args, tools):
        if not isinstance(args, dict):
            raise invalid()
        if args.get("operation") == "begin":
            self.start(run_id, args, tools)
        else:
            self.validate_settlement(run_id, args)
        current_tool = tools.get(self.source)
        if current_tool is None or current_tool.current()["revision"] != self.source_revision:
            raise AppError(409, "METRIC_BATCH_SOURCE_CHANGED", "本轮数据源授权或版本已变化，不能合并原回执")
        entries = []
        for metric in self.metrics.values():
            selector = metric.query["select"][0]
            item = {"label": metric.label, "status": metric.state, "dataset": metric.query["dataset"],
                    "field": selector["field"], "aggregate": selector["aggregate"], "alias": selector["alias"],
                    "filter_count": len(metric.query.get("filters", [])),
                    "query_sha256": query_receipt_digest(metric.query)}
            if metric.event:
                item["tool_call_id"] = metric.event
            if metric.state == "returned":
                item["value"] = metric.value
                item["value_precision"] = metric.precision
            entries.append(item)
        receipt = {"schema": "kaiwu-metric-batch/v1", "complete": all(m["status"] == "returned" for m in entries),
                   "query_tool": self.source, "connection_revision": self.source_revision, "metrics": entries, "erp_scope_verified": False}
        return {"structuredContent": receipt, "content": [{"type": "text", "text": json.dumps(receipt, ensure_ascii=False)}]}
