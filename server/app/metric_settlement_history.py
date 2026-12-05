"""Recheck the underlying query grants before reusing a host-generated settlement in native history."""

import json

from .huawi_receipt_resume import _CANDIDATE_RUNS, _require_provenance
from .metric_recovery import _approved, _bound_query, _call, _count, _frozen, _query_starts, _single
from .private_metric_batch import CANONICAL, Metric, MetricBatch, canonical_query, scalar_digest
from .security import AppError


def _unavailable(events, run_id, starts, before, session_decision, metric, readable):
    """Prove a no-value state from the calls, never from the displayed status."""
    if not starts:
        return {"status": "not_called"}
    for start in starts:
        call = start["data"]
        key = call["tool_call_id"]
        if not isinstance(key, str) or not key or call.get("dispatch_tracked") is not True:
            return None
        chain = [e for e in events if e["type"].startswith("tool.") and e["data"].get("tool_call_id") == key]
        done = chain[-1]
        result = done["data"]
        if done["type"] != "tool.completed" or any(
                e["data"].get("tool_name") != call["tool_name"] or e["data"].get("subagent_child_id") for e in chain):
            return None
        denied = result.get("error_code") == "HARNESS_APPROVAL_DENIED"
        if denied:
            if (len(chain) != 2 or chain[0] is not start or result.get("success") is not False
                    or not _approved(events, run_id, start, done, session_decision, decision="deny")):
                return None
        else:
            pair = _call(events, start, success=result.get("success"))
            if not pair or not _approved(events, run_id, start, pair[0], session_decision):
                return None
        if result.get("success") is False:
            if (result.get("source_ids") != [] or result.get("result_facts", {}) != {}
                    or set(result) - {"tool_call_id", "tool_name", "success", "duration_ms", "source_ids",
                                      "error_code", "error_message", "upstream_error", "result_facts"}):
                return None
            state = "failed"
        elif result.get("success") is True:
            if not readable(result):
                return None
            if len(starts) == 1 and done["id"] < before:
                if ("metric_scalar_sha256" in result or
                        ("count_receipt" in result and result.get("metric_scalar_unverified") is not True)):
                    return None
            state = "unverified"
        else:
            return None
    if len(starts) > 1:
        return {"status": "multiple_calls"}
    if done["id"] > before:
        state = "pending"
    metric.approval_denied = denied and state == "failed"
    return {"status": state, "tool_call_id": key}


def _matches(events, run_id, data, query_tool, revision, readable, session_decision):
    """Completeness describes the result, not permission to continue the conversation."""
    plan = data["metric_batch_receipt"]
    if (any(k in data for k in ("count_receipt", "matrix_receipt")) or data.get("source_ids") != []
            or data.get("success") is not True or type(plan.get("complete")) is not bool
            or plan.get("erp_scope_verified") is not False or not isinstance(data.get("business_result"), dict)):
        return False
    start = _single([e for e in events if e["type"] == "tool.started"
                     and e["data"].get("tool_name") == CANONICAL
                     and e["data"].get("tool_call_id") == data.get("tool_call_id")])
    if not start or start["data"].get("requires_approval") is not False:
        return False
    chain = _call(events, start)
    if not chain or chain[-1]["data"] != data:
        return False
    before = start["id"]
    frozen = _frozen(events, query_tool, revision, settlement_start=before)
    if not frozen:
        return False
    after, items = frozen
    rows = plan.get("metrics")
    if not isinstance(rows, list) or len(rows) != len(items):
        return False
    begin = next(e["data"]["metric_batch_receipt"] for e in events if e["id"] == after)
    if set(begin) != {"schema", "complete", "query_tool", "connection_revision", "metrics", "erp_scope_verified"}:
        return False
    batch = MetricBatch(run_id, begin["query_tool"], revision)
    expected = []
    for entry, prior, item in zip(rows, begin["metrics"], items):
        query = item["query"]
        if not isinstance(entry, dict):
            return False
        metric = Metric(item["label"], query)
        batch.metrics[canonical_query(query)] = metric
        if entry.get("status") != "returned":
            starts = _query_starts(events, query_tool, query, after, before)
            outcome = _unavailable(events, run_id, starts, before, session_decision, metric, readable)
            if not outcome:
                return False
            expected.append({**prior, **outcome})
            continue
        if not isinstance(entry.get("tool_call_id"), str) or not entry["tool_call_id"]:
            return False
        source = _single(_query_starts(events, query_tool, query, after, before))
        call = source and _call(events, source)
        if not call or "metric_scalar_unverified" in call[-1]["data"]:
            return False
        if "metric_scalar_sha256" in call[-1]["data"]:
            if (call[-1]["id"] >= before or source["data"]["tool_call_id"] != entry["tool_call_id"]
                    or not _approved(events, run_id, source, call[0], session_decision)
                    or not readable(call[-1]["data"]) or "count_receipt" in call[-1]["data"]):
                return False
            digest = scalar_digest(run_id, entry["tool_call_id"], query, entry["value"], entry["value_precision"])
            if call[-1]["data"].get("metric_scalar_sha256") != digest:
                return False
            expected.append({**prior, "status": "returned", "tool_call_id": entry["tool_call_id"],
                             "value": entry["value"], "value_precision": entry["value_precision"]})
            continue
        value = _count(events, run_id, after, query_tool, query, readable, before=before,
                       expected_call=entry["tool_call_id"], session_decision=session_decision)
        if value is None:
            return False
        expected.append({**prior, "status": "returned", "tool_call_id": entry["tool_call_id"],
                         "value": value, "value_precision": "structured_integer"})
    batch.validate_settlement(run_id, start["data"]["arguments"])
    complete = all(item["status"] == "returned" for item in expected)
    reconstructed = {**begin, "metrics": expected, "complete": complete}
    projection = batch.completion_metadata("settle", reconstructed)
    return (canonical_query(reconstructed) == canonical_query(plan)
            and canonical_query(projection["business_result"]) == canonical_query(data["business_result"]))


def readable_settlement(service, conversation_id, user_id, run_id, data, verified):
    plan = data.get("metric_batch_receipt")
    if not isinstance(plan, dict) or plan.get("schema") != "kaiwu-metric-batch/v1":
        return False
    try:
        user = service.require("users", user_id)
        if not user["enabled"]:
            return False
        conv = service.require("conversations", conversation_id, user)
        source = service.require("runs", run_id, user)
        if source["user_id"] != user_id or conv["user_id"] != user_id:
            return False
        if source["conversation_id"] != conversation_id and not service.db.one(
                _CANDIDATE_RUNS + " SELECT 1 FROM candidate_runs WHERE run_id=:source",
                {"conversation": conversation_id, "user": user_id, "source": run_id}):
            return False
        tool, revision, session_decision = _bound_query(service, conv, user, source, plan)
        def readable(query):
            card = query.get("business_result")
            if card is None:
                ids = query.get("source_ids")
                if (not isinstance(ids, list) or any(not isinstance(i, str) or not i for i in ids)
                        or any(k in query for k in ("business_result", "count_receipt", "matrix_receipt", "metric_batch_receipt"))):
                    return False
                if not ids:
                    return True
                return _require_provenance(service, conversation_id, user_id, run_id, query, verified)
            if (not isinstance(card, dict) or not isinstance(query.get("source_ids"), list)
                    or query["source_ids"] != card.get("source_ids")):
                return False
            return _require_provenance(service, conversation_id, user_id, run_id, query, verified)
        rows = service.db.all("SELECT id,type,data FROM events WHERE run_id=? AND type IN "
                              "('tool.started','tool.dispatched','tool.completed','tool.discarded',"
                              "'approval.required','approval.resolved','approval.session_decided') ORDER BY id", (run_id,))
        events = [{**row, "data": json.loads(row["data"])} for row in rows]
        return _matches(events, run_id, data, tool, revision, readable, session_decision)
    except AppError as exc:
        if exc.status not in (403, 404, 409, 422):
            raise
    except (KeyError, TypeError, ValueError, RecursionError, AttributeError):
        # A malformed historical object cannot establish access to its displayed values.
        pass
    return False
