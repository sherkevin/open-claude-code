"""Recheck the underlying query grants before reusing a host-generated settlement in native history."""

import json

from .huawi_receipt_resume import _CANDIDATE_RUNS, _require_provenance
from .metric_recovery import _bound_query, _call, _count, _frozen, _single
from .private_metric_batch import CANONICAL, Metric, MetricBatch, canonical_query
from .security import AppError


def _matches(events, run_id, data, query_tool, revision, readable, session_decision):
    """Replay a complete settlement only when its real query cells remain independently provable."""
    plan = data["metric_batch_receipt"]
    if (any(k in data for k in ("count_receipt", "matrix_receipt")) or data.get("source_ids") != []
            or data.get("success") is not True or plan.get("complete") is not True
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
        if not isinstance(entry, dict) or not isinstance(entry.get("tool_call_id"), str) or not entry["tool_call_id"]:
            return False
        value = _count(events, run_id, after, query_tool, query, readable, before=before,
                       expected_call=entry["tool_call_id"], session_decision=session_decision)
        if value is None:
            return False
        batch.metrics[canonical_query(query)] = Metric(item["label"], query)
        expected.append({**prior, "status": "returned", "tool_call_id": entry["tool_call_id"],
                         "value": value, "value_precision": "structured_integer"})
    batch.validate_settlement(run_id, start["data"]["arguments"])
    reconstructed = {**begin, "metrics": expected, "complete": True}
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
