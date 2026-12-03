"""Correct explicit absence claims that contradict the same run's settlement."""
import re

from .evidence import MARKER as EVIDENCE_MARKER
from .private_metric_batch import CANONICAL, NAME


ZERO = r"(?:0(?:\.0+)?|零)[ \t]*(?:条|张|笔|项|个|台)?"
ABSENCE = r"(?:没有(?:任何)?(?:记录|数据)|无(?:任何)?(?:记录|数据)|不存在(?:任何)?(?:记录|数据))"
COUNT = r"(?:记录数|条数|数量|计数|总数)"
SOURCE_SUFFIX = rf"(?:[ \t]*{EVIDENCE_MARKER.pattern})*"
VALUE = re.compile(rf"[*`]*(?:{ZERO}|{ABSENCE})[*`]*(?P<sources>{SOURCE_SUFFIX})\Z")
METRIC_HEADERS = {"指标", "项目", "业务指标"}
NUMBER_HEADERS = {"数值", "数量", "条数", "记录数", "计数结果"}


HISTORICAL = r"历史|往期|上(?:周|月|年|期|次|季度)|此前|之前|先前|去年|已关账|示例|样例|假设|例如"
HISTORY_MARKER = re.compile(HISTORICAL)
HISTORY_SOURCE = re.compile(rf"(?:来自|取自|引用|参考|沿用|依据|对照)[^。！？]{{0,12}}(?:{HISTORICAL})")
CURRENT = re.compile(r"^[ \t]*(?:[-+*] +)?(?:本轮|本次|当前|这次)")
CURRENT_QUERY = re.compile(r"(?:本轮|本次|当前|这次)[ \t]*(?:查询|检索|筛选|统计|核对)")
FENCE = re.compile(r"^[ \t]*(~{3,}|[`]{3,})")
HEADING = re.compile(r"^[ \t]*#{1,6}[ \t]+")


def _latest_unavailable_rows(events, run_id):
    scoped = [event for event in events if event["run_id"] == run_id]
    settlements = [event for event in scoped
                   if event["type"] == "tool.started"
                   and event["data"].get("tool_name") == CANONICAL
                   and not event["data"].get("subagent_child_id")
                   and event["data"].get("arguments", {}).get("operation") == "settle"]
    if not settlements:
        return {}
    start = settlements[-1]
    call = start["data"].get("tool_call_id")
    if not isinstance(call, str) or not call:
        return {}
    chain = [event for event in scoped
             if event["data"].get("tool_name") == CANONICAL and event["data"].get("tool_call_id") == call
             and event["type"] in {"tool.started", "tool.dispatched", "tool.completed", "tool.discarded"}]
    if ([event["type"] for event in chain] != ["tool.started", "tool.dispatched", "tool.completed"]
            or chain[0]["id"] != start["id"] or not chain[0]["id"] < chain[1]["id"] < chain[2]["id"]
            or any(event["data"].get("subagent_child_id") for event in chain)):
        return {}
    # A final callback can discard the result with the wire name and a
    # different ID. In that case do not infer a successful handoff or fall
    # back to a previous settlement.
    if any(event["type"] == "tool.discarded" and event["id"] > start["id"]
           and event["data"].get("tool_name") == NAME and not event["data"].get("subagent_child_id")
           for event in scoped):
        return {}
    data = chain[2]["data"]
    receipt = data.get("metric_batch_receipt")
    if (data.get("success") is not True or not isinstance(receipt, dict)
            or receipt.get("schema") != "kaiwu-metric-batch/v1" or receipt.get("complete") is not False):
        return {}
    rows = (data.get("business_result") or {}).get("rows") or []
    return {row["metric"]: row["note"] for row in rows
            if isinstance(row.get("metric"), str) and row.get("status") == "未取齐"
            and row.get("value") is None and isinstance(row.get("note"), str)}


def _mentions_history(text):
    # A current query can filter on a past reporting period. A separately
    # attributed historic receipt still belongs to that past comparison.
    return bool(HISTORY_MARKER.search(text) and (HISTORY_SOURCE.search(text) or not CURRENT_QUERY.search(text)))


def _correct_prose(text, unavailable):
    for label, note in unavailable.items():
        exact = re.escape(label)
        marker = r"(?P<marker>[ \t]*(?:(?:[-+*]|[0-9]+[.、)])[ \t]+)?(?:(?:本轮|本次|当前|这次)[ \t]*)?)"
        bold = r"(?:\*\*|`)?"
        declared_zero = rf"(?:的)?{COUNT}[ \t]*(?:为|是|[:：])?[ \t]*{ZERO}"
        claim = rf"(?:{ABSENCE}|(?:为[ \t]*|是[ \t]*)?{ZERO}|{declared_zero})"
        # Restrict the repair to an explicit statement starting with the
        # complete metric label. Questions, hypotheses and historic statements
        # are not classified from nearby occurrences of a label and a number.
        pattern = (rf"(?m)(?:^|(?<=[。！？])){marker}{bold}{exact}{bold}[ \t]*(?:[:：][ \t]*)?(?:本次[ \t]*)?{claim}"
                   rf"(?:[，,；;][ \t]*{declared_zero})?{bold}(?={SOURCE_SUFFIX}[ \t]*(?:[，,。！？；;!?\n]|$))")
        def replace(match):
            suffix = re.split(r"[。！？\n]", match.string[match.end():], maxsplit=1)[0]
            if _mentions_history(suffix):
                return match[0]
            return f"{match['marker']}{label}：{note}"

        text = re.sub(pattern, replace, text)
    return text


def _correct_text(text, unavailable):
    header = []
    lines = []
    historical_section = historical_intro = False
    fence = None
    for line in text.splitlines(keepends=True):
        delimiter = FENCE.match(line)
        if delimiter:
            marker = delimiter[1]
            if fence is None:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence) and not line[delimiter.end():].strip():
                fence = None
            header = []
            lines.append(line)
            continue
        if fence:
            lines.append(line)
            continue
        if not line.lstrip().startswith("|") or not line.rstrip().endswith("|"):
            header = []
            if HEADING.match(line):
                historical_section = _mentions_history(line)
                historical_intro = False
            elif line.strip():
                historical_intro = _mentions_history(line)
                if CURRENT.match(line) and not historical_intro:
                    historical_section = False
                if historical_intro and line.rstrip().endswith(("：", ":")):
                    historical_section = True
                if not historical_section:
                    line = _correct_prose(line, unavailable)
            lines.append(line)
            continue
        cells = [value.strip() for value in line.strip().strip("|").split("|")]
        if METRIC_HEADERS.intersection(cells) and NUMBER_HEADERS.intersection(cells):
            header = cells
        if (header and len(cells) == len(header) and cells != header
                and not historical_section and not historical_intro and not _mentions_history(line)):
            metric = next(i for i, cell in enumerate(header) if cell in METRIC_HEADERS)
            count = next(i for i, cell in enumerate(header) if cell in NUMBER_HEADERS)
            note = unavailable.get(cells[metric].strip("*`"))
            value = VALUE.fullmatch(cells[count])
            if note and value:
                cells[count] = "—" + value["sources"]
                if "状态" in header:
                    cells[header.index("状态")] = "未取齐"
                if "说明" in header:
                    cells[header.index("说明")] = note
                ending = line[len(line.rstrip("\r\n")):]
                line = "| " + " | ".join(cells) + " |" + ending
        lines.append(line)
    return "".join(lines)


def correct_metric_answer(text, events, run_id):
    unavailable = _latest_unavailable_rows(events, run_id)
    return _correct_text(text, unavailable) if unavailable else text
