"""Recover interrupted scalar counts from exact host records, without contacting an ERP or model."""
import hashlib
import json
import re

from .db import dump
from .huawi_aggregate_receipt import _filtered_count_request_digest, count_result_card, query_receipt_digest
from .huawi_receipt_resume import _denied, _require_provenance
from .mcp_tools import external_tool_name
from .private_metric_batch import CANONICAL, MAX_METRICS, canonical_query, declared_query
from .security import AppError


def _single(items):
    return items[0] if len(items) == 1 else None


def _call(events, start, *, success=True):
    """Require one ordered start, dispatch and completion under the same tool and call ID."""
    call = start["data"]
    key = call.get("tool_call_id")
    if not isinstance(key, str) or not key or call.get("dispatch_tracked") is not True:
        return None
    chain = [e for e in events if e["data"].get("tool_call_id") == key
             and e["type"] in {"tool.started", "tool.dispatched", "tool.completed", "tool.discarded"}]
    if ([e["type"] for e in chain] != ["tool.started", "tool.dispatched", "tool.completed"]
            or any(e["data"].get("tool_name") != call["tool_name"] or e["data"].get("subagent_child_id") for e in chain)
            or chain[-1]["data"].get("success") is not success):
        return None
    return chain[1], chain[2]


def _approved(events, source_id, start, dispatched, session_decision, *, decision="allow"):
    call = start["data"]
    requests = [e for e in events if start["id"] < e["id"] < dispatched["id"]
                and e["type"] == "approval.required" and e["data"].get("tool_name") == call["tool_name"]
                and e["data"].get("arguments") == call["arguments"] and e["data"].get("run_id") == source_id]
    decisions = [e for e in events if e["type"] == "approval.session_decided"
                 and e["data"].get("tool_call_id") == call["tool_call_id"]]
    if call.get("requires_approval") is False:
        resolved = _single(decisions)
        if decision != "allow" or requests or not resolved or not start["id"] < resolved["id"] < dispatched["id"] or not session_decision:
            return False
        expected = {**session_decision, "tool_name": call["tool_name"],
                    "tool_call_id": call["tool_call_id"], "decision": "allow"}
        # The reason is localized display text, not part of the grant.
        return {k: v for k, v in resolved["data"].items() if k != "reason"} == {
            k: v for k, v in expected.items() if k != "reason"}
    if call.get("requires_approval") is not True or decisions:
        return False
    request = _single(requests)
    if not request or not request["data"].get("id") or request["data"].get("subagent_child_id"):
        return False
    digest = hashlib.sha256(dump(call["arguments"]).encode()).hexdigest()
    if request["data"].get("argument_digest") != digest or request["data"].get("status") != "pending":
        return False
    verdict = _single([e for e in events if e["type"] == "approval.resolved"
                       and e["data"].get("approval_id") == request["data"]["id"]])
    return bool(verdict and request["id"] < verdict["id"] < dispatched["id"]
                and verdict["data"].get("decision") == decision and not verdict["data"].get("subagent_child_id"))


def _frozen(events, canonical_tool, revision, *, settlement_start=None):
    plans = [e for e in events if e["type"] == "tool.started" and e["data"].get("tool_name") == CANONICAL]
    if settlement_start is not None:
        plans = [e for e in plans if e["id"] < settlement_start
                 and e["data"].get("arguments", {}).get("operation") == "begin"]
        # Only a successful begin freezes the plan. Failed retries must have
        # finished without publishing anything or overlapping another begin.
        frozen = None
        for index, attempt in enumerate(plans):
            end = plans[index + 1]["id"] if index + 1 < len(plans) else settlement_start
            accepted = _call(events, attempt)
            chain = accepted or _call(events, attempt, success=False)
            if (not chain or chain[-1]["id"] >= end
                    or attempt["data"].get("requires_approval") is not False):
                return None
            if accepted:
                if frozen is not None:
                    return None
                frozen = attempt
                continue
            failure = chain[-1]["data"]
            code = failure.get("error_code")
            if (code not in {"METRIC_BATCH_INVALID", "METRIC_BATCH_ALREADY_STARTED", "METRIC_BATCH_ARGUMENTS_TRUNCATED"}
                    or (code == "METRIC_BATCH_ALREADY_STARTED" and frozen is None)
                    or (frozen is not None and failure.get("result_facts") != {})
                    or failure.get("result_facts", {}) != {} or failure.get("source_ids") != []
                    or set(failure) - {"tool_call_id", "tool_name", "success", "error_code", "error_message",
                                       "duration_ms", "source_ids", "result_facts"}):
                return None
        plans = [frozen] if frozen else []
    start = _single(plans)  # Recovery without a settlement requires exactly one workspace call.
    if not start or not (chain := _call(events, start)):
        return None
    if settlement_start is not None and (chain[-1]["id"] >= settlement_start
            or start["data"].get("requires_approval") is not False
            or set(start["data"]["arguments"]) != {"operation", "query_tool", "metrics"}):
        return None
    args = start["data"].get("arguments", {})
    plan = chain[-1]["data"].get("metric_batch_receipt", {})
    if (not isinstance(args, dict) or not isinstance(plan, dict) or args.get("operation") != "begin"
            or plan.get("schema") != "kaiwu-metric-batch/v1" or plan.get("complete") is not False
            or plan.get("erp_scope_verified") is not False or type(plan.get("connection_revision")) is not int
            or plan["connection_revision"] != revision or plan.get("query_tool") != external_tool_name(canonical_tool)
            or args.get("query_tool") != plan["query_tool"]):
        return None
    items, metrics = args.get("metrics"), plan.get("metrics")
    if not isinstance(items, list) or not isinstance(metrics, list) or not 1 <= len(items) == len(metrics) <= MAX_METRICS:
        return None
    labels, signatures = set(), set()
    for item, metric in zip(items, metrics):
        if not isinstance(item, dict) or not isinstance(metric, dict):
            return None
        q, label = item.get("query"), item.get("label")
        try:
            signature = declared_query(q)
            # Preserve both exact encodings; malformed Unicode, non-finite
            # values or other non-JSON query values are not recoverable.
            valid_digests = (query_receipt_digest(q), hashlib.sha256(signature.encode("utf-8")).hexdigest())
        except (AppError, ValueError, TypeError, RecursionError, UnicodeError):
            return None
        # Neither encoding can authenticate a different query; all frozen
        # fields and the original approval/provenance must still match.
        digest = metric.get("query_sha256")
        if (not isinstance(label, str) or not label.strip() or len(label) > 80 or label in labels
                or signature in signatures or digest not in valid_digests
                or metric != {"label": label, "status": "not_called", "dataset": q["dataset"],
                    **q["select"][0], "filter_count": len(q.get("filters", [])), "query_sha256": digest}):
            return None
        labels.add(label)
        signatures.add(signature)
    return chain[-1]["id"], items


def _query_starts(events, name, query, after, before):
    return [e for e in events if e["type"] == "tool.started" and e["data"].get("tool_name") == name
            and (before is None or after < e["id"] < before) and isinstance(e["data"].get("arguments"), dict)
            and canonical_query(e["data"]["arguments"]) == canonical_query(query)]


def _count(events, source_id, after, name, query, readable, *, before=None, expected_call=None, session_decision=None):
    starts = _query_starts(events, name, query, after, before)
    start = _single(starts)
    if (not start or start["id"] <= after
            or (expected_call is not None and start["data"].get("tool_call_id") != expected_call)):
        return None
    chain = _call(events, start)
    if not chain or (before is not None and chain[-1]["id"] >= before) or not _approved(
            events, source_id, start, chain[0], session_decision):
        return None
    data = chain[-1]["data"]
    if any(value is not None and (not isinstance(value, list) or not all(isinstance(i, str) and i for i in value))
           for value in (data.get("source_ids"), (data.get("business_result") or {}).get("source_ids")
                         if isinstance(data.get("business_result"), dict) else None)):
        raise _denied()
    if not readable(data):
        raise _denied()
    rec, card = data.get("count_receipt"), data.get("business_result")
    if (not isinstance(rec, dict) or not isinstance(card, dict) or rec.get("dataset") != query["dataset"]
            or rec.get("receipt_kind") != "tool_reported_count_cells" or rec.get("scope_verified") is not False
            or card.get("synthetic") is True or card.get("truncated") is True or card.get("complete") is False
            or type(rec.get("returned_aggregate_rows")) is not int or rec["returned_aggregate_rows"] != 1
            or not isinstance(rec.get("counts"), list) or len(rec["counts"]) != 1):
        return None
    if query.get("filters"):
        if (rec.get("applied_filters_status") != "not_reported" or rec.get("requested_filter_count") != len(query["filters"])
                or rec.get("request_sha256") != _filtered_count_request_digest(query)):
            return None
    elif any(key in rec for key in ("applied_filters_status", "requested_filter_count", "request_sha256")):
        return None
    cell = rec["counts"][0]
    if not isinstance(cell, dict) or cell != {**query["select"][0], "value": cell.get("value")}:
        return None
    expected = count_result_card(rec, card.get("source_ids") or [])
    # Public exports can omit warnings; compare the actual typed table and its provenance.
    keys = ("schema_version", "columns", "rows", "source_ids", "returned_rows", "complete", "total_rows")
    if not expected or any(canonical_query(expected.get(k)) != canonical_query(card.get(k)) for k in keys):
        return None
    return cell["value"]


def summarize(events, source_id, canonical_tool, revision, readable, session_decision=None):
    if (any(e.get("run_id") != source_id or not isinstance(e.get("data"), dict) for e in events)
            or [e["id"] for e in events] != sorted({e["id"] for e in events})):
        return None
    terminal = _single([e for e in events if e["type"] == "run.completed"])
    if (not terminal or terminal != events[-1] or terminal["data"].get("status") != "failed"
            or terminal["data"].get("error_code") != "MODEL_RATE_LIMITED"):
        return None
    frozen = _frozen(events, canonical_tool, revision)
    if not frozen:
        return None
    after, items = frozen
    lines = ["上次查询的结果如下。"]
    has_count = False
    for i, item in enumerate(items, 1):
        label, q = item["label"], item["query"]
        # A model originally supplied the label. Render only ordinary business text.
        if not re.fullmatch(r"[\w\u3400-\u9fff （）()、，。·％%：-]{1,80}", label):
            label = f"第{i}项指标"
        value = _count(events, source_id, after, canonical_tool, q, readable, session_decision=session_decision)
        has_count = has_count or value is not None
        line = f"{i}. {label}：{value}" if value is not None else f"{i}. {label}：未取得可核实的数量"
        if value is not None and q.get("filters"):
            line += "（查询含筛选条件，业务系统实际生效的筛选范围未核实）"
        lines.append(line)
    origin = "这些数字来自上次查询，本次没有重新取数。" if has_count else "本次没有重新取数。"
    lines.append(origin + "上次整理答复时遇到模型限流，多项汇总未完成，请以各项显示的结果为准。本次没有另行核对账套、组织和可见范围。")
    queries = [item["query"] for item in items]
    if any(e["type"] == "tool.started" and not (
            e["data"].get("tool_name") in {CANONICAL, canonical_tool.removesuffix("__query") + "__describe"}
            or (e["data"].get("tool_name") == canonical_tool and e["data"].get("arguments") in queries))
           for e in events):
        lines.append("这里只列出上述数量。其他操作请查看上次任务的执行记录。")
    return "\n\n".join(lines)


def recovery_text(service, run, metadata):
    """Called under the actor's write transaction; admission and publication share a snapshot."""
    source_id = metadata.get("recovery_run_id")
    user = service.require("users", run["user_id"])
    conv = service.require("conversations", run["conversation_id"], user)
    if conv.get("runtime_type") != "harness":
        return None
    source = service.require("runs", source_id, user)
    if (not user["enabled"] or conv["user_id"] != user["id"] or conv["archived"] or conv["active_run_id"] != run["id"]
            or source["id"] == run["id"] or source["conversation_id"] != conv["id"] or source["user_id"] != user["id"]
            or source.get("kind", "chat") != "chat" or run.get("kind", "chat") != "chat"):
        raise _denied()
    if source["status"] != "failed" or source.get("error_code") != "MODEL_RATE_LIMITED":
        return None
    if (json.loads(source.get("execution_meta") or "{}").get("native_epoch", 0) != conv["native_epoch"]
            or metadata.get("native_epoch", 0) != conv["native_epoch"]):
        raise _denied()
    rows = service.db.all("SELECT id,run_id,type,data FROM events WHERE run_id=? AND type IN "
                          "('tool.started','tool.dispatched','tool.completed','tool.discarded','approval.required',"
                          "'approval.resolved','approval.session_decided','run.completed') ORDER BY id", (source_id,))
    events = [{**row, "data": json.loads(row["data"])} for row in rows]
    plans = [e["data"].get("metric_batch_receipt") for e in events if e["type"] == "tool.completed"
             and e["data"].get("tool_name") == CANONICAL and isinstance(e["data"].get("metric_batch_receipt"), dict)]
    if len(plans) != 1 or plans[0].get("complete") is not False:
        return None
    tool, revision, session_decision = _bound_query(service, conv, user, source, plans[0])
    verified = set()
    def readable(completion):
        return _require_provenance(service, conv["id"], user["id"], source_id, completion, verified)
    text = summarize(events, source_id, tool, revision, readable, session_decision)
    if text is None:
        raise AppError(409, "RECOVERY_RECEIPT_INCOMPLETE", "上次的查询项目和返回结果无法一一核对。请查看上次的业务结果。")
    return text


def _bound_query(service, conv, user, source, plan):
    """Resolve a frozen external tool alias and recheck the original grant and connection version."""
    snapshot = json.loads(source.get("capability_snapshot") or "{}")
    assistant = service.usable_assistant(conv["assistant_id"], user)
    if snapshot.get("id") != assistant["id"]:
        raise _denied()
    bindings = json.loads(assistant["connections"])
    for bound in snapshot.get("connections", []):
        cid = bound["connection_id"]
        tool = f"mcp__c{cid}__query"
        if external_tool_name(tool) != plan.get("query_tool"):
            continue
        conn = service.require_resource("connections", cid, user)
        current = _single([item for item in bindings if item["connection_id"] == cid])
        if (not conn["enabled"] or not current or "query" not in bound["allowed_tools"]
                or "query" not in current["allowed_tools"]
                or any(canonical_query(bound.get(key, {}).get("query")) != canonical_query(current.get(key, {}).get("query"))
                       for key in ("argument_constraints", "read_only_confirmations"))
                or ("query" in bound.get("auto_approved_tools", [])) != ("query" in current.get("auto_approved_tools", []))
                or snapshot.get("connection_revisions", {}).get(cid) != conn["revision"]
                or plan.get("connection_revision") != conn["revision"]):
            raise _denied()
        # Reconstruct the original run's read grant, never the current session's
        # approval preference. This authorizes no new tool invocation.
        metadata = json.loads(source.get("execution_meta") or "{}")
        mode = metadata.get("permission_mode")
        decision = None
        if (mode in ("auto", "full") and metadata.get("permission_mode_by") == source["user_id"] == user["id"]
                and user["enabled"] and (mode != "full" or user["role"] == "admin") and not service.policy.is_trial):
            from .session_permissions import read_decision
            decision = read_decision(service, source, assistant, current, conn, "query", {
                "mode": mode, "decided_by": user["id"], "conversation_id": source["conversation_id"]})
        return tool, conn["revision"], decision
    raise _denied()
