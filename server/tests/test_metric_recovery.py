"""Recover the current member's verified count cells without any provider or ERP call."""
import hashlib
import json
from types import SimpleNamespace

import pytest

from app.db import dump, now, uid
from app.huawi_aggregate_receipt import count_result_card
from app.mcp_tools import external_tool_name
from app.metric_recovery import summarize
from app.private_metric_batch import CANONICAL, MetricBatch
from app.runtime import SessionActor
from app.security import AppError
from test_huawi_receipt_resume import history, completed_run  # noqa: F401


def receipts(rid, cid, *, filtered=False, filter_value="north"):
    tool = f"mcp__c{cid}__query"
    alias = external_tool_name(tool)
    query = {"dataset": "equipment", "select": [{"field": "*", "aggregate": "count", "alias": "total"}]}
    if filtered:
        query["filters"] = [{"field": "warehouse", "op": "eq", "value": filter_value}]
    args = {"operation": "begin", "query_tool": alias, "metrics": [{"label": "库存数量", "query": query}]}
    tools = {alias: SimpleNamespace(server_tool="query", current=lambda: {"revision": 1})}
    plan = MetricBatch().execute(rid, args, tools)["structuredContent"]
    events = []

    def add(kind, **data):
        events.append({"id": len(events) + 1, "type": kind, "run_id": rid, "data": data})

    def call(kind, key, name, **data):
        add("tool." + kind, tool_call_id=key, tool_name=name, **data)

    call("started", "freeze", CANONICAL, arguments=args, requires_approval=False, dispatch_tracked=True)
    call("dispatched", "freeze", CANONICAL)
    call("completed", "freeze", CANONICAL, success=True, metric_batch_receipt=plan)
    call("started", "count", tool, arguments=query, requires_approval=True, dispatch_tracked=True)
    add("approval.required", id="approval", run_id=rid, tool_name=tool, arguments=query, status="pending",
        argument_digest=hashlib.sha256(dump(query).encode()).hexdigest())
    add("approval.resolved", approval_id="approval", decision="allow")
    call("dispatched", "count", tool)
    rec = {"dataset": "equipment", "receipt_kind": "tool_reported_count_cells", "returned_aggregate_rows": 1,
           "page_size": 20, "scope_verified": False, "counts": [{**query["select"][0], "value": 0}]}
    if filtered:
        from app.huawi_aggregate_receipt import _filtered_count_request_digest
        rec.update(requested_filter_count=1, request_sha256=_filtered_count_request_digest(query), applied_filters_status="not_reported")
    call("completed", "count", tool, success=True, count_receipt=rec, business_result=count_result_card(rec))
    add("run.completed", status="failed", error_code="MODEL_RATE_LIMITED")
    return events


@pytest.mark.parametrize("mutation", ["ok", "denied", "late_approval", "other_run", "changed_query", "conflict",
                                      "truncated", "synthetic", "discarded", "invalid_provenance", "wrong_revision"])
def test_count_is_bound_to_the_entire_approved_chain(mutation):
    rows = receipts("r", "c")
    if mutation == "denied":
        rows[5]["data"]["decision"] = "deny"
    elif mutation == "late_approval":
        rows[5]["id"], rows[6]["id"] = rows[6]["id"], rows[5]["id"]
        rows.sort(key=lambda e: e["id"])
    elif mutation == "other_run":
        rows[7]["run_id"] = "another-run"
    elif mutation == "changed_query":
        rows[3]["data"]["arguments"] = {**rows[3]["data"]["arguments"], "filters": []}
    elif mutation == "conflict":
        rows[7]["data"]["business_result"]["rows"][0]["total"] = 88
    elif mutation in {"synthetic", "truncated"}:
        rows[7]["data"]["business_result"][mutation] = True
    elif mutation == "discarded":
        rows.insert(-1, {**rows[7], "id": 9, "type": "tool.discarded"})
        rows[-1]["id"] = 10
    def read():
        return summarize(rows, "r", "mcp__cc__query", 2 if mutation == "wrong_revision" else 1,
                         lambda _data: mutation != "invalid_provenance")
    if mutation == "invalid_provenance":
        with pytest.raises(AppError):
            read()
    elif mutation in {"other_run", "wrong_revision"}:
        assert read() is None
    elif mutation == "ok":
        assert "库存数量：0" in read() and "多项汇总未完成" in read()
    else:
        assert "库存数量：未取得" in read()


def test_actor_commits_source_bound_answer_without_model_or_second_query(history):
    service, cid = history.service, history.cid
    user = history.owner
    source = completed_run(history)
    service.db.execute("UPDATE conversations SET runtime_type='harness' WHERE id=?", (cid,))
    assistant = service.usable_assistant(history.assistant, user)
    bindings = json.loads(assistant["connections"])
    snapshot = {"id": history.assistant, "connections": bindings, "connection_revisions": {history.first: 1}}
    service.db.execute("UPDATE runs SET status='failed',error_code='MODEL_RATE_LIMITED',capability_snapshot=? WHERE id=?",
                       (dump(snapshot), source))
    for row in receipts(source, history.first):
        service.db.event(source, row["type"], row["data"])
    target, answer = completed_run(history), uid()
    meta = {"recovery_mode": "answer_only", "recovery_run_id": source}
    service.db.execute("INSERT INTO messages(id,conversation_id,role,text,created_at) VALUES(?,?,'assistant','',?)",
                       (answer, cid, now()))
    service.db.execute("UPDATE runs SET status='queued',execution_meta=?,assistant_message_id=? WHERE id=?", (dump(meta), answer, target))
    service.db.execute("UPDATE conversations SET active_run_id=? WHERE id=?", (target, cid))
    actor = object.__new__(SessionActor)
    actor.service, actor.conversation_id = service, cid
    actor.current_run_id = target
    service.db.execute("UPDATE connections SET revision=revision+1 WHERE id=?", (history.first,))
    with pytest.raises(AppError):
        actor._recover_metric_counts(target)
    assert service.require("messages", answer)["text"] == ""
    service.db.execute("UPDATE connections SET revision=revision-1 WHERE id=?", (history.first,))
    assert actor._recover_metric_counts(target) is True
    assert actor._recover_metric_counts(target) is False
    assert service.require("messages", answer)["text"].count("库存数量：0") == 1
    assert service.require("runs", source)["status"] == "failed"
    assert json.loads(service.require("runs", target)["usage"])["model_call_count"] == 0
    assert [e["type"] for e in service.db.all("SELECT type FROM events WHERE run_id=?", (target,))].count("tool.started") == 0


def test_normal_member_continue_button_reaches_receipts_without_connecting_a_runtime(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.config import Settings
    from app.main import create_app
    from test_api import PASSWORD, login, poll

    def forbidden_runtime(*args):
        pytest.fail("Receipt recovery must finish before starting the model or MCP runtime")
    monkeypatch.setenv("AGENT_KNOWLEDGE_EMBEDDING_MODEL", "local-lexical-v1")
    settings = Settings(data_dir=tmp_path, provider_settings="", model="synthetic", runtime_type="harness",
                        origins=("http://testserver",), mcp_hosts=("127.0.0.1",))
    with TestClient(create_app(settings, runtime_factory=forbidden_runtime)) as client:
        service, manager = client.app.state.service, client.app.state.manager
        owner = service.create_user({"username": "trial-member", "display_name": "会员", "role": "member", "password": PASSWORD})
        login(client, "trial-member")
        connection = service.save_connection({"name": "Fixture data", "scope": "private", "url": "http://127.0.0.1:18999/mcp"}, user=owner)
        cid = connection["id"]
        service.db.execute("UPDATE connections SET status='connected',tools=? WHERE id=?",
                           (dump([{"name": "query", "inputSchema": {"type": "object"}}]), cid))
        response = client.post("/api/v1/assistants", json={"name": "业务查询", "scope": "private",
                               "connections": [{"connection_id": cid, "allowed_tools": ["query"], "auto_approved_tools": []}]})
        assert response.status_code == 201, response.text
        conv = client.post("/api/v1/conversations", json={"assistant_id": response.json()["id"]}).json()["id"]
        first, _ = service.prepare_run(conv, {"text": "请查询库存数量", "file_ids": [], "client_request_id": uid()}, owner)
        source = first["run_id"]
        for row in receipts(source, cid)[:-1]:
            service.db.event(source, row["type"], row["data"])
        manager.finish(source, "failed", "模型服务正在限流", error_code="MODEL_RATE_LIMITED")
        assert client.get(f"/api/v1/runs/{source}").json()["recovery"]["mode"] == "answer_only"
        resume = client.post(f"/api/v1/conversations/{conv}/messages",
                             json={"text": "继续整理上一轮已有的结果", "file_ids": [], "client_request_id": uid(),
                                   "recovery_run_id": source})
        assert resume.status_code == 202, resume.text
        recovered = poll(client, resume.json()["run_id"])
        assert recovered["status"] == "succeeded", recovered
        assert recovered["usage"]["model_call_count"] == 0
        events = service.db.events(recovered["id"], 0)
        text = "".join(e["data"]["text"] for e in events if e["type"] == "message.delta")
        assert "库存数量：0" in text and "多项汇总未完成" in text
        assert not any(e["type"].startswith("tool.") for e in events)
        assert client.get(f"/api/v1/runs/{source}").json()["status"] == "failed"


def test_filtered_count_keeps_its_request_digest_and_range_qualification():
    events = receipts("r", "c", filtered=True)
    def answer():
        return summarize(events, "r", "mcp__cc__query", 1, lambda _: True)
    assert "库存数量：0" in answer() and "筛选范围未核实" in answer()
    events[7]["data"]["count_receipt"]["request_sha256"] = "wrong-query"
    assert "库存数量：未取得可核实的数量" in answer()

@pytest.mark.parametrize("legacy", [False, True])
def test_unicode_filtered_plan_recovery_preserves_exact_legacy_or_current_proof(legacy):
    from app.private_metric_batch import canonical_query
    events = receipts("r","c",filtered=True,filter_value="合成区域甲")
    query = events[0]["data"]["arguments"]["metrics"][0]["query"]
    metric = events[2]["data"]["metric_batch_receipt"]["metrics"][0]
    current = metric["query_sha256"]
    previous = hashlib.sha256(canonical_query(query).encode()).hexdigest()
    assert current != previous
    if legacy:
        metric["query_sha256"] = previous
    def answer():
        return summarize(events,"r","mcp__cc__query",1,lambda _: True)
    assert "库存数量：0" in answer()
    metric["query_sha256"] = "f" * 64
    assert answer() is None

@pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), "\ud800"])
def test_malformed_historical_filter_is_rejected_without_exception(bad_value):
    events = receipts("r", "c", filtered=True)
    events[0]["data"]["arguments"]["metrics"][0]["query"]["filters"][0]["value"] = bad_value
    assert summarize(events, "r", "mcp__cc__query", 1, lambda _: True) is None

@pytest.mark.parametrize("bad_metric", [None, [], "invalid", 1])
def test_malformed_metric_record_is_rejected_without_exception(bad_metric):
    events = receipts("r", "c", filtered=True)
    events[2]["data"]["metric_batch_receipt"]["metrics"][0] = bad_metric
    assert summarize(events, "r", "mcp__cc__query", 1, lambda _: True) is None

@pytest.mark.parametrize("value", ["合成区域甲", "合成区域😀"])
def test_new_and_legacy_writer_receipts_match_the_exact_query(value):
    from app.huawi_aggregate_receipt import query_receipt_digest
    from app.private_metric_batch import canonical_query
    events = receipts("r", "c", filtered=True, filter_value=value)
    query = events[0]["data"]["arguments"]["metrics"][0]["query"]
    metric = events[2]["data"]["metric_batch_receipt"]["metrics"][0]
    new = query_receipt_digest(query)
    old = hashlib.sha256(canonical_query(query).encode("utf-8")).hexdigest()
    assert old != new
    for digest in (old, new):
        metric["query_sha256"] = digest
        assert "库存数量：0" in summarize(events, "r", "mcp__cc__query", 1, lambda _: True)
    query["filters"][0]["value"] = value + "-different"
    assert summarize(events, "r", "mcp__cc__query", 1, lambda _: True) is None
