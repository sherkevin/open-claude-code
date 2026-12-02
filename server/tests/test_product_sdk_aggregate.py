"""Real product SDK run, real API approval, and local synthetic MCP HTTP.
No monkeypatch of SDK, tool callbacks, approval or execution."""
import copy,json,time
import pytest
from fastapi.testclient import TestClient
from app.config import Settings, PROVIDER_KEYS
from app.main import create_app
from test_api import PASSWORD, login
from test_harness_mcp_tools import mcp_server, SYNTHETIC_CREDENTIAL, KNOWN_REQUEST_ID
from harness_mcp_fixture import local_model_server
from test_sdk_host_guard import QUERY, SCHEMA, PAYLOAD

def wait_for(client, run_id, statuses, timeout=40):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        response=client.get(f"/api/v1/runs/{run_id}")
        assert response.status_code==200
        state=response.json()
        if state["status"] in statuses or state["status"] in {"failed","cancelled","interrupted"}:
            return state
        time.sleep(.05)
    raise AssertionError("product run did not reach expected state")

@pytest.mark.parametrize("case",["allow","zero","empty","deny","filtered","schema_changed","tool_error","known_tool_error","unknown_tool_error","unsupported_query_error","execution_failed_error"])
def test_product_sdk_receipt(tmp_path,monkeypatch,mcp_server,local_model_server,case):
    for k in PROVIDER_KEYS:monkeypatch.delenv(k,raising=False)
    monkeypatch.setenv("AGENT_KNOWLEDGE_EMBEDDING_MODEL","local-lexical-v1")
    query=copy.deepcopy(QUERY)
    schema=copy.deepcopy(SCHEMA)
    if case=="filtered":
        query["filters"]=[{"field":"fixture_status","op":"eq","value":"SYNTHETIC_ONLY"}]
        schema["properties"]["filters"]={"type":"array","items":{"type":"object"}}
    mcp_server.tools=[{"name":"query","description":"Count synthetic records","inputSchema":schema,"annotations":{"readOnlyHint":True}}]
    value=0 if case=="zero" else 17
    mcp_server.structured_override={**PAYLOAD,"data":[] if case=="empty" else [[value]],"total":0 if case=="empty" else 1}
    catalog=tmp_path/"catalog.json"
    catalog.write_text(json.dumps({"default_model_id":"fixture","models":[{"id":"fixture","label":"Local SDK probe","upstream_model":"claude-sonnet-4-5","reasoning_levels":{"default":None},"provider_env":{"ANTHROPIC_API_KEY":"synthetic-model-only","ANTHROPIC_BASE_URL":local_model_server.url.removesuffix("/v1")}}]}))
    settings=Settings(data_dir=tmp_path/"data",runtime_type="claude",model_catalog=str(catalog),default_model_id="",provider_settings="",provider_test_mode=True,origins=("http://testserver",),mcp_hosts=("127.0.0.1",),approval_seconds=30,model_router_enabled=False,knowledge_vision_enabled=False,image_generation_enabled=False)
    app=create_app(settings)
    with TestClient(app) as client:
        service=app.state.service
        service.create_user({"username":"admin","display_name":"Fixture","password":PASSWORD,"role":"admin"})
        login(client)
        response=client.post("/api/v1/connections",json={"name":"Synthetic aggregate","scope":"team","url":mcp_server.url,"auth_type":"bearer","credential":SYNTHETIC_CREDENTIAL})
        assert response.status_code==201,response.text
        connection=response.json()
        disc=client.post(f"/api/v1/connections/{connection['id']}/test")
        assert disc.status_code==200 and disc.json()["status"]=="connected",disc.text
        response=client.post("/api/v1/assistants",json={"name":"Synthetic count fixture","scope":"team","connections":[{"connection_id":connection["id"],"allowed_tools":["query"],"auto_approved_tools":[]}]})
        assert response.status_code==201,response.text
        response=client.post("/api/v1/conversations",json={"assistant_id":response.json()["id"],"permission_mode":"manual"})
        assert response.status_code==201,response.text
        cid=response.json()["id"]
        name=f"mcp__c{connection['id']}__query"
        marker="PRODUCT_MATRIX_"+case.upper()
        local_model_server.actions[marker]=(name,query)
        response=client.post(f"/api/v1/conversations/{cid}/messages",json={"client_request_id":"sdk-product-"+case,"text":marker,"file_ids":[],"auto_route":False})
        assert response.status_code==202,response.text
        rid=response.json()["run_id"]
        pending=wait_for(client,rid,{"awaiting_approval","succeeded"})
        assert pending["status"]=="awaiting_approval",pending
        assert not mcp_server.calls
        row=pending["approvals"][0]
        assert row["tool_name"]==name
        if case=="schema_changed":
            mcp_server.tools[0]["inputSchema"]["properties"]["new_field"]={"type":"string"}
        known_error_cases={"known_tool_error":"QUERY_EXECUTION_FAILED",
                           "unsupported_query_error":"QUERY_NOT_SUPPORTED",
                           "execution_failed_error":"EXECUTION_FAILED"}
        if case in {"tool_error","unknown_tool_error",*known_error_cases}:
            mcp_server.failure_payload={"message":"UNTRUSTED_REMOTE_FAILURE_PAYLOAD", "secret":SYNTHETIC_CREDENTIAL}
            if case in {*known_error_cases,"unknown_tool_error"}:
                mcp_server.failure_payload.update(code=known_error_cases.get(case,"REMOTE_PRIVATE_CODE"),request_id=KNOWN_REQUEST_ID)
        response=client.post(f"/api/v1/approvals/{row['id']}/decision",json={"decision":"deny" if case=="deny" else "allow"})
        assert response.status_code==200,response.text
        settled=wait_for(client,rid,{"succeeded"})
        trace=client.get(f"/api/v1/runs/{rid}/trace")
        assert trace.status_code==200
        events=trace.json()["events"]
        completions=[e["data"] for e in events if e["type"]=="tool.completed" and e["data"].get("tool_name")==name]
        started=[e["data"] for e in events if e["type"]=="tool.started" and e["data"].get("tool_name")==name]
        dispatched=[e["data"] for e in events if e["type"]=="tool.dispatched" and e["data"].get("tool_name")==name]
        facts=[{k:e[k] for k in ("tool_call_id","success","count_receipt","business_result","result_facts") if k in e} for e in completions]
        print("PRODUCT_PROBE",json.dumps({"case":case,"status":settled["status"],"model_requests":len(local_model_server.requests),"mcp_calls":len(mcp_server.calls),"approval_count":len(pending["approvals"]),"started":len(started),"dispatched":len(dispatched),"completions":facts},ensure_ascii=False),flush=True)
        assert SYNTHETIC_CREDENTIAL not in trace.text
        assert SYNTHETIC_CREDENTIAL not in json.dumps(local_model_server.requests)
        if case=="deny":
            assert not mcp_server.calls and not any("count_receipt" in e for e in completions)
            return
        assert settled["status"]=="succeeded",settled
        if case in {"schema_changed","tool_error","unknown_tool_error",*known_error_cases}:
            assert len(completions)==1, completions
            result=completions[0]
            assert result["success"] is False
            expected="HARNESS_MCP_SCHEMA_CHANGED" if case=="schema_changed" else "HARNESS_MCP_TOOL_ERROR"
            assert result.get("error_code")==expected, result
            assert len(mcp_server.calls)==(0 if case=="schema_changed" else 1)
            assert len(started)==len(dispatched)==1
            assert started[0]["tool_call_id"]==dispatched[0]["tool_call_id"]==result["tool_call_id"]
            assert not result.get("source_ids") and "business_result" not in result and "count_receipt" not in result
            assert "UNTRUSTED_REMOTE_FAILURE_PAYLOAD" not in trace.text
            requests=json.dumps(local_model_server.requests,ensure_ascii=False)
            assert "UNTRUSTED_REMOTE_FAILURE_PAYLOAD" not in requests
            assert ("目录或定义校验未通过" if case=="schema_changed" else "上游业务工具明确报告执行失败") in requests
            if case in known_error_cases:
                assert result["upstream_error"] == {"code": known_error_cases[case], "request_id": KNOWN_REQUEST_ID}
                assert f"错误码 {known_error_cases[case]}，请求号 {KNOWN_REQUEST_ID}" in result["error_message"], result
                assert known_error_cases[case] in requests and KNOWN_REQUEST_ID in requests
            elif case=="unknown_tool_error":
                assert "REMOTE_PRIVATE_CODE" not in trace.text+requests
                assert KNOWN_REQUEST_ID not in trace.text+requests
            return
        assert len(mcp_server.calls)==1 and len(completions)==1
        assert mcp_server.calls[0]["arguments"]==query
        assert len(started)==len(dispatched)==1
        assert started[0]["tool_call_id"]==dispatched[0]["tool_call_id"]==completions[0]["tool_call_id"]
        if case=="empty":
            assert "count_receipt" not in completions[0]
        elif case=="filtered":
            result=completions[0]
            receipt=result["count_receipt"]
            assert receipt["counts"][0]["value"]==value and receipt["scope_verified"] is False
            assert receipt["applied_filters_status"]=="not_reported" and receipt["requested_filter_count"]==1
            assert "business_result" in result and "count_receipt_absence" not in result
            requests=json.dumps(local_model_server.requests,ensure_ascii=False)
            assert "工作台显示回执" in requests and "未回显" in requests
        else:
            receipt=completions[0].get("count_receipt")
            assert receipt is not None,"approved real SDK call has no public aggregate receipt"
            assert receipt["counts"][0]["value"]==value
            assert completions[0].get("business_result") is not None


def test_sdk_failure_notice_never_reinterprets_arbitrary_app_error_message():
    from app.security import AppError
    from app.sdk_business_bridge import sdk_business_failure_notice
    from app.mcp_tools import tool_result_failure
    from types import SimpleNamespace
    payload={"code":"QUERY_EXECUTION_FAILED","request_id":KNOWN_REQUEST_ID,"message":"PRIVATE_REMOTE_PAYLOAD"}
    failure=tool_result_failure(SimpleNamespace(structuredContent=payload,content=[]),KNOWN_REQUEST_ID)
    safe=sdk_business_failure_notice(failure)
    assert "QUERY_EXECUTION_FAILED" in safe["error_message"]
    assert safe["upstream_error"] == {"code": "QUERY_EXECUTION_FAILED"}
    assert KNOWN_REQUEST_ID not in safe["error_message"]
    assert "PRIVATE_REMOTE_PAYLOAD" not in safe["error_message"]
    generic=sdk_business_failure_notice(AppError(502,"HARNESS_MCP_TOOL_ERROR",json.dumps(payload)))
    assert "upstream_error" not in generic
    assert generic["error_code"]=="HARNESS_MCP_TOOL_ERROR"
    assert "QUERY_EXECUTION_FAILED" not in generic["error_message"]
    assert KNOWN_REQUEST_ID not in generic["error_message"]
    assert "PRIVATE_REMOTE_PAYLOAD" not in generic["error_message"]
