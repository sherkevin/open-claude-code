"""Redact execution exports while retaining their host-generated usage ledger."""
import re

from .mcp_tools import MCPUpstreamToolError
from .security import redact


_READ_QUERY = re.compile(r"mcp__c[0-9a-f]{32}__query")
_LEGACY_UPSTREAM_DETAIL = re.compile(
    r"上游业务工具明确报告执行失败（错误码 ([A-Z_]{1,32})(?:，请求号 ([0-9a-fA-F-]{36}))?）；"
)
_CALL_EVENTS = ("tool.started", "tool.dispatched", "tool.completed", "tool.discarded")


def _legacy_query_failure(event):
    if event["type"] != "tool.completed":
        return {}
    data = event["data"]
    tool = data.get("tool_name")
    if (data.get("success") is not False or data.get("error_code") != "HARNESS_MCP_TOOL_ERROR"
            or data.get("subagent_child_id") or "upstream_error" in data
            or not isinstance(tool, str) or not _READ_QUERY.fullmatch(tool)
            or any(data.get(key) is not None for key in ("business_result", "count_receipt", "matrix_receipt"))):
        return {}
    message = data.get("error_message")
    match = _LEGACY_UPSTREAM_DETAIL.match(message) if isinstance(message, str) else None
    if not match:
        return {}
    error = MCPUpstreamToolError(*match.groups())
    # An arbitrary remote message mentioning an allowed code is not a receipt.
    return error.public_receipt() if error.public_message() == message else {}


def recover_legacy_upstream_events(run, events, load_history=None):
    """Project old host-authored query failures only from complete terminal history."""
    if run["status"] not in {"succeeded", "failed"}:
        return events
    candidates = {}
    for event in events:
        receipt = _legacy_query_failure(event)
        call = event["data"].get("tool_call_id") if receipt else None
        if isinstance(call, str) and call and event["run_id"] == run["id"]:
            candidates[call] = (event, receipt)
    if not candidates:
        return events

    history = load_history() if load_history is not None else events
    terminals = [event for event in history if event["type"] == "run.completed"]
    if len(terminals) != 1 or terminals[0]["run_id"] != run["id"] or terminals[0]["data"].get("status") != run["status"]:
        return events
    calls = {call: [] for call in candidates}
    for event in history:
        if event["type"] not in _CALL_EVENTS:
            continue
        call = event["data"].get("tool_call_id")
        if isinstance(call, str) and call in calls:
            calls[call].append(event)

    recovered = {}
    for call, chain in calls.items():
        if tuple(event["type"] for event in chain) != _CALL_EVENTS[:3]:
            continue
        start, dispatch, completion = chain
        candidate, receipt = candidates[call]
        tool = candidate["data"]["tool_name"]
        if (completion["id"] != candidate["id"]
                or not start["id"] < dispatch["id"] < completion["id"] < terminals[0]["id"]
                or any(event["run_id"] != run["id"] or event["data"].get("subagent_child_id")
                       or event["data"].get("tool_name") != tool for event in chain)):
            continue
        recovered[candidate["id"]] = {**candidate, "data": {**candidate["data"], **receipt}}
    return [recovered.get(event["id"], event) for event in events] if recovered else events


def _retain_accounting(original, public):
    if not isinstance(original, dict) or not isinstance(public, dict):
        return
    ledger = original.get("token_accounting")
    if isinstance(ledger, dict):
        # The wrapper names measured token counts, not an authentication token.
        # Its descendants (including unknown extensions) still use the normal
        # secret-key filter. Malformed scalar wrappers remain redacted.
        public["token_accounting"] = redact(ledger, truncate=False)


def redact_run_trace(trace):
    """Allow the ledger only at the server's explicit usage metadata positions.

    Do not exempt this key globally: model/tool payloads and arbitrary nested
    objects must not acquire a redaction bypass by naming it token_accounting.
    """
    public = redact(trace, truncate=False)
    _retain_accounting(trace.get("usage"), public.get("usage"))
    _retain_accounting(trace.get("run", {}).get("usage"), public.get("run", {}).get("usage"))
    for original, event in zip(trace.get("events", []), public.get("events", [])):
        if original.get("type") == "usage.updated":
            _retain_accounting(original.get("data"), event.get("data"))
        elif original.get("type") == "run.completed":
            _retain_accounting(original.get("data", {}).get("usage"), event.get("data", {}).get("usage"))
    return public
