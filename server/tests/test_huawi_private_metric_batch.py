"""Private member Skill registration and receipt settlement through the actual host and a loopback MCP."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.harness_runtime import HarnessRuntime
from app.huawi_receipt_resume import require_readable_receipt_history
from app.main import create_app
from app.mcp_tools import external_tool_name
from app.private_metric_batch import NAME, MetricBatch, definition, reported_scalar
from app.runtime import SessionActor
from app.security import AppError
from test_api import FakeRuntime
from test_harness_mcp_tools import mcp_server, pending_approval, SYNTHETIC_CREDENTIAL


def query(dataset, filters=None):
    return {"dataset": dataset, "select": [{"field": "*", "aggregate": "count", "alias": "qty"}],
            "filters": filters or [], "include_total": True}


def scalar(dataset, n):
    return {"dataset": dataset, "columns": [{"name": "qty", "label": "count", "type": "integer"}],
            "data": [[n]], "page": 1, "rows": 20, "total": 1, "has_more": False}


def test_private_member_registration_and_manual_queries(tmp_path, monkeypatch, mcp_server):
    monkeypatch.setenv("AGENT_KNOWLEDGE_EMBEDDING_MODEL", "local-lexical-v1")
    settings = Settings(data_dir=tmp_path, provider_settings="", model="synthetic", runtime_type="harness",
                        approval_seconds=15, origins=("http://testserver",), mcp_hosts=("127.0.0.1",))
    mcp_server.tools = [{"name": "query", "description": "Synthetic read", "inputSchema": {"type": "object",
                         "properties": {"dataset": {"enum": ["ledger", "orders", "unapproved"]}}},
                         "annotations": {"readOnlyHint": True}}]
    app = create_app(settings, runtime_factory=FakeRuntime)
    markdown = (Path(__file__).resolve().parents[2] / "examples/huawi-metric-batch/SKILL.md").read_text()
    with TestClient(app) as client:
        service = app.state.service
        owner = service.create_user({"username": "huawei-qa", "display_name": "QA", "role": "member",
                                     "password": "fixture-member-pass-1234"})
        other = service.create_user({"username": "other-qa", "display_name": "Other", "role": "member",
                                     "password": "fixture-member-pass-1234"})
        def login(username):
            assert client.post("/api/v1/auth/login", json={"username": username,
                               "password": "fixture-member-pass-1234"}).status_code == 200
        login(owner["username"])
        response = client.post("/api/v1/skills/import", json={"markdown": markdown, "scope": "private"})
        assert response.status_code == 201, response.text
        skill = response.json()
        assert skill["owner_id"] == owner["id"] and skill["scope"] == "private"
        login(other["username"])
        assert all(item["id"] != skill["id"] for item in client.get("/api/v1/skills").json())
        login(owner["username"])
        connection = service.save_connection({"name": "Loopback", "url": mcp_server.url,
            "auth_type": "bearer", "credential": SYNTHETIC_CREDENTIAL, "scope": "private"}, user=owner)
        assert asyncio.run(service.test_connection(connection["id"], user=owner))["status"] == "connected"
        resp = client.post("/api/v1/assistants", json={"name": "Private batch test", "scope": "private",
             "skill_ids": [skill["id"]], "connections": [{"connection_id": connection["id"],
             "allowed_tools": ["query"], "auto_approved_tools": []}]})
        assert resp.status_code == 201, resp.text
        aid = resp.json()["id"]
        assert skill["id"] in [row["id"] for row in client.get(f"/api/v1/assistants/{aid}/skills").json()]
        alias = external_tool_name(f"mcp__c{connection['id']}__query")
        actor = SessionActor.__new__(SessionActor)
        actor.service, actor.cancelled = service, False
        actor.manager = SimpleNamespace(service=service, approvals={}, context_requests={}, maintenance_busy=lambda _: False)
        def prepare(selected, assistant_id=aid):
            cid = service.create_conversation({"assistant_id": assistant_id, "title": "QA", "permission_mode": "manual"}, owner)["id"]
            run, _ = service.prepare_run(cid, {"text": "Two counts", "file_ids": [], "skill_ids": selected,
                                               "client_request_id": "batch-receipt"}, owner)
            actor.current_run_id, actor.conversation_id = run["run_id"], cid
            service.db.execute("UPDATE runs SET status='running' WHERE id=?", (run["run_id"],))
            rt = HarnessRuntime(service, cid, service.runtime_config(cid), actor.approve, actor.emit)
            rt.current_run = service.require("runs", run["run_id"])
            actor.runtime = rt
            return rt
        unbound = service.save_assistant({"name":"Other private assistant", "scope":"private",
                          "connections":[{"connection_id":connection["id"],"allowed_tools":["query"],"auto_approved_tools":[]}]},user=owner)
        assert NAME not in {item["name"] for item in prepare([], unbound["id"]).bridge.definitions()}
        assert NAME in {item["name"] for item in prepare([skill["id"]]).bridge.definitions()}
        rt = prepare([])
        assert [s["id"] for s in json.loads(rt.current_run["skill_snapshots"])] == [skill["id"]]
        assert json.loads(service.require("messages",rt.current_run["message_id"])["skills"]) == []
        assert {NAME, alias} <= {item["name"] for item in rt.bridge.definitions()}
        metrics = [{"label": "Zero in period", "query": query("ledger", [{"field":"month","op":"eq","value":"2026-06"}])},
                   {"label": "Purchase", "query": query("orders")},
                   {"label": "Unapproved", "query": query("unapproved")}]
        def invoke(name, key, args):
            return rt.bridge.invoke({"schema": "workspace-tool/v1", "sessionId": rt.session_id,
                                     "callId": key, "toolName": name, "arguments": args})
        async def decide(key, args, decision):
            task = asyncio.create_task(invoke(alias, key, args))
            approval = await pending_approval(SimpleNamespace(service=service, actor=actor))
            assert approval["tool_name"] == f"mcp__c{connection['id']}__query"
            if key == "ok-0":
                assert json.loads(approval["arguments"]) == metrics[0]["query"]
            service.db.execute("UPDATE approvals SET decided_by=? WHERE id=?", (owner["id"], approval["id"]))
            actor.manager.approvals[approval["id"]].set_result(decision)
            return await asyncio.wait_for(task, 8)
        async def scenario():
            plan = await invoke(NAME, "plan", {"operation":"begin", "query_tool":alias, "metrics":metrics})
            assert plan["structuredContent"]["complete"] is False and mcp_server.calls == []
            mcp_server.structured_override = scalar("ledger", 0)
            assert not (await decide("first", metrics[0]["query"], "allow")).get("is_error")
            mcp_server.fail = True
            assert (await decide("second", metrics[1]["query"], "allow"))["is_error"] is True
            assert (await decide("third", metrics[2]["query"], "deny"))["is_error"] is True
            settled = (await invoke(NAME, "settle", {"operation":"settle"}))["structuredContent"]
            assert settled["complete"] is False
            assert [m["status"] for m in settled["metrics"]] == ["returned","failed","failed"]
            assert settled["metrics"][0]["value"] == 0 and "value" not in settled["metrics"][1]
            assert settled["metrics"][0]["tool_call_id"] != settled["metrics"][1]["tool_call_id"]
            assert [call["arguments"] for call in mcp_server.calls] == [m["query"] for m in metrics[:2]]
            events = service.db.events(actor.current_run_id, 0)
            completions = [e["data"] for e in events if e["type"] == "tool.completed"
                           and "metric_batch_receipt" in e["data"]]
            assert len(completions) == 2 and "business_result" not in completions[0]
            assert completions[1]["metric_batch_receipt"] == settled
            card = completions[1]["business_result"]
            assert card["title"] == "本次指标" and card["complete"] is False
            assert [row["value"] for row in card["rows"]] == ["0", None, None]
            assert [row["status"] for row in card["rows"]] == ["已取得", "未取齐", "未取齐"]
            assert [row["note"] for row in card["rows"]][1:] == ["查询未成功，未取得数值", "本次查询未获批准"]
        asyncio.run(scenario())
        require_readable_receipt_history(service, actor.conversation_id, owner["id"])

        rt = prepare([])
        async def invalid_planned_count():
            invalid = query("outside_discovered_catalog")
            plan = {"operation": "begin", "query_tool": alias,
                    "metrics": [{"label": "Unsupported dataset", "query": invalid}]}
            planned, = (await invoke(NAME, "invalid-plan", plan))["structuredContent"]["metrics"]
            assert planned["status"] == "not_called"
            previous_calls = len(mcp_server.calls)
            result = await invoke(alias, "invalid-query", invalid)
            assert result["is_error"] is True
            events = service.db.events(actor.current_run_id, 0)
            rejection, = [e["data"] for e in events if e["type"] == "tool.completed"
                          and e["data"].get("error_code") == "HARNESS_ARGUMENTS_INVALID"]
            assert rejection["error_stage"] == "argument_validation"
            assert not service.db.all("SELECT id FROM approvals WHERE run_id=?", (actor.current_run_id,))
            assert len(mcp_server.calls) == previous_calls
            settled = (await invoke(NAME, "invalid-settle", {"operation": "settle"}))["structuredContent"]
            metric, = settled["metrics"]
            assert settled["complete"] is False and metric["status"] == "not_called"
            assert "tool_call_id" not in metric and "value" not in metric
        asyncio.run(invalid_planned_count())
        require_readable_receipt_history(service, actor.conversation_id, owner["id"])

        rt = prepare([])
        async def complete_batch():
            mcp_server.fail = False
            metrics[0]["query"]["include_total"] = False
            amount_query = {"dataset":"orders","filters":[],
                            "select":[{"field":"amount","aggregate":"sum","alias":"qty"}]}
            wanted = [metrics[0], {"label":"Amount", "query":amount_query}]
            await invoke(NAME, "new-plan", {"operation":"begin", "query_tool":alias, "metrics":wanted})
            for index, metric in enumerate(wanted):
                mcp_server.structured_override = scalar(metric["query"]["dataset"], 12.34 if index else 0)
                if index:
                    mcp_server.structured_override["columns"][0].update(type="decimal", label="sum(金额)")
                sent = dict(metric["query"])
                if index == 0:
                    del sent["include_total"]
                assert not (await decide(f"ok-{index}", sent, "allow")).get("is_error")
            assert mcp_server.calls[-2]["arguments"] == metrics[0]["query"]
            settled = (await invoke(NAME, "new-settle", {"operation":"settle"}))["structuredContent"]
            assert settled["complete"] is True
            assert [item["value"] for item in settled["metrics"]] == [0, "12.34"]
            assert settled["metrics"][1]["value_precision"] == "upstream_text_decimal_literal"
            assert all(item["query_sha256"] and item["tool_call_id"] for item in settled["metrics"])
            restored = [e["data"] for e in service.db.events(actor.current_run_id, 0)
                        if e["type"] == "tool.started" and e["data"].get("restored_plan_fields")]
            assert len(restored) == 1 and restored[0]["arguments"] == metrics[0]["query"]
            cards = [e["data"]["business_result"] for e in service.db.events(actor.current_run_id, 0)
                     if e["type"] == "tool.completed" and "metric_batch_receipt" in e["data"]
                     and "business_result" in e["data"]]
            assert len(cards) == 1 and cards[0]["complete"] is True
            assert [r["value"] for r in cards[0]["rows"]] == ["0", "12.34"]
            assert [r["metric"] for r in cards[0]["rows"]] == ["Zero in period", "Amount"]
        asyncio.run(complete_batch())
        require_readable_receipt_history(service, actor.conversation_id, owner["id"])
        # A bad projection must not poison the next turn or reissue the query.
        with monkeypatch.context() as patch:
            original = rt.bridge.metric_batch.completion_metadata
            def corrupt(operation, receipt):
                data = original(operation, receipt)
                data["business_result"]["rows"][0]["value"] = "9001"
                return data
            patch.setattr(rt.bridge.metric_batch, "completion_metadata", corrupt)
            calls = len(mcp_server.calls)
            assert asyncio.run(invoke(NAME, "bad-projection", {"operation": "settle"}))["is_error"]
            assert len(mcp_server.calls) == calls
            last = service.db.events(actor.current_run_id, 0)[-1]["data"]
            assert last["error_code"] == "BUSINESS_RECEIPT_UNVERIFIED" and "business_result" not in last
            patch.setattr(rt.bridge.metric_batch, "completion_metadata", lambda op, receipt: {"metric_batch_receipt": receipt})
            assert asyncio.run(invoke(NAME, "missing-card", {"operation": "settle"}))["is_error"]
            assert len(mcp_server.calls) == calls
            require_readable_receipt_history(service, actor.conversation_id, owner["id"])
        updated = service.db.execute(
            "UPDATE events SET data=json_set(data,'$.metric_scalar_sha256','invalid') "
            "WHERE run_id=? AND type='tool.completed' AND json_type(data,'$.metric_scalar_sha256')='text'",
            (actor.current_run_id,))
        assert updated.rowcount == 1
        with pytest.raises(AppError) as denied:
            require_readable_receipt_history(service, actor.conversation_id, owner["id"])
        assert denied.value.status == 409


def test_batch_definition_and_freeze_reject_grouped_queries_but_keep_independent_scalars():
    schema = definition(["source"])
    description = schema["description"]
    for term in ("多个", "独立", "单值", "group_by", "分组", "明细", "query", "complete"):
        assert term in description
    assert "group_by" in schema["input_schema"]["properties"]["metrics"]["description"]

    tools = {"source": SimpleNamespace(server_tool="query", current=lambda: {"revision": 1})}
    batch = MetricBatch()
    grouped = query("orders", [{"field": "active", "op": "eq", "value": "Y"}])
    grouped["group_by"] = ["region"]
    with pytest.raises(AppError) as error:
        batch.start("run", {"operation": "begin", "query_tool": "source",
                            "metrics": [{"label": "按区域", "query": grouped}]}, tools)
    assert error.value.code == "METRIC_BATCH_INVALID"
    assert "group_by" in error.value.message and "query" in error.value.message
    assert not batch.metrics

    # The same data source can still be used for one independent scalar each.
    batch.start("run", {"operation": "begin", "query_tool": "source", "metrics": [
        {"label": "总数", "query": query("orders")},
        {"label": "有效数", "query": query("orders", [{"field": "active", "op": "eq", "value": "Y"}])},
    ]}, tools)
    assert len(batch.metrics) == 2


def test_only_restore_a_frozen_count_switch_on_its_own_run_and_connection():
    request = query("items", [{"field":"active","op":"eq","value":"Y"}])
    del request["include_total"]
    frozen = {**request, "include_total": False}
    batch = MetricBatch()
    tools = {"source": SimpleNamespace(server_tool="query", current=lambda: {"revision": 1})}
    batch.start("one", {"operation":"begin","query_tool":"source","metrics":[{"label":"items","query":frozen}]}, tools)
    assert batch.planned_count_arguments("one", "source", request) == frozen
    for rid, source, args in [("two","source",request),("one","other",request),
                              ("one","source",{**request, "filters":[]}), ("one","source",{**request, "page":1}),
                              ("one","source",{**request,"include_total":True})]:
        assert batch.planned_count_arguments(rid, source, args) is args
    # A deliberately absent switch is its own exact plan, even if a second plan
    # differs only by the explicit false switch.
    batch.start("two", {"operation":"begin","query_tool":"source","metrics":[
        {"label":"implicit","query":request},{"label":"explicit","query":frozen}]}, tools)
    assert batch.planned_count_arguments("two", "source", request) is request


def test_binding_duplicates_cross_run_and_result_shape():
    batch = MetricBatch()
    spec = query("ledger", [{"field":"month","op":"eq","value":"2026-06"}])
    revision = {"revision": 2}
    tools = {"source": SimpleNamespace(server_tool="query", current=lambda: revision)}
    args = {"operation":"begin","query_tool":"source","metrics":[{"label":"amount","query":spec}]}
    batch.execute("one", args, tools)
    for wrong in [("two","source",spec),("one","another",spec),("one","source",query("ledger")),
                  ("one","source",{**spec,"rows":7})]:
        assert batch.register_call(*wrong, "call") is None
    with pytest.raises(AppError):
        batch.execute("one",args,tools)
    body = {"structuredContent":scalar("ledger",0)}
    m = batch.register_call("one","source",spec,"unique")
    batch.finish_call(m,True,body)
    assert batch.execute("one",{"operation":"settle"},tools)["structuredContent"]["complete"] is True
    assert batch.register_call("one","source",spec,"duplicate") is None
    recovered = batch.execute("one",{"operation":"settle"},tools)["structuredContent"]
    assert recovered["metrics"][0]["status"] == "multiple_calls" and recovered["complete"] is False
    assert "value" not in recovered["metrics"][0] and "tool_call_id" not in recovered["metrics"][0]
    revision["revision"] += 1
    with pytest.raises(AppError, match="版本已变化"):
        batch.execute("one",{"operation":"settle"},tools)
    for change in [{"dataset":"other"},{"data":[[True]]},{"data":[[None]]},{"has_more":True},{"total":2},
                   {"page":2},{"truncated":True},{"data":[[3,4]]},{"columns":[{"name":"wrong","label":"x","type":"integer"}]}]:
        assert reported_scalar(spec,{"structuredContent":{**body["structuredContent"],**change}}) is None

def test_native_shape_decimal_witness_and_sixteen_limit():
    tools = {"source": SimpleNamespace(server_tool="query", current=lambda: {"revision":1})}
    wanted = [{"label":str(i), "query":query("d" + str(i))} for i in range(16)]
    batch = MetricBatch()
    batch.execute("one",{"operation":"begin","query_tool":"source","metrics":wanted},tools)
    with pytest.raises(AppError):
        batch.execute("too-many",{"operation":"begin","query_tool":"source","metrics":[*wanted,wanted[0]]},tools)
    spec = {"dataset":"amounts","select":[{"field":"amount","aggregate":"sum","alias":"qty"}], "filters":[]}
    for run, raw, expected in [("preserved","12.3400",("12.3400","upstream_text_decimal_literal")),
                               ("decoded",None,("12.34","sdk_decoded_number")),
                               ("conflict","12.340000000000000000001",None)]:
        args = {"operation":"begin","query_tool":"source","metrics":[{"label":"Amount","query":spec}]}
        batch.execute(run,args,tools)
        metric = batch.register_call(run,"source",spec,"unique")
        structured = scalar("amounts",12.34)
        structured["columns"][0].update(type="decimal", label="sum(金额)")
        blocks = [] if raw is None else [{"type":"text","text":json.dumps(structured).replace("12.34",raw)}]
        body = {"structuredContent":structured,"content":blocks}
        metric.observe_raw_scalar(body)
        batch.finish_call(metric, True, body)
        result = batch.execute(run,{"operation":"settle"},tools)["structuredContent"]
        if expected is None:
            assert result["complete"] is False and "value" not in result["metrics"][0]
        else:
            got = result["metrics"][0]
            assert result["complete"] is True and (got["value"],got["value_precision"]) == expected


def test_settle_accepts_only_equivalent_restatements_of_the_frozen_plan():
    from copy import deepcopy

    tools = {"source": SimpleNamespace(server_tool="query", current=lambda: {"revision": 7})}
    batch = MetricBatch()
    metrics = [{"label": "current", "query": query("ledger", [{"field":"month","op":"eq","value":1}])},
               {"label": "orders", "query": query("orders")}]
    batch.execute("run", {"operation":"begin", "query_tool":"source", "metrics":metrics}, tools)
    for n, item in enumerate(metrics):
        metric = batch.register_call("run", "source", item["query"], str(n))
        batch.finish_call(metric, True, {"structuredContent": scalar(item["query"]["dataset"], n)})
    minimal = {"operation": "settle"}
    initial = batch.execute("run", minimal, tools)["structuredContent"]
    for echo in ({"query_tool":"source"}, {"metrics":list(reversed(metrics))},
                 {"query_tool":"source", "metrics":metrics}):
        assert batch.execute("run", {**minimal, **echo}, tools)["structuredContent"] == initial
    altered = deepcopy(metrics)
    altered[0]["query"]["filters"][0]["value"] = True  # JSON true and 1 are different.
    relabeled = deepcopy(metrics)
    relabeled[0]["label"] = "replacement"
    for extra in ({"query_tool":"other"}, {"query_tool":None}, {"metrics":None},
                  {"metrics":altered}, {"metrics":relabeled}, {"metrics":metrics[:1]},
                  {"metrics":[metrics[0], metrics[0]]}, {"metrics":[*metrics, metrics[0]]},
                  {"metrics":[{**metrics[0],"value":30}, metrics[1]]}, {"anything":True}):
        with pytest.raises(AppError) as error:
            batch.execute("run", {**minimal, **extra}, tools)
        assert error.value.code == "METRIC_BATCH_INVALID"
    with pytest.raises(AppError) as error:
        batch.execute("other-run", {**minimal,"query_tool":"source","metrics":metrics}, tools)
    assert error.value.code == "METRIC_BATCH_INVALID"
    assert batch.execute("run", minimal, tools)["structuredContent"] == initial


@pytest.mark.parametrize("value", ["north", "合成区域甲", "合成区域😀"])
def test_batch_and_count_receipts_share_filtered_query_digest(value):
    import hashlib
    from app.huawi_aggregate_receipt import project_count_receipt
    spec = query("ledger", [{"field":"region","op":"eq","value":value}])
    tools = {"source": SimpleNamespace(server_tool="query", current=lambda: {"revision":1})}
    batch = MetricBatch()
    args = {"operation":"begin","query_tool":"source","metrics":[{"label":"count","query":spec}]}
    plan = batch.execute("run", args, tools)["structuredContent"]
    result = {"structuredContent":scalar("ledger",0)}
    count = project_count_receipt(spec, result)
    expected = hashlib.sha256(json.dumps(spec,ensure_ascii=True,sort_keys=True,separators=(",",":"),allow_nan=False).encode("ascii")).hexdigest()
    assert count["request_sha256"] == plan["metrics"][0]["query_sha256"] == expected
    metric = batch.register_call("run","source",spec,"query-call")
    batch.finish_call(metric,True,result)
    settled = batch.execute("run",{"operation":"settle"},tools)["structuredContent"]
    assert settled["complete"] and settled["metrics"][0]["query_sha256"] == expected
    assert settled["metrics"][0]["value"] == 0
    changed = {**spec,"filters":[{"field":"region","op":"eq","value":value+"-other"}]}
    assert project_count_receipt(changed,result)["request_sha256"] != expected

def test_lossy_plan_cannot_freeze_or_replace_full_conditions():
    tools = {"q": SimpleNamespace(server_tool="query", current=lambda: {"revision": 1})}
    batch = MetricBatch()
    ids = list(range(101))
    body = {"operation": "begin", "query_tool": "q", "metrics": [
        {"label": "IDs", "query": query("orders", [{"field": "code", "op": "in", "value": ids}])}]}
    with pytest.raises(AppError) as exc:
        batch.start("r", body, tools)
    assert exc.value.code == "METRIC_BATCH_ARGUMENTS_TRUNCATED"
    assert not batch.metrics and len(ids) == 101
    ids.pop()
    batch.start("r", body, tools)
    assert next(iter(batch.metrics.values())).query["filters"][0]["value"] == ids
