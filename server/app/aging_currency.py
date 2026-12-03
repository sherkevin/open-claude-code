"""Host presentation for explicit receivable-aging requests and identical follow-ups."""

import json
import re

from .security import AppError
from .skill_discovery import NAME as READ_SKILL

DATASET = "fin_arm_account_aging"
DESCRIBE = {"code": DATASET}
AMOUNT_QUERY = {
    "dataset": DATASET,
    "select": [{"field": "Begin_Money", "aggregate": "sum", "alias": "receivable_amount"}],
    "filters": [{"field": "Currency_Code", "op": "eq", "value": "CNY"}],
    "include_total": True,
    "page": 1,
    "rows": 20,
}
MISSING_BASIS = (
    "本次字段定义没有证明剩余应收金额对应的币种，无法给出按原币分组或本币的合计。"
    "按客户或核算组织拆分也无法补足币种依据。请先核对币种字段与各金额列的对应关系，"
    "并确认适用账套。本币合计还需要明确的本币金额字段，或已核实的汇率与折算时点。"
)
NO_CURRENT_RECEIPT = "本次未取得可核验的单币种金额回执，无法报告金额合计。"
DENIED = "这次只允许核对指定应收账龄字段，或根据已核实口径和原审批读取请求中的单币种金额。"
INVALID_RECEIPT = "ERP 回执中缺少可核验的单币种金额，未采用本次返回。"
SCOPE_EVENT = "business.aging_currency_scope"
MISSING_BASIS_FOLLOWUP = (
    "按客户汇总仍无法补足应收账龄的币种依据，本轮无法给出金额合计。"
    "请先确认每笔剩余应收的币种，以及金额列的计价口径。"
)


NATURAL_METADATA_QUESTION = re.compile(
    r"(?:请问[，,]?\s*)?(?:现有|目前的?|当前的?)?应收账龄(?:分析)?"
    r"(?:能否|能不能|能|可以|是否可以)(?:按|按照)原币(?:币种)?(?:分组|汇总)"
    r"\s*(?:[，,]\s*)?(?:再|并)(?:给|给出|算|计算)(?:一个)?本币合计(?:吗)?[？?。]?"
)


def mode_for(text):
    if NATURAL_METADATA_QUESTION.fullmatch(text.strip()):
        return "natural_metadata"
    if DATASET not in text:
        return None
    if "本轮先看字段" in text and "原币" in text and "本币" in text:
        return "metadata"
    if "只汇总 CNY 单币种的剩余应收" in text:
        return "cny"
    return None


def is_customer_followup(text):
    return re.fullmatch(r"那\s*按客户汇总呢[？?]?", text.strip()) is not None


def followup_scope(db, run_id):
    # Recovery creates a new user message with the exact original text. Skip
    # only contiguous, terminal copies of this short question. A different
    # message, explicit context, or a non-chat run stops the lookup.
    prior = db.one("""SELECT previous.id,previous.status,previous.kind FROM runs current
        JOIN messages incoming ON incoming.id=current.message_id AND incoming.role='user'
            AND incoming.conversation_id=current.conversation_id
        JOIN runs previous ON previous.conversation_id=current.conversation_id
            AND previous.user_id=current.user_id AND previous.rowid<current.rowid
        LEFT JOIN messages earlier ON earlier.id=previous.message_id AND earlier.role='user'
            AND earlier.conversation_id=previous.conversation_id
        WHERE current.id=? AND incoming.file_ids='[]' AND incoming.skills='[]'
            AND NOT COALESCE(previous.kind='chat'
                AND previous.status IN ('succeeded','failed','cancelled','interrupted')
                AND earlier.text=incoming.text AND earlier.file_ids='[]' AND earlier.skills='[]', 0)
        ORDER BY previous.rowid DESC LIMIT 1""", (run_id,))
    if not prior or prior["kind"] != "chat" or prior["status"] != "succeeded":
        return None
    receipts = db.all("SELECT data FROM events WHERE run_id=? AND type=? ORDER BY id DESC LIMIT 2",
                      (prior["id"], SCOPE_EVENT))
    if len(receipts) != 1:
        return None
    try:
        proof = json.loads(receipts[0]["data"])
    except (TypeError, ValueError):
        return None
    if (not isinstance(proof, dict) or proof.get("dataset") != DATASET or proof.get("outcome") != "missing_basis"
            or not isinstance(proof.get("describe_tool"), str)
            or not re.fullmatch(r"mcp__c[0-9a-f]{32}__describe", proof["describe_tool"])
            or type(proof.get("connection_revision")) is not int):
        return None
    return proof


def is_aging_catalog(args):
    if not isinstance(args, dict) or set(args) - {"kind", "keyword", "rows", "page"}:
        return False
    rows = args.get("rows")
    page = args.get("page", 1)
    return (args.get("kind") == "dataset" and args.get("keyword") == "应收账龄"
            and type(page) is int and page == 1 and type(rows) is int and 1 <= rows <= 10)


def described(result):
    payload = result.get("structuredContent")
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        return None
    entries = [item for item in payload["items"] if isinstance(item, dict)
               and item.get("code") == DATASET and item.get("kind") == "dataset"]
    if len(entries) != 1 or not isinstance(entries[0].get("fields"), list):
        return None
    return entries[0]


def confirms_cny(item):
    if item.get("query_available") is not True:
        return False
    fields = item["fields"]
    currency = [field for field in fields if isinstance(field, dict) and field.get("name") == "Currency_Code"]
    amount = [field for field in fields if isinstance(field, dict) and field.get("name") == "Begin_Money"]
    return (len(currency) == len(amount) == 1 and currency[0].get("filter") is True
            and amount[0].get("select") is True and amount[0].get("currency_field") == "Currency_Code"
            and isinstance(amount[0].get("aggregates"), list) and "sum" in amount[0]["aggregates"])


def reported_amount(result):
    payload = result.get("structuredContent")
    if not isinstance(payload, dict) or payload.get("dataset") != DATASET:
        return None
    if set(payload) - {"dataset", "columns", "data", "page", "rows", "total", "has_more", "truncated"}:
        return None
    if (payload.get("has_more") is not False or payload.get("truncated", False) is not False
            or any(type(payload.get(key)) is not int or payload[key] != expected
                   for key, expected in {"page": 1, "rows": 20, "total": 1}.items())):
        return None
    columns, rows = payload.get("columns"), payload.get("data")
    if (not isinstance(columns, list) or len(columns) != 1 or not isinstance(columns[0], dict)
            or set(columns[0]) != {"name", "label", "type", "unit"}
            or columns[0].get("name") != "receivable_amount" or columns[0].get("type") != "decimal"
            or columns[0].get("unit") != "CNY"
            or not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], list) or len(rows[0]) != 1):
        return None
    cell = rows[0][0]
    if isinstance(cell, str) and re.fullmatch(r"-?(?:0|[1-9][0-9]{0,15})(?:\.[0-9]{1,8})?", cell):
        return cell
    return None


def route(tool):
    return tool.connection_id, tool.current()["revision"]


class AgingCurrency:
    def __init__(self, mode, run_id, *, previous=None, tools=()):
        self.mode = mode
        self.run_id = run_id
        self.metadata = None
        self.receipt = None
        self.previous = previous
        self.prior_tool = (next((tool for tool in tools if tool.canonical_name == previous["describe_tool"]), None)
                           if previous else None)

    def permits(self, name, tool, arguments):
        if tool is None:
            return name == READ_SKILL
        if self.previous is not None:
            return False
        try:
            binding = route(tool)
        except AppError:
            return False
        if tool.server_tool == "describe":
            permitted = arguments == DESCRIBE or (
                self.mode == "natural_metadata" and is_aging_catalog(arguments))
            return permitted and (self.metadata is None or self.metadata[1] == binding)
        return (self.mode == "cny" and tool.server_tool == "query" and arguments == AMOUNT_QUERY
                and self.metadata is not None and self.metadata[1] == binding and self.metadata[2])

    def record(self, tool, arguments, result):
        if tool is None or result.get("is_error") or result.get("isError"):
            return
        try:
            binding = route(tool)
        except AppError:
            return
        if tool.server_tool == "describe" and arguments == DESCRIBE:
            if item := described(result):
                self.metadata = (tool, binding, confirms_cny(item))
                self.receipt = None
        elif tool.server_tool == "query" and arguments == AMOUNT_QUERY:
            self.receipt = (tool, binding, reported_amount(result))

    def answer(self, check_tool):
        if self.previous is not None:
            if self.prior_tool is not None:
                try:
                    check_tool(self.prior_tool.canonical_name, DESCRIBE)
                    if route(self.prior_tool)[1] == self.previous["connection_revision"]:
                        return MISSING_BASIS_FOLLOWUP
                except AppError:
                    pass
            return "上一轮字段口径的来源授权目前无法复核，本轮无法给出金额合计。"
        if self.metadata is None:
            return "本轮未取得可核验的字段定义，无法报告金额合计。"
        describe_tool, binding, confirmed = self.metadata
        try:
            check_tool(describe_tool.canonical_name, DESCRIBE)
            if route(describe_tool) != binding:
                return "本轮字段定义的来源授权已变化，无法报告金额合计。"
            if not confirmed:
                return MISSING_BASIS
            if self.mode in {"metadata", "natural_metadata"}:
                return "本轮只核对了字段。字段定义给出了剩余应收金额的币种对应关系，未查询金额。"
            if self.receipt is not None:
                amount_tool, amount_binding, value = self.receipt
                check_tool(amount_tool.canonical_name, AMOUNT_QUERY)
                if value is not None and amount_binding == binding == route(amount_tool):
                    return f"本轮 ERP 回执中的剩余应收原币合计为 {value} CNY。已限定为 CNY，未做汇率换算。"
        except AppError:
            pass
        return NO_CURRENT_RECEIPT

    def scope_receipt(self, answer):
        if self.mode in {"metadata", "natural_metadata"} and self.metadata is not None and answer == MISSING_BASIS:
            describe_tool, (_, revision), _ = self.metadata
            return {"dataset": DATASET, "outcome": "missing_basis", "describe_tool": describe_tool.canonical_name,
                    "connection_revision": revision}
        return None
