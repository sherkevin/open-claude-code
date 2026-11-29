"""Synthetic loopback, actual pinned Harness and real approval; no customer data."""
import copy
import pytest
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

def test_real_group_matrix_approved_mismatch_and_denied(aggregate_harness_app):
    env=aggregate_harness_app
    for case in ("allow","mismatch","deny"):
        payload=copy.deepcopy(PAYLOAD)
        if case=="mismatch":
            payload["columns"][0]["name"]="unselected"
        env.mcp.state.payload=payload
        before=len(env.mcp.calls)
        rid=env.run("MATRIX_RUNTIME_"+case.upper(),QUERY)
        pending=wait_run(env.client,rid,{"awaiting_approval","succeeded"})
        assert pending["status"]=="awaiting_approval"
        assert len(env.mcp.calls)==before
        assert not tool_events(env,rid,"tool.dispatched")
        row=pending["approvals"][0]
        assert row["arguments"]==QUERY
        decide(env,row,"deny" if case=="deny" else "allow")
        wait_run(env.client,rid,{"succeeded"})
        done=tool_events(env,rid,"tool.completed")
        assert len(done)==1
        assert done[0]["tool_call_id"]==tool_events(env,rid,"tool.started")[0]["tool_call_id"]
        assert len(env.mcp.calls)==before+(case!="deny")
        if case=="allow":
            assert env.mcp.calls[-1]["arguments"]==QUERY
            assert done[0]["matrix_receipt"]["scope_verified"] is False
            assert done[0]["business_result"]["rows"]==[{"category":"A","cnt":0},{"category":"B","cnt":3}]
            assert done[0]["business_result"]["total_rows"] is None
            assert done[0]["business_result"]["complete"] is None
        else:
            assert "matrix_receipt" not in done[0]
            assert "business_result" not in done[0]
        assert "count_receipt" not in done[0]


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
