"""Count an approved, complete key projection after an explicit aggregate refusal."""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
import re

from .business_results import project_business_result
from .dataset_description import exact_dataset_description
from .security import AppError


NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
DATASET = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
MAX_PAGES = 256
MAX_PAGE_SIZE = 1000


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def integer(v, lo, hi):
    return type(v) is int and lo <= v <= hi


def valid_name(value):
    return isinstance(value, str) and NAME.fullmatch(value) and value not in {"constructor", "prototype", "__proto__"}


def wants_nonblank_purchase_order_ids(text):
    if not isinstance(text, str) or len(text) > 4000 or "采购订单" not in text:
        return False
    compact = re.sub(r"\s+", "", text)
    return bool(re.search(r"(?:没有|没|无|空|缺少)(?:采购)?订单号(?:的)?(?:不算|不计|不统计|排除)"
                          r"|(?:排除|不计|不算|不统计)(?:没有|没|无|空|缺少)(?:采购)?订单号", compact))


def count_plan(query, *, exclude_blank_order_ids=False):
    if not isinstance(query, dict) or set(query) - {"dataset", "select", "filters", "group_by", "order_by", "page", "rows", "include_total"}:
        return None
    dataset, selectors = query.get("dataset"), query.get("select")
    if not isinstance(dataset, str) or not DATASET.fullmatch(dataset):
        return None
    if any(query.get(name, []) != [] for name in ("group_by", "order_by")):
        return None
    if not integer(query.get("page", 1), 1, 1) or not integer(query.get("rows", 1), 1, MAX_PAGE_SIZE):
        return None
    if "include_total" in query and type(query["include_total"]) is not bool:
        return None
    if not isinstance(selectors, list) or not 1 <= len(selectors) <= 8 or not isinstance(query.get("filters", []), list):
        return None
    aliases, fields = set(), set()
    for item in selectors:
        if not isinstance(item, dict) or set(item) != {"field", "aggregate", "alias"}:
            return None
        name, op, alias = item["field"], item["aggregate"], item["alias"]
        if op not in ("count", "count_distinct") or not valid_name(alias) or alias in aliases:
            return None
        if name == "*":
            if op != "count":
                return None
        elif valid_name(name):
            fields.add(name)
        else:
            return None
        aliases.add(alias)
    if len(fields) > 1:
        # One narrow list projection must satisfy every requested measure.
        return None
    key = fields.pop() if fields else None
    return Plan(dataset, key, encoded(query.get("filters", [])), tuple(selectors),
                exclude_blank_keys=(exclude_blank_order_ids and dataset == "erp_pur_bill" and key == "Order_No"))


@dataclass
class Plan:
    dataset: str
    key: str | None
    filters: str
    selectors: tuple
    exclude_blank_keys: bool = False
    explicit_full_list: bool = False
    pages: int = 0
    size: int = 0
    row_count: int = 0
    nonnull: int = 0
    distinct: int = 0
    total: int | None = None
    last: tuple | None = None
    schema: tuple | None = None
    first_receipt: str = ""
    ask_total: bool | None = True
    page_shape: str = ""
    page_calls: tuple = ()

    def arguments(self, page, rows):
        result = {"dataset": self.dataset, "select": [{"field": self.key}],
                "filters": json.loads(self.filters), "order_by": [{"field": self.key, "direction": "asc"}],
                "page": page, "rows": rows}
        if self.ask_total is not None:
            result["include_total"] = self.ask_total
        return result

    def matches(self, query):
        if not isinstance(query, dict) or query.get("dataset") != self.dataset:
            return False
        if not integer(query.get("page"), 1, MAX_PAGES) or not integer(query.get("rows"), 1, MAX_PAGE_SIZE):
            return False
        expected = self.arguments(query["page"], query["rows"])
        # Omitted filters means no filters; total is advisory and may be omitted.
        actual = {**query, "filters": query.get("filters", [])}
        if "include_total" in actual:
            if type(actual["include_total"]) is not bool:
                return False
            expected["include_total"] = actual["include_total"]
        else:
            expected.pop("include_total", None)
        return encoded(actual) == encoded(expected)

    def advance(self, query, result, event_id):
        require(query["page"] == self.pages + 1 and (not self.pages or query["rows"] == self.size))
        shape = sha256(encoded({k: v for k, v in query.items() if k != "page"}).encode()).hexdigest()
        require(not self.pages or shape == self.page_shape)
        require(isinstance(result, dict) and result.get("isError", False) is False
                and result.get("is_error", False) is False)
        payload = result.get("structuredContent")
        require(isinstance(payload, dict) and set(payload) <= {"dataset", "columns", "data", "page", "rows", "has_more", "total"})
        require(payload.get("dataset") == self.dataset and type(payload.get("has_more")) is bool)
        require(integer(payload.get("page"), 1, MAX_PAGES) and payload["page"] == query["page"])
        require(integer(payload.get("rows"), 1, MAX_PAGE_SIZE) and payload["rows"] == query["rows"])
        columns = payload.get("columns")
        require(isinstance(columns, list) and len(columns) == 1 and isinstance(columns[0], dict))
        column = columns[0]
        require(set(column) == {"name", "label", "type"} and column["name"] == self.key and
                isinstance(column["label"], str) and isinstance(column["type"], str) and bool(column["type"]))
        schema = (column["name"], column["label"], column["type"])
        require(not self.pages or self.schema == schema)
        values = payload.get("data")
        require(isinstance(values, list) and len(values) <= query["rows"])
        more, total = payload["has_more"], payload.get("total")
        require("total" not in payload or integer(total, 0, 2**53-1))
        require(query.get("include_total") is not False or "total" not in payload)
        require(not self.pages or total == self.total)
        require(not more or (len(values) == query["rows"] and query["page"] < MAX_PAGES))
        require(not self.pages or bool(values))
        observed_rows = self.row_count + len(values)
        require(total is None or (observed_rows < total if more else observed_rows == total))
        keys = []
        for row in values:
            require(isinstance(row, list) and len(row) == 1)
            v = row[0]
            if v is None:
                keys.append((0, ""))
            elif isinstance(v, str) and len(v) <= 2000:
                keys.append((1, v))
            elif integer(v, -(2**53-1), 2**53-1):
                keys.append((2, v))
            else:
                raise UnverifiedPage
        require(len({k[0] for k in keys if k[0]}) <= 1)
        # A repeated boundary value may represent another row. Require the
        # new page to advance beyond the previous maximum: a replay, or a
        # constant page indistinguishable from one, cannot prove progress.
        def eligible(key):
            return bool(key[0] and not (self.exclude_blank_keys and key[0] == 1 and not key[1].strip()))
        shared_distinct = 0
        if more or self.pages:
            require(all(a <= b for a, b in zip(keys, keys[1:])))
            if self.last is not None:
                require(keys and self.last <= keys[0] and self.last < keys[-1])
                require(self.last[0] == 0 or keys[0][0] == self.last[0])
                if self.last == keys[0] and eligible(self.last):
                    shared_distinct = 1
        nonnull = [key for key in keys if eligible(key)]
        return replace(self, pages=query["page"], size=query["rows"], row_count=observed_rows,
                       nonnull=self.nonnull + len(nonnull), distinct=self.distinct + len(set(nonnull)) - shared_distinct,
                       total=total, schema=schema, last=keys[-1] if keys else None, ask_total=query.get("include_total"),
                       first_receipt=self.first_receipt or event_id, page_shape=shape,
                       page_calls=(*self.page_calls, event_id)), more


class UnverifiedPage(ValueError):
    pass


def require(condition):
    if not condition:
        raise UnverifiedPage


class PagedCounts:
    """One in-flight fallback per connection; owned by the current Harness run."""

    def __init__(self):
        self.plans = {}
        self.pending = {}
        self.sortable = {}
        self.exclude_blank_order_ids = False
        self.explicit_full_order_list = False

    def reset(self):
        self.plans.clear()
        self.pending.clear()
        self.sortable.clear()
        self.exclude_blank_order_ids = False
        self.explicit_full_order_list = False

    def cancel(self, binding):
        self.plans.pop(binding, None)
        self.pending.pop(binding, None)

    def cancel_connection(self, run, connection):
        for binding in set(self.plans) | set(self.pending):
            if binding[0] == run and binding[2] == connection:
                self.cancel(binding)

    def refused(self, binding, args, event_id, validate=None):
        self.cancel(binding)
        plan = count_plan(args, exclude_blank_order_ids=self.exclude_blank_order_ids)
        if plan is None:
            return None
        plan.first_receipt = event_id
        if validate and plan.key is not None:
            try:
                validate(plan.arguments(1, 200))
            except AppError:
                plan.ask_total = None
                try:
                    validate(plan.arguments(1, 200))
                except AppError:
                    return None
        self.plans[binding] = plan
        if plan.key is None:
            fields = self.sortable.get((binding, plan.dataset), ())
            if not fields:
                return ("后台拒绝该行数聚合。先在同一连接只读查询字段定义 "
                        + encoded({"code": plan.dataset}) +
                        "，仅使用定义允许选择和排序、且符合原问题的数据字段；没有合适字段时不报告总数。")
            return self.field_hint(plan, fields)
        return ("后台拒绝该聚合。如需核对，可以在当前业务授权内用同一数据集、相同筛选，"
                "按以下普通 query 读取已确认的字段。每页独立授权，宿主在完整读取后核算，"
                "收到终页回执前不能给出总数。下一页参数：" + encoded(plan.arguments(1, 200)))

    @staticmethod
    def field_hint(plan, fields):
        return ("本次行数统计可在原审批流程中使用单列列表。只选原问题所需的一个已公开字段，"
                "按同字段升序，保留原筛选，从第1页开始。可选择并排序的字段：" + encoded(fields))

    def remember(self, binding, args, result):
        item = exact_dataset_description(args, result)
        if item is None or item.get("query_available") is not True:
            return None
        fields = tuple(f["name"] for f in item["fields"] if isinstance(f, dict) and
                       valid_name(f.get("name")) and f.get("select") is True and f.get("sort") is True)
        if len(self.sortable) < 32 and 0 < len(fields) <= 128:
            self.sortable[binding, args["code"]] = fields
            plan = self.plans.get(binding)
            if plan and plan.key is None and plan.dataset == args["code"]:
                return self.field_hint(plan, fields)

    def observe(self, binding, query, result, event_id):
        """Stage a page; do not make it available until its completion was audited."""
        if binding in self.pending and self.pending[binding][0].matches(query):
            self.cancel(binding)
            return ("分页请求同时完成，顺序无法核实，未得到可信计数。", {}, None)
        plan = self.plans.get(binding)
        if (plan is None and self.explicit_full_order_list
                and isinstance(query, dict) and query.get("dataset") == "erp_pur_bill"
                and query.get("page") == 1 and query.get("select") == [{"field": "Order_No"}]
                and query.get("order_by") == [{"field": "Order_No", "direction": "asc"}]
                and query.get("filters", []) == []):
            direct = count_plan({
                "dataset": "erp_pur_bill", "filters": query.get("filters", []),
                "select": [{"field": "*", "aggregate": "count", "alias": "rows_read"},
                           {"field": "Order_No", "aggregate": "count_distinct", "alias": "order_no_distinct_count"}]},
                exclude_blank_order_ids=self.exclude_blank_order_ids)
            if direct and direct.matches(query):
                plan = replace(direct, explicit_full_list=True, ask_total=query.get("include_total"))
                self.plans[binding] = plan
        if plan is not None and plan.key is None:
            select = query.get("select")
            if not isinstance(select, list) or len(select) != 1 or not isinstance(select[0], dict):
                return None
            chosen = select[0].get("field")
            if chosen not in self.sortable.get((binding, plan.dataset), ()):
                return None
            plan = replace(plan, key=chosen)
        if plan is None or not plan.matches(query):
            return None
        self.plans.pop(binding)
        try:
            next_plan, more = plan.advance(query, result, event_id)
        except UnverifiedPage:
            return ("分页或字段回执不符合原取数口径，未得到可信计数。", {}, None)
        if more:
            self.pending[binding] = (plan, next_plan)
            return ("本次只完成部分分页。沿用现有授权继续 query：" +
                    encoded(next_plan.arguments(next_plan.pages + 1, next_plan.size)), {}, next_plan)
        values = []
        for item in next_plan.selectors:
            n = next_plan.row_count if item["field"] == "*" else (
                next_plan.distinct if item["aggregate"] == "count_distinct" else next_plan.nonnull)
            values.append({**item, "value": n})
        scope = "本次同一连接、相同筛选的完整列表回执。字段计数排除 NULL；去重按返回值精确相等计算，保留空字符串。"
        if next_plan.exclude_blank_keys:
            scope = (f"本次共读取{next_plan.row_count}行；"
                     f"{next_plan.row_count-next_plan.nonnull}行订单号为空，不计入订单张数。"
                     "订单号按非空原值去重，排除NULL、空字符串和纯空白，读取行数仍包括这些行。")
        if next_plan.pages > 1:
            scope += "跨页结果反映本次遍历，ERP 未出具同一时点的快照。"
        receipt = {"kind": "host_count_from_list_pages", "dataset": plan.dataset, "field": plan.key,
                   "filter_sha256": sha256(plan.filters.encode()).hexdigest(), "pages": next_plan.pages,
                   "rows_observed": next_plan.row_count, "has_more": False, "counts": values,
                   "aggregate_failure_call": plan.first_receipt, "page_calls": list(next_plan.page_calls),
                   "page_shape_sha256": next_plan.page_shape, "snapshot_verified": False, "scope_verified": False}
        if next_plan.explicit_full_list:
            receipt.pop("aggregate_failure_call", None)
            receipt["execution_basis"] = "explicit_complete_list_request"
        if next_plan.exclude_blank_keys:
            receipt.update(blank_identifier_excluded=True,
                           blank_rows_observed=next_plan.row_count-next_plan.nonnull,
                           nonblank_rows_observed=next_plan.nonnull)
        card = project_business_result({"structuredContent": {"title": "本次列表核算结果",
                "columns": [{"key": it["alias"], "label": it["alias"], "type": "number"} for it in values],
                "rows": [{it["alias"]:it["value"] for it in values}], "warnings": [scope]}})
        meta = {"paged_count_receipt": receipt, "business_result": card}
        return ("已按全部成功分页核算：" + encoded(values) + "。" + scope, meta, None)

    def commit(self, binding, staged):
        if staged is not None and self.pending.get(binding, (None, None))[1] is staged:
            self.pending.pop(binding)
            self.plans[binding] = staged
