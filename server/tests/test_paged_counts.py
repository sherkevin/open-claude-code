import asyncio
import copy
import json

import pytest

from app.paged_counts import PagedCounts, count_plan
import test_huawi_aggregate_runtime as aggregate
from test_harness_mcp_tools import completed, mcp_server


QUERY = {"dataset": "case_list", "filters": [{"field": "doc_key", "op": "not_null"}], "select": [
    {"field": "*", "aggregate": "count", "alias": "records"},
    {"field": "doc_key", "aggregate": "count_distinct", "alias": "codes"}]}


def page(query, values, more, total=None):
    data = {"dataset": query["dataset"], "columns": [{"name": "doc_key", "label": "Document key", "type": "string"}],
            "data": [[v] for v in values], "page": query["page"], "rows": query["rows"], "has_more": more}
    if total is not None:
        data["total"] = total
    return {"content": [], "structuredContent": data}


@pytest.mark.parametrize("deny_last", [False, True])
def test_real_bridge_approval_route_and_count_fallback(tmp_path, monkeypatch, mcp_server, deny_last):
    tool = copy.deepcopy(aggregate.COUNT_TOOL)
    props = tool["inputSchema"]["properties"]
    props["select"]["items"]["required"] = ["field"]
    props["filters"] = {"type": "array", "items": {"type": "object"}}
    props["order_by"] = {"type": "array", "items": {"type": "object"}}
    props["page"]["maximum"] = 100
    monkeypatch.setattr(aggregate, "COUNT_TOOL", tool)
    system = aggregate._build_count_system(tmp_path, monkeypatch, mcp_server, automatic=not deny_last)
    def invoke(call, args):
        request = aggregate.count_request(system, args)
        request["callId"] = call
        async def run():
            task = asyncio.create_task(system.runtime.bridge.invoke(request))
            if deny_last:
                calls_before = len(system.server.calls)
                approval = await aggregate.pending_approval(system)
                assert len(system.server.calls) == calls_before
                system.service.db.execute(
                    "UPDATE approvals SET decided_by=?,decision_source='user' WHERE id=?",
                    (system.owner["id"], approval["id"]))
                system.actor.manager.approvals[approval["id"]].set_result("deny" if call == "read-2" else "allow")
            return await asyncio.wait_for(task, 10)
        return asyncio.run(run())
    try:
        system.server.failure_payload = {"code": "QUERY_NOT_SUPPORTED", "request_id": "da6fb9dd-b6d5-44ef-83b6-58c860be9482"}
        failure = invoke("refused", QUERY)
        assert failure["is_error"] and any("下一页参数" in block["text"] for block in failure["content"])
        assert completed(system)["upstream_error"]["code"] == "QUERY_NOT_SUPPORTED"
        assert len(system.server.calls) == 1  # A refusal sends no implicit network requests.
        system.server.failure_payload = None
        plan = count_plan(QUERY)
        keys = ["DOC-" + str(n).zfill(4) for n in range(384)]
        for number, values, more in [(1, keys[:200], True), (2, keys[200:], False)]:
            args = plan.arguments(number, 200)
            system.server.structured_override = page(args, values, more, 384)["structuredContent"]
            reply = invoke("read-" + str(number), args)
            event = completed(system)
            if deny_last and number == 2:
                assert reply["is_error"] and not event["success"]
                assert "paged_count_receipt" not in event and "business_result" not in event
                break
            assert event["success"] and "DOC-" not in json.dumps(reply)
            if more:
                assert "paged_count_receipt" not in event and "business_result" not in event
            else:
                assert event["business_result"]["rows"] == [{"records": 384, "codes": 384}]
                assert event["paged_count_receipt"]["pages"] == 2
                assert event["paged_count_receipt"]["snapshot_verified"] is False
                assert "DOC-" not in json.dumps(event)
        assert len(system.server.calls) == (2 if deny_last else 3)
    finally:
        system.service.db.close()


def test_raw_complete_page_uses_actual_distinct_cells():
    state = PagedCounts()
    state.refused("scope", QUERY, "refusal")
    args = count_plan(QUERY).arguments(1, 1000)
    values = ["K" + str(i) for i in range(384)] + ["K1", "K10"]
    _, meta, _ = state.observe("scope", args, page(args, values, False, len(values)), "final")
    assert meta["business_result"]["rows"] == [{"records": 386, "codes": 384}]


def test_continuation_preserves_optional_total_and_rejects_incomplete_aggregate_requests():
    for wrong in ({"page": 2}, {"page": True}, {"rows": 0}, {"group_by": False}, {"include_total": 1}):
        assert count_plan({**QUERY, **wrong}) is None
    for total_option in (None, False, True):
        counts = PagedCounts()
        counts.refused("scope", QUERY, "rejected")
        example = count_plan(QUERY).arguments(1, 2)
        if total_option is None:
            del example["include_total"]
        else:
            example["include_total"] = total_option
        _, _, pending = counts.observe("scope", example, page(example, ["A", "B"], True), "first")
        assert pending.arguments(2, 2) == dict(example, page=2)


@pytest.mark.parametrize("last_values,expected", [
    (["B", "B", "C"], {"records": 6, "codes": 3}),
    (["A", "B", "B"], None),  # Whole first page delivered again with a new page number.
    (["B", "B", "B"], None),  # No observable progress beyond the previous maximum.
])
def test_distinct_key_across_page_boundary(last_values, expected):
    counts = PagedCounts()
    counts.refused("scope", QUERY, "refused")
    plan = count_plan(QUERY)
    first, second = plan.arguments(1, 3), plan.arguments(2, 3)
    _, _, next_page = counts.observe("scope", first, page(first, ["A", "B", "B"], True, 6), "first")
    counts.commit("scope", next_page)
    _, metadata, _ = counts.observe("scope", second, page(second, last_values, False, 6), "last")
    if expected is None:
        assert not metadata
    else:
        assert metadata["business_result"]["rows"] == [expected]
        assert metadata["paged_count_receipt"]["snapshot_verified"] is False


@pytest.mark.parametrize("fault", ["missing_first", "changed_total", "duplicate_page", "changed_size", "overlap", "wrong_column", "partial", "same_page_renumbered"])
def test_incomplete_or_ambiguous_pages_never_complete(fault):
    counts = PagedCounts()
    counts.refused("scope", QUERY, "rejected")
    plan = count_plan(QUERY)
    first, second = plan.arguments(1, 2), plan.arguments(2, 2)
    if fault != "missing_first":
        _, _, next_plan = counts.observe("scope", first, page(first, ["A", "B"], True, 4), "page1")
        counts.commit("scope", next_plan)
    if fault == "changed_size":
        second["rows"] = 3
    if fault == "duplicate_page":
        second["page"] = 1
    vals = ["A", "B"] if fault == "same_page_renumbered" else ["A", "D"] if fault == "overlap" else ["C", "D"]
    body = page(second, vals, False, 5 if fault == "changed_total" else 4)
    if fault == "wrong_column":
        body["structuredContent"]["columns"][0]["name"] = "other"
    if fault == "partial":
        body["structuredContent"]["data"].pop()
    _, meta, staged = counts.observe("scope", second, body, "bad")
    assert not meta and staged is None


def test_no_plan_scope_or_filter_isolation_and_failed_page():
    counts = PagedCounts()
    counts.refused("scope", QUERY, "rejected")
    args = count_plan(QUERY).arguments(1, 200)
    body = page(args, ["A"], False, 1)
    assert counts.observe("other", args, body, "unrelated") is None
    assert counts.observe("scope", dict(args, filters=[]), body, "changed") is None
    counts.cancel("scope")
    assert counts.observe("scope", args, body, "stale") is None


def test_row_count_without_an_authorized_sortable_projection_never_guesses():
    query = {"dataset": "case_list", "select": [{"field": "*", "aggregate": "count", "alias": "records"}]}
    counts = PagedCounts()
    binding = ("run", "user", "connection", 3)
    assert "字段定义" in counts.refused(binding, query, "refused")
    args = count_plan(QUERY).arguments(1, 10)
    args["filters"] = []
    body = page(args, ["A", "A", None], False, 3)
    assert counts.observe(binding, args, body, "unapproved-field") is None
    counts.remember(binding, {"code": "case_list"}, {"structuredContent": {"items": [
        {"kind": "dataset", "code": "case_list", "query_available": True, "fields": [
            {"name": "private_column", "select": False, "sort": True},
            {"name": "doc_key", "select": True, "sort": True}]}]}})
    _, meta, _ = counts.observe(binding, args, body, "complete")
    assert meta["business_result"]["rows"] == [{"records": 3}]


def test_interleaved_page_before_first_audit_invalidates_chain():
    counts = PagedCounts()
    counts.refused("scope", QUERY, "refused")
    plan = count_plan(QUERY)
    first, second = plan.arguments(1, 2), plan.arguments(2, 2)
    _, _, staged = counts.observe("scope", first, page(first, ["A", "B"], True, 3), "first")
    _, meta, _ = counts.observe("scope", second, page(second, ["C"], False, 3), "out-of-order")
    assert not meta
    counts.commit("scope", staged)
    assert counts.observe("scope", second, page(second, ["C"], False, 3), "stale") is None


def test_explicit_purchase_order_fallback_excludes_blank_ids_but_counts_all_rows():
    from app.paged_counts import wants_nonblank_purchase_order_ids
    text = "采购订单一共有多少张？同一个订单号只算一次，没订单号的不算。帮我把所有页都查完。"
    assert wants_nonblank_purchase_order_ids(text)
    assert not wants_nonblank_purchase_order_ids("采购订单一共有多少张？")
    q = {"dataset": "erp_pur_bill", "select": [
        {"field": "*", "aggregate": "count", "alias": "rows_read"},
        {"field": "Order_No", "aggregate": "count_distinct", "alias": "orders"}]}
    counts = PagedCounts()
    counts.exclude_blank_order_ids = True
    counts.refused("scope", q, "rejected")
    plan = count_plan(q)
    a, b = plan.arguments(1, 5), plan.arguments(2, 5)
    def body(args, values, more):
        value = page(args, values, more, 9)
        value["structuredContent"]["columns"][0]["name"] = "Order_No"
        return value
    _, _, pending = counts.observe("scope", a, body(a,[None,""," ","A","A"],True), "page-1")
    assert pending
    counts.commit("scope",pending)
    _, meta, _ = counts.observe("scope", b, body(b,["A","B","B","C"],False), "page-2")
    assert meta["business_result"]["rows"] == [{"rows_read":9,"orders":3}]
    proof = meta["paged_count_receipt"]
    assert proof["rows_observed"] == 9 and proof["blank_rows_observed"] == 3
    assert proof["nonblank_rows_observed"] == 6 and proof["snapshot_verified"] is False
    assert proof["aggregate_failure_call"] == "rejected"


def test_explicit_direct_full_order_list_needs_no_fake_aggregate_failure():
    state = PagedCounts()
    state.exclude_blank_order_ids = state.explicit_full_order_list = True
    args = {"dataset":"erp_pur_bill","select":[{"field":"Order_No"}],
            "order_by":[{"field":"Order_No","direction":"asc"}],"page":1,"rows":4}
    reply = page(args,["","A","A","B"],False,4)
    reply["structuredContent"]["columns"][0]["name"]="Order_No"
    _, meta, _ = state.observe("scope",args,reply,"direct-page")
    assert meta["business_result"]["rows"] == [{"rows_read":4,"order_no_distinct_count":2}]
    assert meta["paged_count_receipt"]["blank_rows_observed"]==1
    assert "aggregate_failure_call" not in meta["paged_count_receipt"]
    assert meta["paged_count_receipt"]["execution_basis"] == "explicit_complete_list_request"
    state.reset()
    assert state.observe("scope",args,reply,"unrelated") is None
