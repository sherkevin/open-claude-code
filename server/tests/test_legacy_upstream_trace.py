"""Keep the useful failure details of pre-structured Business MCP history."""
from copy import deepcopy
import json

import pytest

from app.mcp_tools import MCPUpstreamToolError
from app.run_trace import recover_legacy_upstream_events
from test_api import PASSWORD, FakeRuntime, client, conversation, login, poll, send  # noqa: F401
from test_run_trace_accounting import configured  # noqa: F401


QUERY = "mcp__c" + "a" * 32 + "__query"
REQUEST = "07112233-4455-4677-8899-aabbccddeeff"
CODE = "QUERY_NOT_SUPPORTED"


def query_trace(request_id=REQUEST):
    tool = {"tool_name": QUERY, "tool_call_id": "synthetic-call"}
    error = MCPUpstreamToolError(CODE, request_id)
    data = [tool, tool, {**tool, "success": False, "error_code": error.code,
                        "error_message": error.public_message()}, {"status": "succeeded"}]
    kinds = ("tool.started", "tool.dispatched", "tool.completed", "run.completed")
    events = [{"id": i, "run_id": "run", "type": kind, "data": values.copy()}
              for i, (kind, values) in enumerate(zip(kinds, data), start=1)]
    return {"run": {"id": "run", "status": "succeeded"}, "events": events}


@pytest.mark.parametrize("request_id", [REQUEST, None])
def test_exact_legacy_error_projects_only_allowed_fields_without_mutating_trace(request_id):
    trace = query_trace(request_id)
    copy = deepcopy(trace)
    data = recover_legacy_upstream_events(trace["run"], trace["events"])[2]["data"]
    expected = {"code": CODE, "request_id": request_id} if request_id else {"code": CODE}
    assert data["upstream_error"] == expected
    assert trace == copy


@pytest.mark.parametrize("variant", ["child", "discarded", "duplicate", "unknown_code", "arbitrary_text", "non_uuid",
                                     "no_dispatch", "wrong_tool", "wrong_run", "late_completion", "no_terminal",
                                     "cancelled_run", "existing_receipt", "generic_failure", "has_result"])
def test_legacy_error_projection_requires_complete_host_provenance(variant):
    trace = query_trace()
    start, dispatch, complete, terminal = trace["events"]
    data = complete["data"]
    if variant == "child":
        data["subagent_child_id"] = "child"
    elif variant == "discarded":
        trace["events"].append({**complete, "id": 5, "type": "tool.discarded"})
    elif variant == "duplicate":
        trace["events"].append({**complete, "id": 5})
    elif variant == "unknown_code":
        data["error_message"] = data["error_message"].replace(CODE, "UNRECOGNIZED_CODE")
    elif variant == "arbitrary_text":
        data["error_message"] += " synthetic remote text"
    elif variant == "non_uuid":
        data["error_message"] = data["error_message"].replace(REQUEST, "a" * 36)
    elif variant == "no_dispatch":
        trace["events"].remove(dispatch)
    elif variant == "wrong_tool":
        start["data"]["tool_name"] = QUERY.replace("query", "describe")
    elif variant == "wrong_run":
        dispatch["run_id"] = "different-run"
    elif variant == "late_completion":
        complete["id"], terminal["id"] = terminal["id"], complete["id"]
    elif variant == "no_terminal":
        trace["events"].remove(terminal)
    elif variant == "cancelled_run":
        trace["run"]["status"] = terminal["data"]["status"] = "cancelled"
    elif variant == "existing_receipt":
        data["upstream_error"] = {"code": "QUERY_EXECUTION_FAILED"}
    elif variant == "generic_failure":
        data["error_message"] = MCPUpstreamToolError(None, None).public_message()
    elif variant == "has_result":
        data["business_result"] = {}
    events = recover_legacy_upstream_events(trace["run"], trace["events"])
    exported = next(e["data"] for e in events if e["type"] == "tool.completed")
    assert exported.get("upstream_error") == data.get("upstream_error")


def test_cursor_projection_reloads_history_only_for_legacy_error():
    trace = query_trace()
    relevant = trace["events"][2:]
    calls = []

    def history():
        calls.append("complete history")
        return trace["events"]

    assert "upstream_error" not in recover_legacy_upstream_events(trace["run"], relevant)[0]["data"]
    restored = recover_legacy_upstream_events(trace["run"], relevant, history)
    assert [event["id"] for event in restored] == [3, 4]
    assert restored[0]["data"]["upstream_error"] == {"code": CODE, "request_id": REQUEST}
    assert recover_legacy_upstream_events(trace["run"], restored, history) == restored
    assert calls == ["complete history"]


def test_http_trace_and_event_stream_recover_old_receipt_without_updating_database(client, monkeypatch):
    async def execute(runtime, run, message):
        for event in query_trace()["events"][:-1]:
            await runtime.emit(event["type"], event["data"])
        await runtime.emit("message.delta", {"message_id": run["assistant_message_id"], "text": "旧答复"})

    monkeypatch.setattr(FakeRuntime, "execute", execute)
    run_id = send(client, conversation(client)["id"])["run_id"]
    assert poll(client, run_id)["status"] == "succeeded"
    url = f"/api/v1/runs/{run_id}/trace"
    response = client.get(url)
    assert response.status_code == 200
    failure = next(e["data"] for e in response.json()["events"] if e["type"] == "tool.completed")
    assert failure["upstream_error"] == {"code": CODE, "request_id": REQUEST}
    persisted = client.app.state.service.db.events(run_id, 0)
    dispatched = next(e["id"] for e in persisted if e["type"] == "tool.dispatched")
    stream = f"/api/v1/runs/{run_id}/events"
    for cursor in (0, dispatched):
        response = client.get(stream, headers={"Last-Event-ID": str(cursor)})
        assert response.status_code == 200
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        assert events and all(event["id"] > cursor for event in events)
        event, = [e for e in events if e["type"] == "tool.completed"]
        assert event["data"]["upstream_error"] == failure["upstream_error"]
    assert client.app.state.service.db.events(run_id, 0) == persisted
    assert all("upstream_error" not in event["data"] for event in persisted)
    assert client.post("/api/v1/users", json={"username": "unrelated-member", "display_name": "Unrelated",
                       "password": PASSWORD, "role": "member"}).status_code == 201
    login(client, "unrelated-member")
    assert client.get(url).status_code == 404
    assert client.get(stream).status_code == 404
