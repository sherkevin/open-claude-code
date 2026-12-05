"""A local count settlement inherits its exact query grants on ordinary conversation continuation."""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import dump, uid
from app.huawi_receipt_resume import _require_provenance, require_readable_receipt_history
from app.main import create_app
from app.mcp_tools import external_tool_name
from app.private_metric_batch import CANONICAL, MetricBatch
from app.security import AppError
from test_api import FakeRuntime, PASSWORD, login, poll
from test_huawi_receipt_resume import completed_run, history, registered
from test_metric_recovery import receipts


def settled(run_id, connection_id, *, filter_value="north"):
    events = receipts(run_id, connection_id, filtered=True, filter_value=filter_value)[:-1]
    args = events[0]["data"]["arguments"]
    tool = external_tool_name(f"mcp__c{connection_id}__query")
    tools = {tool: SimpleNamespace(server_tool="query", current=lambda: {"revision": 1})}
    batch = MetricBatch()
    batch.execute(run_id, args, tools)
    query = args["metrics"][0]["query"]
    item = batch.register_call(run_id, tool, query, "count")
    result = {"dataset": query["dataset"], "columns": [{"name": "total", "label": "数量", "type": "int"}],
              "data": [[0]], "page": 1, "rows": 20, "has_more": False}
    batch.finish_call(item, True, {"structuredContent": result})
    settlement = batch.execute(run_id, {"operation": "settle"}, tools)["structuredContent"]
    events[-1]["data"]["source_ids"] = []
    for kind, details in (("started", {"arguments": {"operation": "settle"}, "dispatch_tracked": True,
                                        "requires_approval": False}), ("dispatched", {}),
                          ("completed", {"success": True, "source_ids": [],
                                         **batch.completion_metadata("settle", settlement)})):
        events.append({"id": len(events) + 1, "run_id": run_id, "type": "tool." + kind,
                       "data": {"tool_call_id": "local-settle", "tool_name": CANONICAL, **details}})
    return events


def persist(service, rid, events):
    for event in events:
        service.db.event(rid, event["type"], event["data"])


@pytest.mark.parametrize("case", [
    "valid_empty_sources", "valid_registered_source", "mismatched_cell", "changed_label", "substituted_call",
    "wrong_alias", "wrong_revision", "query_revoked", "revoke_binding", "different_approval",
    "discarded_after_settlement", "source_dropped", "source_swapped", "second_run", "missing_query",
    "foreign_local_tool", "bad_card", "unproven_partial", "different_owner", "foreign_conversation",
    "synthetic_count", "late_dispatch", "extra_settlement_fields", "unbound_receipt", "extra_frozen_field",
])
def test_settlement_history_rechecks_individual_calls_and_display(history, case):
    h = history
    db = h.service.db
    rid = completed_run(h)
    snapshot = {"id": h.assistant, "connections": h.bindings, "connection_revisions": {h.first: 1}}
    db.execute("UPDATE runs SET capability_snapshot=? WHERE id=?", (dump(snapshot), rid))
    events = settled(rid, h.first)
    query, result = events[7]["data"], events[-1]["data"]
    receipt = result["metric_batch_receipt"]
    if case == "valid_registered_source":
        sid = registered(h, rid, h.first)["id"]
        query["source_ids"] = query["business_result"]["source_ids"] = [sid]
    elif case == "mismatched_cell":
        receipt["metrics"][0]["value"] = 1
        result["business_result"]["rows"][0]["value"] = "1"
    elif case == "changed_label":
        receipt["metrics"][0]["label"] = result["business_result"]["rows"][0]["metric"] = "different label"
    elif case == "substituted_call":
        receipt["metrics"][0]["tool_call_id"] = "different"
    elif case == "wrong_alias":
        receipt["query_tool"] = external_tool_name(f"mcp__c{h.second}__query")
    elif case == "wrong_revision":
        db.execute("UPDATE connections SET revision=revision+1 WHERE id=?", (h.first,))
    elif case == "query_revoked":
        db.execute("UPDATE connections SET enabled=0 WHERE id=?", (h.first,))
    elif case == "revoke_binding":
        db.execute("UPDATE assistants SET connections=? WHERE id=?", (dump([h.bindings[1]]), h.assistant))
    elif case == "different_approval":
        events[5]["data"]["decision"] = "deny"
    elif case == "discarded_after_settlement":
        events.append({**events[7], "type": "tool.discarded"})
    elif case == "source_dropped":
        query["source_ids"] = [registered(h, rid, h.first)["id"]]
    elif case == "source_swapped":
        query["source_ids"] = query["business_result"]["source_ids"] = [registered(h, rid, h.second)["id"]]
    elif case == "second_run":
        persist(h.service, completed_run(h), events[3:8])
        del events[3:8]
    elif case == "missing_query":
        del events[7]
    elif case == "foreign_local_tool":
        result["tool_name"] = "mcp__workspace__different"
    elif case == "bad_card":
        result["business_result"]["summary"] = "arbitrary content"
    elif case == "unproven_partial":
        receipt["complete"] = False
    elif case == "unbound_receipt":
        result["count_receipt"] = query["count_receipt"]
    elif case == "extra_frozen_field":
        events[2]["data"]["metric_batch_receipt"]["unbound"] = receipt["unbound"] = "other"
    elif case == "synthetic_count":
        query["business_result"]["synthetic"] = True
    elif case == "late_dispatch":
        events[6], events[7] = events[7], events[6]
    elif case == "extra_settlement_fields":
        events[-3]["data"]["arguments"]["other"] = "unsupported"
    persist(h.service, rid, events)
    if case in {"different_owner", "foreign_conversation"}:
        # Direct provenance check cannot reuse a local card from an unrelated conversation, even on the same assistant.
        from test_huawi_receipt_resume import conversation_for
        other = (h.service.create_user({"username": "different", "display_name": "Other", "role": "member",
                                    "password": PASSWORD}) if case == "different_owner" else h.owner)
        fresh = conversation_for(h.service, other["id"], h.assistant)
        assert not _require_provenance(h.service, fresh, other["id"], rid, result, set())
    elif case.startswith("valid_"):
        assert require_readable_receipt_history(h.service, h.cid, h.owner["id"]) is None
    else:
        with pytest.raises(AppError) as exc:
            require_readable_receipt_history(h.service, h.cid, h.owner["id"])
        assert (exc.value.status, exc.value.code) == (409, "BUSINESS_CONTEXT_REQUIRES_NEW_CONVERSATION")


def test_ordinary_member_followup_after_settlement_then_revocation(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_KNOWLEDGE_EMBEDDING_MODEL", "local-lexical-v1")
    settings = Settings(data_dir=tmp_path, provider_settings="", runtime_type="harness",
                        model="synthetic", origins=("http://testserver",), mcp_hosts=("127.0.0.1",))
    with TestClient(create_app(settings, runtime_factory=FakeRuntime)) as client:
        service, manager = client.app.state.service, client.app.state.manager
        owner = service.create_user({"username": "ordinary", "display_name": "普通会员", "role": "member", "password": PASSWORD})
        login(client, "ordinary")
        conn = service.save_connection({"name": "业务数据", "scope": "private", "url": "http://127.0.0.1:18999/mcp"}, user=owner)["id"]
        service.db.execute("UPDATE connections SET status='connected',tools=? WHERE id=?",
                           (dump([{"name": "query", "inputSchema": {"type": "object"}}]), conn))
        body = {"name": "会员查询", "scope": "private", "connections": [
            {"connection_id": conn, "allowed_tools": ["query"], "auto_approved_tools": []}]}
        aid = client.post("/api/v1/assistants", json=body).json()["id"]
        cid = client.post("/api/v1/conversations", json={"assistant_id": aid}).json()["id"]
        first, _ = service.prepare_run(cid, {"text": "查询数量", "file_ids": [], "client_request_id": uid()}, owner)
        persist(service, first["run_id"], settled(first["run_id"], conn))
        manager.finish(first["run_id"], "succeeded")
        service.db.execute("UPDATE conversations SET harness_session_id=? WHERE id=?", ("workspace-" + cid, cid))
        def followup():
            return client.post(f"/api/v1/conversations/{cid}/messages", json={
                "text": "请整理刚才的结果", "client_request_id": uid(), "file_ids": []})
        response = followup()
        assert response.status_code == 202, response.text
        assert poll(client, response.json()["run_id"])["status"] == "succeeded"
        service.db.execute("UPDATE connections SET enabled=0 WHERE id=?", (conn,))
        denied = followup()
        assert denied.status_code == 409 and "BUSINESS_CONTEXT_REQUIRES_NEW_CONVERSATION" in denied.text

@pytest.mark.parametrize("legacy", [False, True])
def test_unicode_settlement_history_keeps_exact_provenance(history, legacy):
    import hashlib
    from app.private_metric_batch import canonical_query
    h=history
    rid=completed_run(h)
    h.service.db.execute("UPDATE runs SET capability_snapshot=? WHERE id=?",
        (dump({"id":h.assistant,"connections":h.bindings,"connection_revisions":{h.first:1}}),rid))
    events=settled(rid,h.first,filter_value="合成区域甲")
    q=events[0]["data"]["arguments"]["metrics"][0]["query"]
    begin=events[2]["data"]["metric_batch_receipt"]["metrics"][0]
    end=events[-1]["data"]["metric_batch_receipt"]["metrics"][0]
    current=begin["query_sha256"]
    previous=hashlib.sha256(canonical_query(q).encode()).hexdigest()
    assert current != previous and end["query_sha256"] == current
    if legacy:
        begin["query_sha256"]=end["query_sha256"]=previous
    persist(h.service,rid,events)
    assert require_readable_receipt_history(h.service,h.cid,h.owner["id"]) is None


@pytest.mark.parametrize("case", ["rejected", "missing_dispatch", "two_successes", "unknown_failure",
                                  "has_receipt", "has_sources", "overlap", "reused_id", "after_success", "revoked"])
def test_settlement_after_rejected_begin(history, case):
    h = history
    rid = completed_run(h)
    snapshot = {"id": h.assistant, "connections": h.bindings, "connection_revisions": {h.first: 1}}
    h.service.db.execute("UPDATE runs SET capability_snapshot=? WHERE id=?", (dump(snapshot), rid))
    events = settled(rid, h.first, filter_value="合成区域甲")
    prior = [{**e, "data": {**e["data"], "tool_call_id": "invalid-plan"}} for e in events[:3]]
    if case != "two_successes":
        prior[0]["data"]["arguments"] = {**prior[0]["data"]["arguments"], "metrics": []}
        end = prior[-1]["data"]
        end.pop("metric_batch_receipt")
        end.update(success=False, error_code="METRIC_BATCH_INVALID", source_ids=[])
        if case == "missing_dispatch":
            del prior[1]
        elif case == "unknown_failure":
            end["error_code"] = "METRIC_BATCH_SOURCE_CHANGED"
        elif case == "has_receipt":
            end["metric_batch_receipt"] = events[2]["data"]["metric_batch_receipt"]
        elif case == "has_sources":
            end["source_ids"] = ["unexpected"]
        elif case == "reused_id":
            for e in prior:
                e["data"]["tool_call_id"] = "freeze"
        elif case == "revoked":
            h.service.db.execute("UPDATE connections SET enabled=0 WHERE id=?", (h.first,))
    if case == "overlap":
        events.insert(1, prior.pop())
    position = 3 if case == "after_success" else 0
    events[position:position] = prior
    persist(h.service, rid, events)
    if case == "rejected":
        require_readable_receipt_history(h.service, h.cid, h.owner["id"])
    else:
        with pytest.raises(AppError) as exc:
            require_readable_receipt_history(h.service, h.cid, h.owner["id"])
        assert exc.value.code == "BUSINESS_CONTEXT_REQUIRES_NEW_CONVERSATION"


@pytest.mark.parametrize("case", [
    "auto", "full", "missing", "duplicate", "denied", "late", "wrong_call", "wrong_actor",
    "wrong_conversation", "wrong_connection", "wrong_tool", "wrong_mode", "wrong_reviewer",
    "stale_review", "changed_definition", "removed_review", "conflict", "missing_flag", "discarded",
])
def test_verified_session_approval_in_settled_history(history, case):
    from app.connection_read_review import require_session_eligible
    h = history
    db, actor = h.service.db, h.owner["id"]
    mode = "full" if case == "full" else "auto"
    digest = require_session_eligible(h.service.require("connections", h.first), "query")
    review = {"connection_revision": 1, "definition_digest": digest, "verified_by": actor,
              "verified_at": "2025-01-01T00:00:00+00:00", "basis": "Synthetic read-only query"}
    db.execute("UPDATE connections SET read_only_certifications=?,read_only_review_revision=1 WHERE id=?",
               (dump({"query": review}), h.first))
    rid = completed_run(h)
    snapshot = {"id": h.assistant, "connections": h.bindings, "connection_revisions": {h.first: 1}}
    meta = {"permission_mode": mode, "permission_mode_by": actor, "runtime_type": "harness"}
    db.execute("UPDATE runs SET capability_snapshot=?,execution_meta=? WHERE id=?", (dump(snapshot), dump(meta), rid))
    events = settled(rid, h.first)
    call = events[3]["data"]
    call["requires_approval"] = False
    decision = {"mode": mode, "decided_by": actor, "conversation_id": h.cid, "decision": "allow",
                "scope": "certified_read_only_connection", "reason": "当前连接的只读工具已完成一次核验",
                "tool_name": call["tool_name"], "tool_call_id": call["tool_call_id"], "connection_id": h.first,
                "certified_by": actor, "definition_digest": digest, "reviewed_at": review["verified_at"]}
    event = {"type": "approval.session_decided", "data": decision}
    manual = events[4:6]
    events[4:6] = [event]
    if case == "missing":
        del events[4]
    elif case == "duplicate":
        events.insert(4, event)
    elif case == "denied":
        decision["decision"] = "deny"
    elif case == "late":
        events[4], events[5] = events[5], events[4]
    elif case.startswith("wrong_"):
        field = {"wrong_actor": "decided_by", "wrong_conversation": "conversation_id",
                 "wrong_connection": "connection_id", "wrong_tool": "tool_name", "wrong_mode": "mode",
                 "wrong_reviewer": "certified_by", "wrong_call": "tool_call_id"}[case]
        decision[field] = "other"
    elif case == "stale_review":
        decision["reviewed_at"] = "2024-01-01T00:00:00+00:00"
    elif case == "changed_definition":
        db.execute("UPDATE connections SET tools='[]' WHERE id=?", (h.first,))
    elif case == "removed_review":
        db.execute("UPDATE connections SET read_only_certifications='{}' WHERE id=?", (h.first,))
    elif case == "conflict":
        events[4:4] = manual
    elif case == "missing_flag":
        del call["requires_approval"]
    elif case == "discarded":
        events.append({"type": "tool.discarded", "data": call})
    persist(h.service, rid, events)
    if case in {"auto", "full"}:
        require_readable_receipt_history(h.service, h.cid, actor)
    else:
        with pytest.raises(AppError) as exc:
            require_readable_receipt_history(h.service, h.cid, actor)
        assert exc.value.code == "BUSINESS_CONTEXT_REQUIRES_NEW_CONVERSATION"


@pytest.mark.parametrize("case", [
    "failed", "denied", "not_called", "unverified", "multiple_calls", "pending", "before_begin",
    "fake_zero", "bad_note", "missing_dispatch", "wrong_call", "unexpected_source", "hidden_card",
    "fake_failure", "fake_denial", "unapproved", "false_complete", "missing_start", "revoked",
])
def test_incomplete_settlement_replays_actual_outcomes(history, case):
    h = history
    rid = completed_run(h)
    snapshot = {"id": h.assistant, "connections": h.bindings, "connection_revisions": {h.first: 1}}
    h.service.db.execute("UPDATE runs SET capability_snapshot=? WHERE id=?", (dump(snapshot), rid))
    events = settled(rid, h.first)
    start, request, verdict, dispatch, end = events[3:8]
    done = end["data"]
    result = events[-1]["data"]
    plan = result["metric_batch_receipt"]
    metric = plan["metrics"][0]
    batch = MetricBatch()
    batch.start(rid, events[0]["data"]["arguments"], {
        plan["query_tool"]: SimpleNamespace(server_tool="query", current=lambda: {"revision": 1})})
    if case == "before_begin":
        from copy import deepcopy
        earlier = deepcopy(events[3:8])
        for e in earlier:
            if "tool_call_id" in e["data"]:
                e["data"]["tool_call_id"] = "earlier"
        earlier[1]["data"]["id"] = earlier[2]["data"]["approval_id"] = "prior"
        events[:0] = earlier
    else:
        metric.pop("value")
        metric.pop("value_precision")
        plan["complete"] = False
        metric["status"] = "failed"
        done.pop("count_receipt")
        done.pop("business_result")
        done.update(success=False, error_code="HARNESS_MCP_TOOL_ERROR", result_facts={})
        if case in ("denied", "fake_denial"):
            done["error_code"] = "HARNESS_APPROVAL_DENIED"
            verdict["data"]["decision"] = "deny" if case == "denied" else "allow"
            events.remove(dispatch)
            next(iter(batch.metrics.values())).approval_denied = True
        elif case == "not_called":
            del events[3:8]
            metric["status"] = "not_called"
            del metric["tool_call_id"]
        elif case == "unverified":
            done.update(success=True)
            del done["error_code"]
            metric["status"] = "unverified"
        elif case == "multiple_calls":
            from copy import deepcopy
            again = deepcopy(events[3:8])
            for e in again:
                if "tool_call_id" in e["data"]:
                    e["data"]["tool_call_id"] = "retry"
            again[1]["data"]["id"] = again[2]["data"]["approval_id"] = "retry-approval"
            events[8:8] = again
            metric["status"] = "multiple_calls"
            del metric["tool_call_id"]
        elif case == "pending":
            events.append(events.pop(7))
            metric["status"] = "pending"
        elif case == "fake_zero":
            metric["value"] = 0
        elif case == "missing_dispatch":
            events.remove(dispatch)
        elif case == "wrong_call":
            metric["tool_call_id"] = "other"
        elif case == "unexpected_source":
            done["source_ids"] = ["extra"]
        elif case == "hidden_card":
            done["business_result"] = {"rows": [{"value": "1"}]}
        elif case == "fake_failure":
            done["success"] = True
        elif case == "unapproved":
            verdict["data"]["decision"] = "deny"
        elif case == "false_complete":
            plan["complete"] = True
        elif case == "missing_start":
            events.remove(start)
        elif case == "revoked":
            h.service.db.execute("UPDATE connections SET enabled=0 WHERE id=?", (h.first,))
        result.update(batch.completion_metadata("settle", plan))
        if case == "bad_note":
            result["business_result"]["rows"][0]["note"] = "other"
    persist(h.service, rid, events)
    if case in {"failed", "denied", "not_called", "unverified", "multiple_calls", "pending", "before_begin"}:
        require_readable_receipt_history(h.service, h.cid, h.owner["id"])
    else:
        with pytest.raises(AppError, match="历史业务结果"):
            require_readable_receipt_history(h.service, h.cid, h.owner["id"])


@pytest.mark.parametrize("case", ["exact", "forged", "moved", "conflict", "unverified", "value_as_unverified"])
def test_query_proof_without_standard_count_projection(history, case):
    h = history
    rid = completed_run(h)
    snapshot = {"id": h.assistant, "connections": h.bindings, "connection_revisions": {h.first: 1}}
    h.service.db.execute("UPDATE runs SET capability_snapshot=? WHERE id=?", (dump(snapshot), rid))
    events = settled(rid, h.first)
    args = events[0]["data"]["arguments"]
    batch = MetricBatch()
    batch.start(rid, args, {args["query_tool"]: SimpleNamespace(server_tool="query", current=lambda: {"revision": 1})})
    query = args["metrics"][0]["query"]
    item = batch.register_call(rid, args["query_tool"], query, "other" if case == "moved" else "count")
    body = {"structuredContent": {"dataset": query["dataset"], "page": 1, "rows": 20, "has_more": False,
            "columns": [{"name": "total", "label": "Total", "type": "number"}], "data": [[0]]}}
    done, result = events[7]["data"], events[-1]["data"]
    if case in {"unverified", "value_as_unverified"}:
        body["structuredContent"]["columns"] = ["total"]
        done.update(batch.scalar_proof(item, body, done))
        if case == "unverified":
            plan = result["metric_batch_receipt"]
            entry = plan["metrics"][0]
            entry.pop("value")
            entry.pop("value_precision")
            entry["status"], plan["complete"] = "unverified", False
            result.update(batch.completion_metadata("settle", plan))
    else:
        if case != "conflict":
            done.pop("business_result")
            done.pop("count_receipt")
        done.update(batch.scalar_proof(item, body, {}))
        if case == "forged":
            result["metric_batch_receipt"]["metrics"][0]["value"] = 88
            result["business_result"]["rows"][0]["value"] = "88"
    persist(h.service, rid, events)
    if case in {"exact", "unverified"}:
        require_readable_receipt_history(h.service, h.cid, h.owner["id"])
    else:
        with pytest.raises(AppError, match="历史业务结果"):
            require_readable_receipt_history(h.service, h.cid, h.owner["id"])


@pytest.mark.parametrize("case", ["repeat", "invalid", "unknown", "hidden_value", "two_plans", "reordered",
                                  "removed_other", "removed_query", "narrowed", "changed_confirmation", "ambiguous"])
def test_recheck_uses_unique_frozen_plan_and_specific_query_grant(history, case):
    h = history
    rid = completed_run(h)
    snapshot = {"id": h.assistant, "connections": h.bindings, "connection_revisions": {h.first: 1}}
    h.service.db.execute("UPDATE runs SET capability_snapshot=? WHERE id=?", (dump(snapshot), rid))
    events = settled(rid, h.first)
    if case in {"repeat", "invalid", "unknown", "hidden_value", "two_plans"}:
        repeat = [{**e, "data": {**e["data"], "tool_call_id": "repeat"}} for e in events[:3]]
        if case != "two_plans":
            failure = repeat[-1]["data"]
            failure.pop("metric_batch_receipt")
            failure.update(success=False, source_ids=[], result_facts={}, error_code="METRIC_BATCH_ALREADY_STARTED")
            if case == "invalid":
                repeat[0]["data"]["arguments"] = {**repeat[0]["data"]["arguments"], "metrics": []}
                failure["error_code"] = "METRIC_BATCH_INVALID"
            if case == "unknown":
                failure["error_code"] = "METRIC_BATCH_SOURCE_CHANGED"
            if case == "hidden_value":
                failure["value"] = 0
        events[8:8] = repeat
    else:
        binding = dict(h.bindings[0], allowed_tools=["describe", "query"])
        if case == "removed_other":
            binding["allowed_tools"] = ["query"]
        elif case == "removed_query":
            binding["allowed_tools"] = ["describe"]
        elif case == "narrowed":
            binding["argument_constraints"] = {"query": {"type": "object"}}
        elif case == "changed_confirmation":
            binding["read_only_confirmations"] = {"query": {"definition_digest": "new"}}
        h.service.db.execute("UPDATE assistants SET connections=? WHERE id=?",
                             (dump([binding, binding] if case == "ambiguous" else [binding]), h.assistant))
    persist(h.service, rid, events)
    if case in {"repeat", "invalid", "reordered", "removed_other"}:
        require_readable_receipt_history(h.service, h.cid, h.owner["id"])
    else:
        with pytest.raises(AppError, match="历史业务结果"):
            require_readable_receipt_history(h.service, h.cid, h.owner["id"])
