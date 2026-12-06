"""Synthetic loopback, actual pinned Harness and real approval; no customer data."""
import copy
import json
import pytest
from test_huawi_matrix_projection import stock_sum_fixture
from app.runtime import result_fact_metadata
from test_huawi_real_harness_aggregate import (
    aggregate_harness_app, aggregate_mcp_server, local_model_server,
    tool_events, decide, wait_run, pytestmark,
)

QUERY = {"dataset":"synthetic_table","select":[{"field":"category"},{"field":"*","aggregate":"count","alias":"cnt"}],
         "filters":[],"group_by":["category"],"order_by":[],"page":1,"rows":2,"include_total":True}
PAYLOAD = {"dataset":"synthetic_table","columns":[{"name":"category","label":"category","type":"string"},
           {"name":"cnt","label":"cnt","type":"number"}],"data":[["A",0],["B",3]],
           "rows":2,"page":1,"has_more":True,"total":7}

def test_group_matrix_projection_is_not_a_count_or_scope_certificate():
    result={"content":[],"structuredContent":PAYLOAD}
    meta=result_fact_metadata(True,result,[],QUERY)
    assert meta["business_result"]["rows"] == [{"category":"A","cnt":0},{"category":"B","cnt":3}]
    assert meta["business_result"]["complete"] is None
    assert meta["business_result"]["total_rows"] is None
    assert meta["matrix_receipt"]["scope_verified"] is False
    assert meta["matrix_receipt"]["aggregate_value_verified"] is False
    assert meta["matrix_receipt"]["has_more"] is True
    assert "count_receipt" not in meta
    for bad in (dict(QUERY,dataset="other"),dict(QUERY,select=[{"field":"other"}]),None):
        assert "matrix_receipt" not in result_fact_metadata(True,result,[],bad)
    assert "matrix_receipt" not in result_fact_metadata(False,result,[],QUERY)

@pytest.mark.parametrize("variant",["count","stock_sum"])
def test_real_group_matrix_approved_mismatch_and_denied(aggregate_harness_app,variant):
    env=aggregate_harness_app
    query,base=(copy.deepcopy(QUERY),copy.deepcopy(PAYLOAD)) if variant=="count" else stock_sum_fixture()
    if variant=="stock_sum":
        query.update(filters=[],order_by=[],include_total=False)
    for case in ("allow","mismatch","deny"):
        payload=copy.deepcopy(base)
        if case=="mismatch":
            payload["columns"][0]["name"]="unselected"
        env.mcp.state.payload=payload
        before=len(env.mcp.calls)
        model_before=len(env.model.requests)
        rid=env.run("MATRIX_RUNTIME_"+case.upper(),query)
        pending=wait_run(env.client,rid,{"awaiting_approval","succeeded"})
        assert pending["status"]=="awaiting_approval"
        assert len(env.mcp.calls)==before
        assert not tool_events(env,rid,"tool.dispatched")
        row=pending["approvals"][0]
        assert row["arguments"]==query
        decide(env,row,"deny" if case=="deny" else "allow")
        wait_run(env.client,rid,{"succeeded"})
        done=tool_events(env,rid,"tool.completed")
        assert len(done)==1
        assert done[0]["tool_call_id"]==tool_events(env,rid,"tool.started")[0]["tool_call_id"]
        assert len(env.mcp.calls)==before+(case!="deny")
        if case=="allow":
            assert env.mcp.calls[-1]["arguments"]==query
            assert done[0]["matrix_receipt"]["scope_verified"] is False
            if variant=="stock_sum":
                assert done[0]["matrix_receipt"]["stock_unit_sum"] is True
                assert done[0]["matrix_receipt"]["group_by"]==["unit_name"]
                assert done[0]["business_result"]["rows"]==[
                    {"unit_name":"fixture_unit_a","stock_qty_sum":0},
                    {"unit_name":"fixture_unit_b","stock_qty_sum":12.345678}]
                assert not done[0]["business_result"].get("host_verified_aggregates")
            else:
                assert done[0]["business_result"]["rows"]==[{"category":"A","cnt":0},{"category":"B","cnt":3}]
            assert done[0]["business_result"]["total_rows"] is None
            assert done[0]["business_result"]["complete"] is None
        else:
            assert "matrix_receipt" not in done[0]
            assert "business_result" not in done[0]
        assert "count_receipt" not in done[0]
        # Inspect only the current call's tool_result, not earlier chart hints
        # in the same resumed model conversation.
        sent=env.model.requests[model_before:]
        expected_tool_ids={f"mcp-call-{model_before+i+1}" for i,req in enumerate(sent)
            if any(isinstance(b,dict) and b.get("type")=="text" and
                   "MATRIX_RUNTIME_"+case.upper() in b.get("text", "")
                   for b in (req["messages"][-1]["content"] if isinstance(req["messages"][-1]["content"],list)
                             else [{"type":"text","text":req["messages"][-1]["content"]}]))}
        current_results=[b for req in sent for b in
            (req["messages"][-1]["content"] if isinstance(req["messages"][-1]["content"],list) else [])
            if b.get("type")=="tool_result" and b.get("tool_use_id") in expected_tool_ids]
        if case=="allow":
            assert current_results, "current approved call never reached model"
        response_text=json.dumps(current_results,ensure_ascii=False)
        assert ("工作台使用同一份返回数据展示" in response_text) == (case=="allow" and variant=="count")
        assert ("不跨单位混算或共用数轴" in response_text) == (case=="allow" and variant=="stock_sum")


def test_ordinary_page_and_empty_are_distinct_and_do_not_certify_total():
    from test_huawi_matrix_projection import example_query, example_result
    q, reply = example_query(), example_result()
    q["include_total"] = True
    meta = result_fact_metadata(True, reply, [], q)
    assert meta["matrix_receipt"]["returned_rows"] == 2
    assert meta["matrix_receipt"]["has_more"] is True
    assert meta["business_result"]["total_rows"] is None
    assert meta["business_result"]["complete"] is None
    reply["structuredContent"].update(data=[], has_more=False, total=0)
    empty = result_fact_metadata(True, reply, [], q)
    assert empty["business_result"]["rows"] == []
    assert empty["matrix_receipt"]["classification"] == "valid_empty_result"
    assert "count_receipt" not in empty
    assert empty["business_result"]["complete"] is None
    assert "matrix_receipt" not in result_fact_metadata(False, reply, [], q)
    reply["isError"] = True
    assert "matrix_receipt" not in result_fact_metadata(True, reply, [], q)


def test_existing_ungrouped_count_never_falls_back_to_matrix():
    from test_huawi_aggregate_runtime import COUNT_QUERY, aggregate_payload
    for data in ((), ((0, 0),), ((17, 5),)):
        result = {"content": [], "structuredContent": aggregate_payload(data=data)}
        meta = result_fact_metadata(True, result, [], COUNT_QUERY)
        assert "matrix_receipt" not in meta
        if not data:
            assert "business_result" not in meta
        else:
            assert "count_receipt" in meta


def test_group_chart_guidance_is_conditional_and_does_not_claim_rendering_or_copy_payload():
    from app.huawi_matrix_projection import matrix_presentation_receipt
    payload=copy.deepcopy(PAYLOAD)
    payload["data"][0][0]="UNTRUSTED_DIMENSION_VALUE"
    meta=result_fact_metadata(True,{"content":[],"structuredContent":payload},[],QUERY)
    note=matrix_presentation_receipt(meta)
    assert "工作台使用同一份返回数据展示" in note
    assert "不额外查询" in note and "不必让用户自己切换" in note
    assert "不得声称尚未确认的图表已经渲染" in note
    assert "不能把部分结果当全部" in note
    assert "不要复述回执结构" in note
    assert "UNTRUSTED_DIMENSION_VALUE" not in note
    for size in (0,1):
        limited=copy.deepcopy(payload);limited["data"]=limited["data"][:size];limited["has_more"]=False;limited["total"]=size
        info=result_fact_metadata(True,{"content":[],"structuredContent":limited},[],QUERY)
        assert "工作台使用同一份返回数据展示" not in matrix_presentation_receipt(info)
    assert matrix_presentation_receipt(None) is None


def test_group_count_binding_rejects_duplicate_groups_and_distinct_sums():
    q=copy.deepcopy(QUERY)
    payload=copy.deepcopy(PAYLOAD)
    payload.update(data=[["末级",2],["非末级",8]],has_more=False,total=2)
    result={"content":[],"structuredContent":payload}
    meta=result_fact_metadata(True,result,[],q)
    proof=meta["matrix_receipt"]["group_count_binding"]
    assert proof == {"metric":"cnt","group_by":["category"],"returned_groups":2,
                     "returned_group_sum":10,"terminal_first_page":True,"scope_verified":False}
    assert meta["matrix_receipt"]["aggregate_value_verified"] is False
    assert not meta["business_result"]["warnings"]
    assert "独立核验" in "".join(meta["matrix_receipt"]["diagnostic_warnings"])
    duplicate=copy.deepcopy(payload);duplicate["data"]=[["末级",2],["末级",8]]
    assert "matrix_receipt" not in result_fact_metadata(True,{"content":[],"structuredContent":duplicate},[],q)
    q["select"][1]={"field":"category","aggregate":"count_distinct","alias":"cnt"}
    assert "group_count_binding" not in result_fact_metadata(True,result,[],q)["matrix_receipt"]
