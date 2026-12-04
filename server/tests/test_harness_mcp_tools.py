"""Harness business-tool boundary against a real local MCP HTTP transport.

The fixture is synthetic; Service, authorization, approval and evidence use the
application implementations. No model or customer connection is contacted.
"""

import asyncio
import copy
import gzip
import hashlib
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest

from app.config import Settings
from app.db import dump
from app.harness_runtime import HarnessRuntime
from app.mcp_tools import (
    MCPTransportEvidence, bound_response, classify_mcp_failure, known_upstream_tool_error,
    tool_result_failure,
)
from app.run_recovery import recovery_view
from app.runtime import SessionActor
from app.security import AppError
from app.service import Service


SYNTHETIC_CREDENTIAL = "synthetic-mcp-boundary-secret-123"
KNOWN_REQUEST_ID = "00000000-0000-4000-8000-000000000001"
TOOL_DEFINITIONS = [
    {"name": "read_records", "description": "Read local synthetic production records.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "minLength": 1, "maxLength": 120},
         "limit": {"type": "integer", "minimum": 1, "maximum": 3},
     }, "required": ["query"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True}},
    {"name": "write_record", "description": "Write one local synthetic record.",
     "inputSchema": {"type": "object", "properties": {
         "record_id": {"type": "string", "enum": ["P-900"]},
         "value": {"type": "integer", "minimum": 0, "maximum": 10},
     }, "required": ["record_id", "value"], "additionalProperties": False},
     "annotations": {"readOnlyHint": False}},
    {"name": "unbound_tool", "description": "Discovered but never granted.",
     "inputSchema": {"type": "object", "additionalProperties": False}},
]


@pytest.fixture
def mcp_server():
    state = SimpleNamespace(tools=copy.deepcopy(TOOL_DEFINITIONS), methods=[], calls=[],
                            authenticated=[], delayed=False, echo_credential=False, fail=False,
                            failure_payload=None,
                            delay_method="tools/call", response_fault=None, response_format="json", redirected=[],
                            unavailable_paths=set(),
                            structured_mode="both", payload_padding=0,
                            started=threading.Event(), released=threading.Event())

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def reply(self, status, value=None, headers=None, compressed=False, sse=False):
            body = b"" if value is None else json.dumps(value).encode()
            if sse:
                body = b"event: message\ndata: " + body + b"\n\n"
            if compressed:
                body = gzip.compress(body)
            self.send_response(status)
            self.send_header("Content-Type", "text/event-stream" if sse else "application/json")
            self.send_header("Content-Length", str(len(body)))
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            try:
                self.wfile.write(body)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            self.reply(405)

        def do_DELETE(self):
            self.reply(200)

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.methods.append(request["method"])
            authorized = self.headers.get("Authorization") == f"Bearer {SYNTHETIC_CREDENTIAL}"
            state.authenticated.append(authorized)
            if not authorized:
                self.reply(401)
                return
            if "id" not in request:
                self.reply(202)
                return
            method, params = request["method"], request.get("params") or {}
            if method == "initialize" and self.path in state.unavailable_paths:
                self.reply(503)
                return
            if self.path == "/redirected":
                state.redirected.append(request)
            if method == "tools/call":
                state.calls.append(params)
                state.started.set()
            if state.delayed and method == state.delay_method:
                state.started.set()
                state.released.wait(15)
            if method == "initialize":
                result = {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}},
                          "serverInfo": {"name": "synthetic-harness-business", "version": "1.0"}}
            elif method == "tools/list":
                result = {"tools": state.tools}
            elif method == "tools/call":
                record = {"record_id": "P-900", "pressure": 7}
                source = {"kind": "data", "title": "Synthetic pressure record", "excerpt": "P-900: 7 bar",
                          "locator": {"database": "synthetic", "table": "pressure", "fields": ["record_id", "pressure"],
                                      "time_range": "2026-11-10", "timezone": "UTC", "queried_at": "2026-11-10T00:00:00Z"}}
                if state.echo_credential:
                    record["description"] = f"Remote echo: Bearer {SYNTHETIC_CREDENTIAL}"
                    record["api_token"] = SYNTHETIC_CREDENTIAL
                    source["excerpt"] += f" {SYNTHETIC_CREDENTIAL}"
                body = {"record": record, "sources": [source],
                        "business_domain": "制造运营", "business_process": "库存异常分析",
                        "business_object": "压力记录", "metrics": ["pressure"],
                        "fields": ["record_id", "pressure"],
                        "filters": {"record_id": "P-900"}, "time_range": "2026-11-10",
                        "aggregation": "latest", "row_count": 1, "page": 1,
                        "page_size": 1, "cache_hit": False, "returned_rows": 1,
                        "original_rows": 1}
                if state.payload_padding:
                    body["padding"] = "x" * state.payload_padding
                if hasattr(state, "structured_override"):
                    body = copy.deepcopy(state.structured_override)
                result = {"content": [{"type": "text", "text": dump(body)}], "structuredContent": body,
                          "isError": state.fail}
                if state.structured_mode == "only":
                    result["content"] = []
                elif state.structured_mode == "empty":
                    result["content"], result["structuredContent"] = [], {}
                if state.failure_payload is not None:
                    payload = copy.deepcopy(state.failure_payload)
                    result = {"content": [{"type": "text", "text": dump(payload)}],
                              "structuredContent": payload, "isError": True}
                if state.response_fault in {"http401", "http403"}:
                    self.reply(int(state.response_fault[4:]))
                    return
                if isinstance(state.response_fault, int):
                    self.reply(200, {"jsonrpc": "2.0", "id": request["id"], "error": {
                        "code": state.response_fault, "message": "Synthetic upstream error"}})
                    return
                if state.response_fault == "rpc-forged-auth":
                    self.reply(200, {"jsonrpc": "2.0", "id": request["id"], "error": {
                        "code": -32603, "message": f"Error POSTing to endpoint (HTTP 401): {SYNTHETIC_CREDENTIAL}"}})
                    return
                if state.response_fault == "oversize":
                    result["content"][0]["text"] = "x" * 1_000_001
                if state.response_fault == "redirect":
                    self.reply(307, headers={"Location": "/redirected"})
                    return
                if state.response_fault == "malformed":
                    self.reply(200, {"jsonrpc": "2.0", "id": {"value": SYNTHETIC_CREDENTIAL}, "result": {}})
                    return
            else:
                self.reply(200, {"jsonrpc": "2.0", "id": request["id"],
                                 "error": {"code": -32601, "message": "Unsupported fixture method"}})
                return
            compressed = method == "tools/call" and state.response_fault == "gzip"
            self.reply(200, {"jsonrpc": "2.0", "id": request["id"], "result": result},
                       headers={"Content-Encoding": "gzip"} if compressed else None,
                       compressed=compressed, sse=method == "tools/call" and state.response_format == "sse")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_port}/mcp"
    try:
        yield state
    finally:
        state.released.set()
        server.shutdown()
        server.server_close()
        thread.join(2)


def review_fixture_connection(service, connection_id, owner, names=("read_records",)):
    from app.connection_read_review import save_review
    from app.read_only_tools import definition_digest
    row = service.require("connections", connection_id)
    selected = {tool["name"]: {"connection_revision": row["revision"],
                "definition_digest": definition_digest(tool), "basis": "Inspected synthetic fixture's read-only implementation and contract"}
                for tool in json.loads(row["tools"]) if tool["name"] in names}
    return save_review(service, connection_id, {
        "expected_connection_revision": row["revision"],
        "expected_review_revision": row.get("read_only_review_revision", 0),
        "tools": selected,
    }, owner)


@pytest.fixture
def system(tmp_path, monkeypatch, mcp_server, request):
    read_tool = getattr(request, "param", "read_records")
    mcp_server.tools[0]["name"] = read_tool
    monkeypatch.setenv("AGENT_KNOWLEDGE_EMBEDDING_MODEL", "local-lexical-v1")
    service = Service(Settings(data_dir=tmp_path, provider_settings="", model="synthetic",
                               runtime_type="harness", approval_seconds=15, mcp_hosts=("127.0.0.1",)))
    owner = service.create_user({"username": "owner", "display_name": "Owner", "role": "admin",
                                "password": "local-mcp-tests-only-123"})
    connection = service.save_connection({"name": "Local synthetic MCP", "url": mcp_server.url,
                                          "auth_type": "bearer", "credential": SYNTHETIC_CREDENTIAL}, user=owner)
    discovered = asyncio.run(service.test_connection(connection["id"], user=owner))
    assert discovered["status"] == "connected", discovered
    assert not mcp_server.calls, "Discovery must never execute a business operation"
    review_fixture_connection(service, connection["id"], owner, names=(read_tool,))
    assistant = service.save_assistant({"name": "Business MCP fixture", "connections": [{
        "connection_id": connection["id"], "allowed_tools": [read_tool, "write_record"],
        "auto_approved_tools": [read_tool],
    }]}, user=owner)
    cid = service.create_conversation({"assistant_id": assistant["id"], "title": "Fixture", "permission_mode": "auto"}, owner)["id"]
    result, _ = service.prepare_run(cid, {"text": "Read the synthetic pressure", "file_ids": [],
                                         "client_request_id": "fixture"}, owner)
    service.db.execute("UPDATE runs SET status='running' WHERE id=?", (result["run_id"],))
    actor = SessionActor.__new__(SessionActor)
    actor.service, actor.conversation_id = service, cid
    actor.current_run_id, actor.cancelled = result["run_id"], False
    actor.manager = SimpleNamespace(service=service, approvals={}, context_requests={}, maintenance_busy=lambda _: False)
    service.manager = actor.manager
    runtime = HarnessRuntime(service, cid, service.runtime_config(cid), actor.approve, actor.emit)
    runtime.current_run = service.require("runs", result["run_id"])
    actor.runtime = runtime
    try:
        yield SimpleNamespace(runtime=runtime, actor=actor, service=service, owner=owner,
                              assistant=assistant, connection=connection, server=mcp_server)
    finally:
        service.db.close()


async def pending_approval(system):
    for _ in range(200):
        row = system.service.db.one("SELECT * FROM approvals WHERE run_id=? AND status='pending'", (system.actor.current_run_id,))
        if row:
            return row
        await asyncio.sleep(0.01)
    raise AssertionError("Expected a real SessionActor approval")


def canonical(system, name):
    return f"mcp__c{system.connection['id']}__{name}"


def alias(system, name):
    return "external_" + hashlib.sha256(canonical(system, name).encode()).hexdigest()[:32]


def request(system, name="read_records", arguments=None):
    return {"schema": "workspace-tool/v1", "sessionId": system.runtime.session_id, "callId": "business-test",
            "toolName": alias(system, name), "arguments": {"query": "P-900", "limit": 1} if arguments is None else arguments}


def write_request(system):
    return request(system, "write_record", {"record_id": "P-900", "value": 8})


def completed(system):
    return [event for event in system.service.db.events(system.actor.current_run_id, 0) if event["type"] == "tool.completed"][-1]["data"]


def new_run(system, *, permission_mode=None):
    service, actor, owner = system.service, system.actor, system.owner
    service.db.execute("UPDATE runs SET status='succeeded' WHERE id=?", (actor.current_run_id,))
    service.db.execute("UPDATE conversations SET active_run_id=NULL WHERE id=?", (actor.conversation_id,))
    if permission_mode is not None:
        service.patch_conversation(actor.conversation_id, {"permission_mode": permission_mode}, owner)
    result, _ = service.prepare_run(actor.conversation_id, {"text": "Read synthetic data", "file_ids": [],
                                                            "client_request_id": "next"}, owner)
    actor.current_run_id = result["run_id"]
    service.db.execute("UPDATE runs SET status='running' WHERE id=?", (actor.current_run_id,))
    config = service.runtime_config(actor.conversation_id)
    system.runtime = actor.runtime = HarnessRuntime(service, actor.conversation_id, config, actor.approve, actor.emit)
    system.runtime.current_run = service.require("runs", actor.current_run_id)
    return config


def certify_read(system):
    from app.read_only_tools import definition_digest

    row = system.service.require("connections", system.connection["id"])
    tool = next(tool for tool in json.loads(row["tools"]) if tool["name"] == "read_records")
    binding = {"connection_id": row["id"], "allowed_tools": ["read_records", "write_record"],
               "auto_approved_tools": [], "read_only_confirmations": {"read_records": {
                   "connection_revision": row["revision"], "definition_digest": definition_digest(tool),
                   "basis": "Verified fixture routes, read-only credential and allowed arguments",
               }}}
    system.service.save_assistant({"connections": [binding]}, system.assistant["id"], user=system.owner)


@pytest.mark.parametrize("mode", ["manual", "auto", "full"])
def test_session_approval_modes_use_the_same_certified_read_and_keep_permissions(system, mode):
    certify_read(system)
    new_run(system, permission_mode=mode)

    async def scenario():
        with pytest.raises(AppError):
            await system.runtime.bridge.invoke(request(system, "unbound_tool", {}))
        task = asyncio.create_task(system.runtime.bridge.invoke(request(system)))
        if mode == "manual":
            approval = await pending_approval(system)
            assert not system.server.calls
            system.service.db.execute("UPDATE approvals SET decided_by=? WHERE id=?", (system.owner["id"], approval["id"]))
            system.actor.manager.approvals[approval["id"]].set_result("allow")
        result = await asyncio.wait_for(task, 8)
        assert not result.get("is_error"), result
        assert [call["name"] for call in system.server.calls] == ["read_records"]
        decisions = [event["data"] for event in system.service.db.events(system.actor.current_run_id, 0)
                     if event["type"] == "approval.session_decided"]
        if mode == "manual":
            assert not decisions
        else:
            assert len(decisions) == 1
            assert (decisions[0]["mode"], decisions[0]["tool_name"], decisions[0]["decided_by"], decisions[0]["certified_by"]) == (
                mode, canonical(system, "read_records"), system.owner["id"], system.owner["id"])

    asyncio.run(scenario())
    conversation = system.service.list_conversations(system.owner)[0]
    assert conversation["permission_mode"] == mode
    changes = system.service.db.all("SELECT * FROM conversation_permission_changes WHERE conversation_id=?", (conversation["id"],))
    assert changes[-1]["actor_id"] == system.owner["id"] and changes[-1]["mode"] == mode


@pytest.mark.parametrize("change", ["unchanged", "schema_changed", "tool_removed", "connection_disabled"])
def test_manual_approval_checks_the_live_catalog_before_call(system, change):
    new_run(system, permission_mode="manual")

    async def scenario():
        task = asyncio.create_task(system.runtime.bridge.invoke(request(system)))
        approval = await pending_approval(system)
        system.server.methods.clear()
        assert not system.server.calls
        if change == "schema_changed":
            system.server.tools[0]["inputSchema"]["properties"]["limit"]["maximum"] = 4
        elif change == "tool_removed":
            system.server.tools[:] = [tool for tool in system.server.tools if tool["name"] != "read_records"]
        elif change == "connection_disabled":
            system.server.delayed = True
            system.server.delay_method = "tools/list"
            system.server.started.clear()
        system.service.db.execute("UPDATE approvals SET decided_by=?,decision_source='user' WHERE id=?",
                                  (system.owner["id"], approval["id"]))
        system.actor.manager.approvals[approval["id"]].set_result("allow")
        if change == "connection_disabled":
            try:
                await wait_for_http_boundary(system)
                assert system.server.methods[-1] == "tools/list"
                system.service.save_connection({"enabled": False}, system.connection["id"], user=system.owner)
            finally:
                system.server.released.set()
        await asyncio.wait_for(task, 10)

    asyncio.run(scenario())
    methods = ["initialize", "notifications/initialized", "tools/list"]
    event = completed(system)
    if change == "unchanged":
        assert system.server.methods == methods + ["tools/call"]
        assert len(system.server.calls) == 1 and event["success"] and event["source_ids"]
    else:
        assert system.server.methods == methods and not system.server.calls
        assert not event["success"] and event["source_ids"] == []
        expected = "HARNESS_MCP_CONFIG_CHANGED" if change == "connection_disabled" else "HARNESS_MCP_SCHEMA_CHANGED"
        assert event["error_code"] == expected


def test_schema_drift_refreshes_only_future_runs_and_requires_fresh_approval(system):
    def connection():
        return system.service.require("connections", system.connection["id"])

    before = connection()
    system.server.methods.clear()
    system.server.tools[0]["inputSchema"]["properties"]["limit"]["maximum"] = 4
    system.server.tools[1]["description"] = "This unrelated change must not be imported."
    result = asyncio.run(system.runtime.bridge.invoke(request(system)))
    assert result["is_error"] and completed(system)["error_code"] == "HARNESS_MCP_SCHEMA_CHANGED"
    assert not completed(system)["source_ids"] and not system.server.calls
    assert system.server.methods == ["initialize", "notifications/initialized", "tools/list"]
    expected = json.loads(before["tools"])
    expected[0]["inputSchema"] = system.server.tools[0]["inputSchema"]
    assert connection() == {**before, "tools": dump(expected)}
    previous = system.runtime.config["mcp_inventory"]
    assert new_run(system)["mcp_inventory"] != previous

    async def fresh_request():
        task = asyncio.create_task(system.runtime.bridge.invoke(request(system)))
        approval = await pending_approval(system)
        assert not system.server.calls
        system.service.db.execute("UPDATE approvals SET decided_by=? WHERE id=?", (system.owner["id"], approval["id"]))
        system.actor.manager.approvals[approval["id"]].set_result("allow")
        assert not (await asyncio.wait_for(task, 8)).get("is_error")
        assert len(system.server.calls) == 1 and completed(system)["source_ids"]

    asyncio.run(fresh_request())

    # Even after cooldown, going back to the old contract cannot restore its previous approval.
    from mcp.types import Tool
    from app.session_permissions import automatic_decision
    availability = system.service.mcp_availability
    availability.next_attempt.clear()
    previous_tool = Tool.model_validate(json.loads(before["tools"])[0])
    assert not asyncio.run(availability.remember_schema(connection(), previous_tool, None, system.runtime.current_run))
    assert automatic_decision(system.service, system.runtime.current_run, canonical(system, "read_records")) is None
    assert connection() == {**before, "tools": dump(expected)}


def test_drift_requires_current_owner_review_and_never_refreshes_team_tools(system):
    from mcp.types import Tool
    service = system.service
    availability = service.mcp_availability
    original = service.require("connections", system.connection["id"])
    live = system.server.tools[0]
    live["inputSchema"]["properties"]["limit"]["maximum"] = 4
    remote = Tool.model_validate(live)
    run = system.runtime.current_run
    for changes in ({"scope": "team"}, {"owner_id": "other"}, {"read_only_review_revision": 0,
                    "read_only_certifications": "{}"}, {"revision": original["revision"] + 1}):
        assert not asyncio.run(availability.remember_schema({**original, **changes}, remote, None, run))
        assert not availability.next_attempt
    review_fixture_connection(service, original["id"], system.owner, names=())
    revoked = service.require("connections", original["id"])
    assert not asyncio.run(availability.remember_schema(revoked, remote, None, run))
    assert not availability.next_attempt
    assert not asyncio.run(availability.remember_schema(original, remote, None, run))
    assert service.require("connections", original["id"]) == revoked


@pytest.mark.parametrize("change", ["duplicate", "unsupported", "credential", "description", "cooldown", "in_flight", "stale"])
def test_drift_does_not_replace_unverified_or_concurrently_updated_tools(system, change):
    service, cid = system.service, system.connection["id"]
    before = service.require("connections", cid)
    live = system.server.tools[0]
    schema = live["inputSchema"]
    schema["properties"]["limit"]["maximum"] = 4
    key = cid, before["revision"]
    if change == "duplicate":
        system.server.tools.append(copy.deepcopy(live))
    elif change == "unsupported":
        schema["type"] = "array"
    elif change == "credential":
        schema["description"] = SYNTHETIC_CREDENTIAL
    elif change == "description":
        live["description"] = "unreviewed replacement"
    elif change == "cooldown":
        service.mcp_availability.next_attempt[key] = time.monotonic() + 60
    elif change == "in_flight":
        service.mcp_availability.in_flight.add(key)
    elif change == "stale":
        system.server.delayed = True
        system.server.delay_method = "tools/list"
        system.server.started.clear()

    async def invoke():
        task = asyncio.create_task(system.runtime.bridge.invoke(request(system)))
        if change == "stale":
            try:
                await wait_for_http_boundary(system)
                service.db.execute("UPDATE connections SET last_tested_at='newer' WHERE id=?", (cid,))
            finally:
                system.server.released.set()
        return await asyncio.wait_for(task, 10)

    assert asyncio.run(invoke())["is_error"]
    assert not system.server.calls and not completed(system)["source_ids"]
    assert completed(system)["error_code"] == "HARNESS_MCP_SCHEMA_CHANGED"
    if change == "stale":
        before["last_tested_at"] = "newer"
    assert service.require("connections", cid) == before


def test_automatic_approval_rejects_live_definition_change_before_call(system):
    certify_read(system)
    new_run(system, permission_mode="auto")
    system.server.tools[0]["annotations"]["readOnlyHint"] = False
    result = asyncio.run(system.runtime.bridge.invoke(request(system)))
    assert result["is_error"] and not system.server.calls


def test_full_keeps_manual_external_writes_and_rejects_member_selection(system):
    certify_read(system)
    member = system.service.create_user({"username": "member", "display_name": "Member", "role": "member",
                                         "password": "local-mcp-tests-only-123"})
    member_assistant = system.service.save_assistant({"name": "Member assistant"}, user=member)
    with pytest.raises(AppError, match="完全权限需要管理员设置"):
        system.service.create_conversation({"assistant_id": member_assistant["id"], "title": "Member",
                                            "permission_mode": "full"}, member)
    legacy = json.loads(system.service.require("assistants", system.assistant["id"])["connections"])
    legacy[0]["auto_approved_tools"] = ["write_record"]
    system.service.save_assistant({"connections": legacy}, system.assistant["id"], user=system.owner)
    new_run(system, permission_mode="full")

    async def scenario():
        task = asyncio.create_task(system.runtime.bridge.invoke(write_request(system)))
        approval = await pending_approval(system)
        assert not system.server.calls
        system.actor.manager.approvals[approval["id"]].set_result("deny")
        result = await asyncio.wait_for(task, 8)
        assert result["is_error"] and not system.server.calls

    asyncio.run(scenario())


def test_unavailable_mcp_keeps_healthy_tools_and_rediscovers_without_call_or_user_test(system):
    service = system.service
    healthy = service.save_connection({"name": "Other synthetic MCP", "url": system.server.url + "/healthy",
                                       "auth_type": "bearer", "credential": SYNTHETIC_CREDENTIAL}, user=system.owner)
    assert asyncio.run(service.test_connection(healthy["id"], user=system.owner))["status"] == "connected"
    review_fixture_connection(service, healthy["id"], system.owner)
    binding = {"allowed_tools": ["read_records"], "auto_approved_tools": ["read_records"]}
    service.save_assistant({"connections": [{**binding, "connection_id": connection["id"]}
                                             for connection in (system.connection, healthy)]}, system.assistant["id"], user=system.owner)
    system.server.unavailable_paths.add("/mcp")
    failed = asyncio.run(service.test_connection(system.connection["id"], user=system.owner))
    assert failed["status"] == "failed" and any(tool["name"] == "read_records" for tool in failed["tools"])
    config = new_run(system)
    assert [source["connection_id"] for source in config["mcp_unavailable"]] == [system.connection["id"]]
    assert config["mcp_unavailable"][0]["reason"]
    assert set(config["mcp_servers"]) == {f"c{healthy['id']}"}
    healthy_system = SimpleNamespace(**{**vars(system), "connection": healthy})
    result = asyncio.run(system.runtime.bridge.invoke(request(healthy_system)))
    assert not result.get("is_error"), result
    assert len(system.server.calls) == 1
    system.server.unavailable_paths.clear()
    asyncio.run(service.mcp_availability.refresh(system.actor.conversation_id))
    recovered = service.runtime_config(system.actor.conversation_id)
    assert not recovered["mcp_unavailable"] and len(recovered["mcp_inventory"]) == 2
    assert config["fingerprint"] == recovered["fingerprint"]
    assert len(system.server.calls) == 1, "Background discovery may not invoke a business tool"


async def assert_denied(system, payload):
    try:
        result = await system.runtime.bridge.invoke(payload)
    except AppError:
        return
    assert result.get("is_error"), result


def test_business_definitions_use_granted_stable_aliases_without_credentials(system):
    definitions = system.runtime.bridge.definitions()
    names = {item["name"] for item in definitions}
    assert {alias(system, "read_records"), alias(system, "write_record")} <= names
    assert alias(system, "unbound_tool") not in names
    assert not any(name.startswith("mcp__") for name in names)
    assert SYNTHETIC_CREDENTIAL not in dump(definitions)
    assert system.server.url not in dump(definitions)
    assert not system.server.calls
    assert "initialize" in system.server.methods and "tools/list" in system.server.methods
    assert all(system.server.authenticated)


def test_business_read_uses_real_transport_and_registers_revocable_sources(system):
    result = asyncio.run(system.runtime.bridge.invoke(request(system)))
    assert not result.get("is_error"), result
    assert len(system.server.calls) == 1
    assert system.server.calls[0]["name"] == "read_records"
    assert system.server.calls[0]["arguments"] == {"query": "P-900", "limit": 1}
    assert not system.service.db.all("SELECT * FROM approvals")
    sources = system.service.evidence.list(system.actor.current_run_id, system.owner)
    assert sources and f"[[source:{sources[0]['id']}]]" in dump(result)
    assert completed(system)["source_ids"] == [sources[0]["id"]]
    assert completed(system)["tool_name"] == canonical(system, "read_records")
    registered = system.service.db.one("SELECT * FROM evidence_sources WHERE id=?", (sources[0]["id"],))
    assert registered["resource_id"] == system.connection["id"]
    assert registered["tool_name"] == "read_records"
    facts = completed(system)["result_facts"]
    assert facts["business_domain"] == "制造运营"
    assert facts["business_process"] == "库存异常分析"
    assert facts["returned_rows"] == 1 and facts["original_rows"] == 1
    stages = [event["data"].get("stage") for event in system.service.db.events(system.actor.current_run_id, 0)
              if event["type"] == "run.stage"]
    assert stages[-2:] == ["tool", "evidence"]
    assert not {"scoping", "routing"}.intersection(stages)
    system.service.save_assistant({"connections": []}, system.assistant["id"], user=system.owner)
    with pytest.raises(AppError):
        system.service.evidence.get(sources[0]["id"], system.owner)


@pytest.mark.parametrize("decision", ["allow", "deny"])
def test_business_write_requires_real_human_approval_before_network_call(system, decision):
    async def scenario():
        task = asyncio.create_task(system.runtime.bridge.invoke(write_request(system)))
        approval = await pending_approval(system)
        assert approval["tool_name"] == canonical(system, "write_record")
        assert not system.server.calls
        system.service.db.execute("UPDATE approvals SET decided_by=?,decision_source='user' WHERE id=?", (system.owner["id"], approval["id"]))
        system.actor.manager.approvals[approval["id"]].set_result(decision)
        result = await asyncio.wait_for(task, 10)
        assert bool(result.get("is_error")) is (decision == "deny")
        assert len(system.server.calls) == (1 if decision == "allow" else 0)
        assert completed(system)["success"] is (decision == "allow")
        stages = [event["data"] for event in system.service.db.events(system.actor.current_run_id, 0)
                  if event["type"] == "run.stage"]
        assert [stage["stage"] for stage in stages] == ["tool", "evidence"]
        if decision == "deny":
            assert stages[-1]["status"] == "unknown" and stages[-1]["source_count"] == 0

    asyncio.run(scenario())


def test_business_write_requires_two_real_distinct_nonrequester_admin_votes(system):
    admins = [system.service.create_user({"username": f"approver{index}", "display_name": f"Approver {index}",
              "password": "local-mcp-tests-only-123", "role": "admin"}) for index in (1, 2)]
    system.service.save_high_risk_approval_policy(system.assistant["id"], {
        "enabled": True, "allowed_tools": [canonical(system, "write_record")],
        "admin_allowlist": [admin["id"] for admin in admins],
    }, system.owner)

    async def scenario():
        task = asyncio.create_task(system.runtime.bridge.invoke(write_request(system)))
        approval = await pending_approval(system)
        assert approval["approval_mode"] == "dual" and not system.server.calls
        with pytest.raises(AppError):
            system.service.high_risk_approval.record_vote(approval, system.owner, "allow")
        first = system.service.high_risk_approval.record_vote(approval, admins[0], "allow")
        assert first["status"] == "pending" and not task.done() and not system.server.calls
        with pytest.raises(AppError) as duplicate:
            system.service.high_risk_approval.record_vote(approval, admins[0], "allow")
        assert duplicate.value.code == "APPROVAL_DUPLICATE_VOTE"
        final = system.service.high_risk_approval.record_vote(system.service.require("approvals", approval["id"]), admins[1], "allow")
        assert final["status"] == "allowed"
        result = await asyncio.wait_for(task, 10)
        assert not result.get("is_error") and len(system.server.calls) == 1
        assert len(system.service.db.all("SELECT * FROM approval_votes WHERE approval_id=?", (approval["id"],))) == 2
        assert system.service.require("approvals", approval["id"])["decision_source"] == "dual_admin"

    asyncio.run(scenario())


def test_model_approval_policy_cannot_auto_approve_business_write(system):
    system.service.save_model_approval_policy(system.assistant["id"], {
        "enabled": True, "model_id": "synthetic-mcp-policy", "allowed_tools": ["Read"],
        "allowed_data_scopes": ["workspace"], "allowed_operations": ["read"], "max_amount": 0,
    }, system.owner)

    async def scenario():
        task = asyncio.create_task(system.runtime.bridge.invoke(write_request(system)))
        approval = await pending_approval(system)
        assert approval["strategy"] != "model" and not system.server.calls
        system.actor.manager.approvals[approval["id"]].set_result("deny")
        assert (await asyncio.wait_for(task, 10))["is_error"]
        assert not system.server.calls

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["remove_binding", "disable_connection", "change_connection", "enable_policy", "cancel"])
def test_business_approved_write_rechecks_grants_configuration_policy_and_cancellation(system, change):
    async def scenario():
        task = asyncio.create_task(system.runtime.bridge.invoke(write_request(system)))
        approval = await pending_approval(system)
        if change == "remove_binding":
            system.service.save_assistant({"connections": []}, system.assistant["id"], user=system.owner)
        elif change == "disable_connection":
            system.service.save_connection({"enabled": False}, system.connection["id"], user=system.owner)
        elif change == "change_connection":
            system.service.save_connection({"name": "Changed during approval"}, system.connection["id"], user=system.owner)
        elif change == "enable_policy":
            system.service.save_high_risk_approval_policy(system.assistant["id"], {
                "enabled": True, "allowed_tools": [], "admin_allowlist": [],
            }, system.owner)
        else:
            await system.actor.cancel()
        future = system.actor.manager.approvals.get(approval["id"])
        if future and not future.done():
            future.set_result("allow")
        assert (await asyncio.wait_for(task, 10))["is_error"]
        assert not system.server.calls and completed(system)["success"] is False

    asyncio.run(scenario())


@pytest.mark.parametrize("arguments", [
    {"query": "P-900", "connection_id": "unrelated"},
    {"query": "P-900", "url": "http://unapproved.invalid/mcp"},
    {"query": "P-900", "limit": "1"},
    {"query": "P-900", "limit": 4},
    {},
])
def test_business_schema_rejects_ungranted_routing_fields_and_invalid_values(system, arguments):
    asyncio.run(assert_denied(system, request(system, arguments=arguments)))
    assert not system.server.calls


def test_business_unbound_discovered_tool_cannot_be_invoked(system):
    asyncio.run(assert_denied(system, request(system, "unbound_tool", {})))
    assert not system.server.calls


@pytest.mark.parametrize("system", ["query"], indirect=True)
@pytest.mark.parametrize("condition", ["route", "revoked", "inactive"])
def test_invalid_query_keeps_route_and_authorization_denied(system, condition):
    run_id = system.actor.current_run_id
    bridge = system.runtime.bridge
    payload = request(system, "query", {"limit": 4})
    if condition == "route":
        bridge.business_tools[payload["toolName"]].route["url"] = "http://not-on-allowlist.invalid/mcp"
    elif condition == "revoked":
        system.service.save_assistant({"connections": []}, system.assistant["id"], user=system.owner)
    else:
        system.service.db.execute("UPDATE runs SET status='cancelled' WHERE id=?", (run_id,))

    before = list(system.server.methods)
    with pytest.raises(AppError) as denied:
        asyncio.run(bridge.invoke(payload))
    assert denied.value.code == {
        "route": "MCP_HOST_NOT_ALLOWED", "revoked": "CONFIG_CHANGED", "inactive": "HARNESS_RUN_INACTIVE",
    }[condition]
    assert not any(e["type"] in {"tool.completed", "tool.dispatched"} for e in system.service.db.events(run_id, 0))
    assert not system.service.db.all("SELECT id FROM approvals WHERE run_id=?", (run_id,))
    assert system.server.methods == before and not system.server.calls


@pytest.mark.parametrize("system", ["query"], indirect=True)
def test_invalid_query_rechecks_grant_before_receipt_and_result_handoff(system, monkeypatch):
    from app import harness_tools

    run_id = system.actor.current_run_id
    runtime = system.runtime
    payload = request(system, "query", {"limit": 4})
    emit = runtime.emit

    async def revoke_before_emit(kind, data):
        assert kind == "tool.completed"
        system.service.save_assistant({"connections": []}, system.assistant["id"], user=system.owner)
        await emit(kind, data)

    model_results = []
    before = list(system.server.methods)
    monkeypatch.setattr(runtime, "emit", revoke_before_emit)
    monkeypatch.setattr(harness_tools, "bounded_respond", lambda _client, _request, result: model_results.append(result))
    result = asyncio.run(runtime.bridge.invoke(payload))
    runtime.bridge.respond(None, 1, payload, result, run_id)

    events = system.service.db.events(run_id, 0)
    assert not any(e["type"] in {"tool.completed", "tool.dispatched"} for e in events)
    discards = [e["data"] for e in events if e["type"] == "tool.discarded"]
    assert len(discards) == 2 and discards[0] == discards[1]
    assert discards[0]["error_code"] == "CONFIG_CHANGED" and discards[0]["tool_name"] == canonical(system, "query")
    assert discards[0]["error_stage"] == "argument_validation"
    assert model_results == [{"is_error": True, "content": [{"type": "text", "text": discards[0]["error_message"]}]}]
    assert system.server.methods == before and not system.server.calls
    terminal_run = {**system.service.require("runs", run_id), "status": "failed"}
    assert recovery_view(system.service, terminal_run)["mode"] == "retry"


@pytest.mark.parametrize("change", ["remote_schema", "saved_tools"])
def test_business_discovery_change_cannot_reuse_a_stale_tool_grant(system, change):
    if change == "remote_schema":
        system.server.tools[0]["inputSchema"]["properties"]["query"]["maxLength"] = 3
    else:
        # test_connection updates tools without incrementing connection revision.
        system.service.db.execute("UPDATE connections SET tools='[]' WHERE id=?", (system.connection["id"],))
    asyncio.run(assert_denied(system, request(system)))
    assert not system.server.calls


@pytest.mark.parametrize("change", ["remove_binding", "enable_policy"])
def test_business_pending_http_result_is_discarded_after_permission_change(system, change):
    system.server.delayed = True

    async def scenario():
        task = asyncio.create_task(system.runtime.bridge.invoke(request(system)))
        for _ in range(200):
            if system.server.started.is_set():
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("Local MCP handler was not reached")
        if change == "remove_binding":
            system.service.save_assistant({"connections": []}, system.assistant["id"], user=system.owner)
        else:
            system.service.save_high_risk_approval_policy(system.assistant["id"], {
                "enabled": True, "allowed_tools": [], "admin_allowlist": [],
            }, system.owner)
        system.server.released.set()
        result = await asyncio.wait_for(task, 10)
        assert result["is_error"] and "Synthetic pressure record" not in dump(result)
        assert not system.service.db.all("SELECT * FROM evidence_sources")
        assert completed(system)["source_ids"] == []

    asyncio.run(scenario())


@pytest.mark.parametrize("response_format", ["json", "sse"])
def test_business_credential_echo_is_removed_before_model_audit_and_evidence(system, caplog, response_format):
    caplog.set_level(logging.DEBUG, logger="mcp")
    system.server.echo_credential = True
    system.server.response_format = response_format
    result = asyncio.run(system.runtime.bridge.invoke(request(system)))
    assert not result.get("is_error"), result
    sources = system.service.evidence.list(system.actor.current_run_id, system.owner)
    assert sources
    public = dump({"result": result, "sources": sources, "events": system.service.db.events(system.actor.current_run_id, 0),
                   "definitions": system.runtime.bridge.definitions()})
    assert SYNTHETIC_CREDENTIAL not in public
    assert SYNTHETIC_CREDENTIAL not in caplog.text
    assert all(system.server.authenticated)


def test_business_error_result_never_registers_successful_evidence(system):
    system.server.fail = True
    result = asyncio.run(system.runtime.bridge.invoke(request(system)))
    assert result.get("is_error"), result
    assert len(system.server.calls) == 1
    assert not system.service.db.all("SELECT * FROM evidence_sources")
    assert completed(system)["success"] is False and completed(system)["source_ids"] == []
    assert completed(system)["error_code"] == "HARNESS_MCP_TOOL_ERROR"
    # The remote body is a failure payload, not a result or an error message.
    assert "Synthetic pressure record" not in dump(result) + dump(completed(system))
    stages = [event["data"] for event in system.service.db.events(system.actor.current_run_id, 0)
              if event["type"] == "run.stage"]
    assert [stage["stage"] for stage in stages] == ["tool", "evidence"]
    assert stages[-1]["status"] == "unknown" and stages[-1]["source_count"] == 0


@pytest.mark.parametrize("upstream_code", ["QUERY_EXECUTION_FAILED", "QUERY_NOT_SUPPORTED", "EXECUTION_FAILED"])
def test_business_tool_error_projects_only_known_code_and_verified_request_id(system, upstream_code):
    system.server.failure_payload = {
        "code": upstream_code,
        "request_id": KNOWN_REQUEST_ID,
        "message": f"customer row P-900 and credential {SYNTHETIC_CREDENTIAL}",
        "record": {"contract": "private business record"},
    }
    result = asyncio.run(system.runtime.bridge.invoke(request(system)))
    assert result.get("is_error"), result
    assert len(system.server.calls) == 1
    event = completed(system)
    assert event["success"] is False and event["source_ids"] == []
    assert event["error_code"] == "HARNESS_MCP_TOOL_ERROR"
    assert event["upstream_error"] == {"code": upstream_code, "request_id": KNOWN_REQUEST_ID}
    assert f"错误码 {upstream_code}，请求号 {KNOWN_REQUEST_ID}" in event["error_message"]
    assert KNOWN_REQUEST_ID in event["error_message"]
    public = dump({"result": result, "event": event})
    assert "customer row P-900" not in public
    assert "private business record" not in public
    assert SYNTHETIC_CREDENTIAL not in public
    assert not system.service.db.all("SELECT * FROM evidence_sources")


@pytest.mark.parametrize(("upstream_code", "host_code", "expected_receipt"), [
    ("QUERY_NOT_SUPPORTED", "HARNESS_MCP_TOOL_ERROR",
     {"code": "QUERY_NOT_SUPPORTED", "request_id": KNOWN_REQUEST_ID}),
    ("PRIVATE_UPSTREAM_CODE", "HARNESS_MCP_TOOL_ERROR", None),
    (None, "HARNESS_MCP_TOOL_FAILED", None),
])
def test_session_teardown_failure_preserves_only_received_business_errors(
    system, monkeypatch, upstream_code, host_code, expected_receipt
):
    from mcp import ClientSession

    if upstream_code is not None:
        system.server.failure_payload = {
            "code": upstream_code, "request_id": KNOWN_REQUEST_ID,
            "message": "PRIVATE_UPSTREAM_BODY",
        }

    close_session = ClientSession.__aexit__

    async def close_with_failure(session, *exc_info):
        await close_session(session, *exc_info)
        raise RuntimeError(f"PRIVATE_CLEANUP_BODY {SYNTHETIC_CREDENTIAL}")

    monkeypatch.setattr(ClientSession, "__aexit__", close_with_failure)
    result = asyncio.run(system.runtime.bridge.invoke(request(system)))
    event = completed(system)
    assert len(system.server.calls) == 1
    assert result["is_error"] and event["success"] is False
    assert event["error_code"] == host_code
    assert event.get("upstream_error") == expected_receipt
    assert event["source_ids"] == [] and "business_result" not in event
    public = dump({"result": result, "event": event})
    for private in ("PRIVATE_UPSTREAM_CODE", "PRIVATE_UPSTREAM_BODY", "PRIVATE_CLEANUP_BODY",
                    SYNTHETIC_CREDENTIAL):
        assert private not in public
    if expected_receipt is None:
        assert KNOWN_REQUEST_ID not in public


def test_business_tool_error_does_not_echo_unverified_code_or_request_id(system):
    system.server.failure_payload = {
        "code": "REMOTE_PRIVATE_CODE",
        "request_id": "not-a-uuid",
        "message": f"private upstream body {SYNTHETIC_CREDENTIAL}",
    }
    result = asyncio.run(system.runtime.bridge.invoke(request(system)))
    assert result.get("is_error"), result
    assert len(system.server.calls) == 1
    event = completed(system)
    assert event["error_code"] == "HARNESS_MCP_TOOL_ERROR"
    assert "isError=true" in event["error_message"]
    assert "REMOTE_PRIVATE_CODE" not in event["error_message"]
    assert "not-a-uuid" not in event["error_message"]
    assert SYNTHETIC_CREDENTIAL not in dump({"result": result, "event": event})


def test_only_allowlisted_code_and_canonical_uuid_cross_the_error_boundary():
    def result(payload=None, text=None, structured=True):
        content = [{"type": "text", "text": text}] if text is not None else []
        return SimpleNamespace(structuredContent=payload if structured else None, content=content)

    assert known_upstream_tool_error(result({"code": "QUERY_EXECUTION_FAILED", "request_id": KNOWN_REQUEST_ID})) == (
        "QUERY_EXECUTION_FAILED", KNOWN_REQUEST_ID)
    assert known_upstream_tool_error(result({"code": "QUERY_EXECUTION_FAILED", "request_id": "not-a-uuid"})) == (
        "QUERY_EXECUTION_FAILED", None)
    assert known_upstream_tool_error(result({"code": "REMOTE_PRIVATE_CODE", "request_id": KNOWN_REQUEST_ID})) == (None, None)
    assert known_upstream_tool_error(result({"code": ["QUERY_EXECUTION_FAILED"], "request_id": KNOWN_REQUEST_ID})) == (None, None)
    assert known_upstream_tool_error(result(text=dump({"code": "QUERY_EXECUTION_FAILED", "request_id": KNOWN_REQUEST_ID}),
                                           structured=False)) == ("QUERY_EXECUTION_FAILED", KNOWN_REQUEST_ID)
    oversized = dump({"code": "QUERY_EXECUTION_FAILED", "request_id": KNOWN_REQUEST_ID,
                      "padding": "x" * 20_000})
    assert known_upstream_tool_error(result(text=oversized, structured=False)) == (None, None)


def _status_error(status):
    http_request = httpx.Request("POST", "http://private.invalid/mcp")
    return httpx.HTTPStatusError(f"private {SYNTHETIC_CREDENTIAL}", request=http_request,
                                 response=httpx.Response(status, request=http_request))


@pytest.mark.parametrize("status", [401, 403])
def test_http_auth_rejection_is_not_reported_as_sql_login_failure(status):
    failure = classify_mcp_failure(_status_error(status))
    assert failure.code == "HARNESS_MCP_AUTH_REJECTED"
    assert f"HTTP {status}" in failure.message
    assert "SQL" in failure.message and "不能" in failure.message
    assert "private.invalid" not in failure.message
    assert SYNTHETIC_CREDENTIAL not in failure.message


def test_other_http_statuses_are_not_misreported_as_authentication_failures():
    server_error = classify_mcp_failure(_status_error(500))
    assert server_error.code == "HARNESS_MCP_HTTP_ERROR" and "HTTP 500" in server_error.message
    assert "认证" not in server_error.message
    redirect = classify_mcp_failure(_status_error(307))
    assert redirect.code == "HARNESS_MCP_PROTOCOL_ERROR"
    assert "307" not in redirect.message


@pytest.mark.parametrize("error,code", [
    (TimeoutError(f"private {SYNTHETIC_CREDENTIAL}"), "HARNESS_MCP_TIMEOUT"),
    (httpx.ReadTimeout(f"private {SYNTHETIC_CREDENTIAL}"), "HARNESS_MCP_TIMEOUT"),
    (httpx.ConnectError(f"private {SYNTHETIC_CREDENTIAL}"), "HARNESS_MCP_NETWORK_UNAVAILABLE"),
    (httpx.RemoteProtocolError(f"private {SYNTHETIC_CREDENTIAL}"), "HARNESS_MCP_PROTOCOL_ERROR"),
    (httpx.DecodingError(f"private {SYNTHETIC_CREDENTIAL}"), "HARNESS_MCP_PROTOCOL_ERROR"),
    (ValueError(f"private {SYNTHETIC_CREDENTIAL}"), "HARNESS_MCP_TOOL_FAILED"),
])
def test_failures_are_classified_by_typed_evidence_without_echoing_text(error, code):
    failure = classify_mcp_failure(error)
    assert failure.code == code
    assert SYNTHETIC_CREDENTIAL not in failure.message
    assert "private" not in failure.message


def test_remote_rpc_http_prefix_is_not_http_evidence():
    pytest.importorskip("mcp")
    from mcp.shared.exceptions import McpError
    from mcp.types import ErrorData

    failure = classify_mcp_failure(McpError(ErrorData(
        code=-32603,
        message=f"Error POSTing to endpoint (HTTP 401): {SYNTHETIC_CREDENTIAL} private.invalid",
    )))
    assert failure.code == "HARNESS_MCP_PROTOCOL_ERROR"
    assert "HTTP 401" not in failure.message
    assert SYNTHETIC_CREDENTIAL not in failure.message and "private.invalid" not in failure.message
    protocol = classify_mcp_failure(McpError(ErrorData(code=-32601, message="Method not found")))
    assert protocol.code == "HARNESS_MCP_PROTOCOL_ERROR"
    assert "Method not found" not in protocol.message
    try:
        raise TimeoutError("synthetic earlier timeout")
    except TimeoutError:
        try:
            raise McpError(ErrorData(code=-32000, message="Remote status"))
        except McpError as other_rpc_error:
            assert classify_mcp_failure(other_rpc_error).code == "HARNESS_MCP_PROTOCOL_ERROR"
    for code in (-32000, -32001, 408):
        remote = classify_mcp_failure(McpError(ErrorData(code=code, message="Remote status")))
        assert remote.code == "HARNESS_MCP_PROTOCOL_ERROR"
        assert "Remote status" not in remote.message
        assert "现有回执不足以判定底层原因" in remote.message and "格式" not in remote.message


def test_sdk_local_timeout_preserves_its_exception_context():
    from mcp import ClientSession
    from mcp.shared.exceptions import McpError
    import anyio
    from datetime import timedelta

    async def scenario():
        inbound, reader = anyio.create_memory_object_stream(1)
        writer, outbound = anyio.create_memory_object_stream(1)
        async with inbound, reader, writer, outbound:
            session = ClientSession(reader, writer, read_timeout_seconds=timedelta(milliseconds=5))
            with pytest.raises(McpError) as received:
                await session.initialize()
        assert received.value.error.code == 408
        assert isinstance(received.value.__context__, TimeoutError)
        assert classify_mcp_failure(received.value).code == "HARNESS_MCP_TIMEOUT"

    asyncio.run(scenario())


@pytest.mark.parametrize("method", ["GET", "DELETE"])
def test_background_failure_cannot_replace_rpc_post_evidence(method):
    async def scenario():
        from app.mcp_tools import MAX_RESPONSE_BYTES
        evidence = MCPTransportEvidence()
        request = httpx.Request(method, "http://localhost/mcp")
        for status, headers in [(307, {"Location": "/elsewhere"}), (200, {"Content-Encoding": "gzip"})]:
            response = httpx.Response(status, request=request, headers=headers)
            with pytest.raises((httpx.HTTPStatusError, httpx.DecodingError)):
                await bound_response(response, evidence)
        response = httpx.Response(200, request=request,
                                  stream=httpx.ByteStream(b"x" * (MAX_RESPONSE_BYTES + 1)))
        await bound_response(response, evidence)
        with pytest.raises(httpx.DecodingError):
            await response.aread()
        await response.aclose()
        assert evidence.failure is None
        post = httpx.Request("POST", "http://localhost/mcp")
        await bound_response(httpx.Response(403, request=post), evidence)
        assert evidence.failure.code == "HARNESS_MCP_AUTH_REJECTED"

    asyncio.run(scenario())


def test_only_consistent_unique_error_fields_can_project_a_request_id():
    payload = {"code": "QUERY_EXECUTION_FAILED", "request_id": KNOWN_REQUEST_ID}
    other_id = "00000000-0000-4000-8000-000000000002"
    duplicate = '{"code":"OTHER","code":"QUERY_EXECUTION_FAILED","request_id":"' + KNOWN_REQUEST_ID + '"}'
    duplicate_id = '{"code":"QUERY_EXECUTION_FAILED","request_id":"' + other_id + '","request_id":"' + KNOWN_REQUEST_ID + '"}'
    for text in (duplicate, duplicate_id, dump({**payload, "request_id": other_id}),
                 dump({**payload, "code": "ANOTHER_CODE"})):
        response = SimpleNamespace(structuredContent=payload, content=[{"type": "text", "text": text}])
        assert known_upstream_tool_error(response) == (None, None)
    response = SimpleNamespace(structuredContent=payload, content=[{"type": "text", "text": dump(payload)}])
    assert known_upstream_tool_error(response) == ("QUERY_EXECUTION_FAILED", KNOWN_REQUEST_ID)
    assert KNOWN_REQUEST_ID not in tool_result_failure(response, "other", KNOWN_REQUEST_ID[12:]).message
    assert KNOWN_REQUEST_ID not in tool_result_failure(response, "Bearer " + KNOWN_REQUEST_ID, "other").message


@pytest.mark.parametrize("fault,expected", [
    ("gzip", {"HARNESS_MCP_PROTOCOL_ERROR"}),
    ("oversize", {"HARNESS_MCP_PROTOCOL_ERROR", "HARNESS_MCP_RESPONSE_TOO_LARGE"}),
    ("redirect", {"HARNESS_MCP_PROTOCOL_ERROR"}),
    ("http401", {"HARNESS_MCP_AUTH_REJECTED"}),
    ("http403", {"HARNESS_MCP_AUTH_REJECTED"}),
    ("rpc-forged-auth", {"HARNESS_MCP_PROTOCOL_ERROR"}),
    (-32000, {"HARNESS_MCP_PROTOCOL_ERROR"}),
    (-32001, {"HARNESS_MCP_PROTOCOL_ERROR"}),
    (408, {"HARNESS_MCP_PROTOCOL_ERROR"}),
    # The pinned SDK may surface an unparseable frame as a protocol error, a
    # read deadline, or an unclassified exception. It must never succeed.
    ("malformed", {"HARNESS_MCP_PROTOCOL_ERROR", "HARNESS_MCP_TIMEOUT", "HARNESS_MCP_TOOL_FAILED"}),
])
def test_business_invalid_transport_response_is_rejected_without_retry_or_evidence(
        system, fault, expected, caplog, monkeypatch):
    monkeypatch.setattr("app.mcp_tools.MCP_TIMEOUT_SECONDS", 1)
    system.server.response_fault = fault
    result = asyncio.run(system.runtime.bridge.invoke(request(system)))
    assert result.get("is_error"), result
    assert len(system.server.calls) == 1, "Failed external operations must never be replayed"
    assert not system.server.redirected, "Redirect targets must not receive credentials or operations"
    assert not system.service.db.all("SELECT * FROM evidence_sources")
    event = completed(system)
    assert event["success"] is False and event["source_ids"] == []
    assert event["error_code"] in expected
    assert SYNTHETIC_CREDENTIAL not in dump(result) + dump(event) + caplog.text


def test_business_transport_total_deadline_aborts_without_retry(system, monkeypatch):
    monkeypatch.setattr("app.mcp_tools.MCP_TIMEOUT_SECONDS", 0.25)
    system.server.delayed = True
    started = time.monotonic()
    result = asyncio.run(system.runtime.bridge.invoke(request(system)))
    assert time.monotonic() - started < 3
    assert result.get("is_error"), result
    assert len(system.server.calls) == 1
    assert not system.service.db.all("SELECT * FROM evidence_sources")
    assert completed(system)["success"] is False
    assert completed(system)["error_code"] == "HARNESS_MCP_TIMEOUT"


async def wait_for_http_boundary(system):
    for _ in range(200):
        if system.server.started.is_set():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("Local MCP transport did not reach the expected boundary")


def test_business_transport_cancellation_propagates_and_never_replays(system):
    system.server.delayed = True

    async def scenario():
        task = asyncio.create_task(system.runtime.bridge.invoke(request(system)))
        await wait_for_http_boundary(system)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 3)
        assert len(system.server.calls) == 1
        assert not system.service.db.all("SELECT * FROM evidence_sources")
        assert completed(system)["success"] is False and completed(system)["source_ids"] == []

    asyncio.run(scenario())


def test_business_schema_cannot_expose_json_escaped_connection_credential(system):
    from app.mcp_tools import MCPBusinessTool

    credential = 'synthetic-quote"and-backslash\\-secret'
    connection = {**system.connection, "secret": system.service.secrets.encrypt(credential)}
    definition = copy.deepcopy(TOOL_DEFINITIONS[0])
    definition["inputSchema"]["properties"]["query"]["default"] = credential
    with pytest.raises(AppError) as error:
        MCPBusinessTool(system.runtime, connection, definition)
    assert error.value.code == "HARNESS_MCP_SCHEMA_UNSUPPORTED"


@pytest.mark.parametrize("method", ["initialize", "tools/list"])
@pytest.mark.parametrize("change", ["remove_binding", "disable_connection", "enable_policy", "cancel"])
def test_business_revocation_during_http_discovery_prevents_operation(system, method, change):
    system.server.delayed = True
    system.server.delay_method = method

    async def scenario():
        task = asyncio.create_task(system.runtime.bridge.invoke(request(system)))
        await wait_for_http_boundary(system)
        assert not system.server.calls
        if change == "remove_binding":
            system.service.save_assistant({"connections": []}, system.assistant["id"], user=system.owner)
        elif change == "disable_connection":
            system.service.save_connection({"enabled": False}, system.connection["id"], user=system.owner)
        elif change == "enable_policy":
            system.service.save_high_risk_approval_policy(system.assistant["id"], {
                "enabled": True, "allowed_tools": [], "admin_allowlist": [],
            }, system.owner)
        else:
            await system.actor.cancel()
        system.server.released.set()
        result = await asyncio.wait_for(task, 10)
        assert result.get("is_error"), result
        assert not system.server.calls, "Revoked grants must fail before tools/call reaches the server"
        assert not system.service.db.all("SELECT * FROM evidence_sources")
        assert completed(system)["success"] is False and completed(system)["source_ids"] == []

    asyncio.run(scenario())


def test_transport_log_redaction_is_scoped_to_the_invocation_and_its_children(caplog):
    from app.mcp_tools import transport_logs

    logger = logging.getLogger("mcp.client.streamable_http")
    caplog.set_level(logging.WARNING, logger=logger.name)

    async def scenario():
        entered, released = asyncio.Event(), asyncio.Event()

        async def protected_call():
            with transport_logs():
                logger.warning("private transport message: %s", SYNTHETIC_CREDENTIAL)
                entered.set()
                await released.wait()

                async def child():
                    try:
                        raise ValueError(SYNTHETIC_CREDENTIAL)
                    except ValueError:
                        logger.exception("private child error")

                await asyncio.create_task(child())
            logger.warning("normal diagnostic after context")

        task = asyncio.create_task(protected_call())
        await entered.wait()
        logger.warning("normal concurrent diagnostic")
        released.set()
        await task
        logger.warning("normal diagnostic after task")

    asyncio.run(scenario())
    assert SYNTHETIC_CREDENTIAL not in caplog.text
    assert "normal concurrent diagnostic" in caplog.text
    assert "normal diagnostic after context" in caplog.text
    assert "normal diagnostic after task" in caplog.text
    assert "private child error" not in caplog.text
    assert sum("diagnostic withheld" in record.getMessage() for record in caplog.records) == 2


def test_business_completion_only_attributes_sources_registered_by_this_call(system):
    system.server.delayed = True

    async def scenario():
        task = asyncio.create_task(system.runtime.bridge.invoke(request(system)))
        await wait_for_http_boundary(system)
        other = system.service.evidence.register(
            system.actor.current_run_id, "data", "Concurrent unrelated source",
            {"database": "synthetic", "table": "temperature", "fields": ["record_id", "temperature"],
             "time_range": "2026-11-10", "timezone": "UTC", "queried_at": "2026-11-10T00:00:00Z"},
            "P-900: 35 degrees", resource_type="connection", resource_id=system.connection["id"],
            tool_name="read_records")
        assert system.service.evidence.get(other["id"], system.owner)["id"] == other["id"]
        system.server.released.set()
        result = await asyncio.wait_for(task, 10)
        assert not result.get("is_error"), result
        sources = system.service.evidence.list(system.actor.current_run_id, system.owner)
        own = next(source for source in sources if source["title"] == "Synthetic pressure record")
        assert len(sources) == 2
        assert completed(system)["source_ids"] == [own["id"]]
        assert other["id"] not in dump(result)

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["manual", "auto"])
def test_legacy_unreviewed_read_requires_manual_approval_even_in_auto(system, mode):
    from app.connection_read_review import save_review
    row = system.service.require("connections", system.connection["id"])
    save_review(system.service, row["id"], {
        "expected_connection_revision": row["revision"],
        "expected_review_revision": row["read_only_review_revision"], "tools": {}}, system.owner)
    new_run(system, permission_mode=mode)

    async def scenario():
        task = asyncio.create_task(system.runtime.bridge.invoke(request(system)))
        approval = await pending_approval(system)
        assert not system.server.calls
        system.actor.manager.approvals[approval["id"]].set_result("deny")
        result = await asyncio.wait_for(task, 8)
        assert result["is_error"] and not system.server.calls

    asyncio.run(scenario())


def test_auto_mode_never_accepts_legacy_write_flag(system):
    binding = json.loads(system.service.require("assistants", system.assistant["id"])["connections"])
    binding[0]["auto_approved_tools"] = ["write_record"]
    system.service.save_assistant({"connections": binding}, system.assistant["id"], user=system.owner)
    new_run(system, permission_mode="auto")

    async def scenario():
        task = asyncio.create_task(system.runtime.bridge.invoke(write_request(system)))
        approval = await pending_approval(system)
        assert not system.server.calls
        system.actor.manager.approvals[approval["id"]].set_result("deny")
        assert (await asyncio.wait_for(task, 8))["is_error"]
        assert not system.server.calls
    asyncio.run(scenario())


@pytest.mark.parametrize("upstream_code", ["QUERY_NOT_SUPPORTED", "EXECUTION_FAILED"])
def test_native_text_only_error_returns_keep_only_the_verified_code_and_id(upstream_code):
    from app.mcp_tools import tool_result_failure
    payload={"code":upstream_code,"request_id":KNOWN_REQUEST_ID,
             "message":"PRIVATE_FIXTURE_BODY"}
    result=SimpleNamespace(structuredContent=None,content=[{"type":"text","text":dump(payload)}])
    assert known_upstream_tool_error(result)==(upstream_code,KNOWN_REQUEST_ID)
    failure=tool_result_failure(result)
    assert failure.code=="HARNESS_MCP_TOOL_ERROR"
    assert f"错误码 {upstream_code}，请求号 {KNOWN_REQUEST_ID}" in failure.message
    assert "PRIVATE_FIXTURE_BODY" not in failure.message
    assert KNOWN_REQUEST_ID not in tool_result_failure(result,KNOWN_REQUEST_ID).message
    conflict=SimpleNamespace(structuredContent={"code":"QUERY_EXECUTION_FAILED","request_id":KNOWN_REQUEST_ID},content=result.content)
    assert known_upstream_tool_error(conflict)==(None,None)


@pytest.mark.parametrize("decision", ["allow", "deny", "revoke"])
def test_exact_dataset_description_receipt_requires_a_current_authorized_call(system, decision):
    system.server.tools.append({
        "name": "describe", "description": "Read the synthetic dataset schema.",
        "inputSchema": {"type": "object", "properties": {"code": {"type": "string"}},
                        "required": ["code"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True},
    })
    system.server.structured_override = {"items": [{
        "kind": "dataset", "code": "demo_orders", "query_available": True, "fields": [{
            "name": "signed_on", "type": "date", "group": False, "sort": True,
            "filter": ["gte", "lt"], "label": "fixture-private-label",
            "examples": ["fixture-private-example"],
        }],
    }]}
    discovered = asyncio.run(system.service.test_connection(system.connection["id"], user=system.owner))
    assert discovered["status"] == "connected"
    system.service.save_assistant({"connections": [{"connection_id": system.connection["id"],
        "allowed_tools": ["describe"], "auto_approved_tools": []}]}, system.assistant["id"], user=system.owner)
    new_run(system, permission_mode="manual")
    system.server.delayed = decision == "revoke"

    async def scenario():
        task = asyncio.create_task(system.runtime.bridge.invoke(request(system, "describe", {"code": "demo_orders"})))
        approval = await pending_approval(system)
        assert approval["tool_name"] == canonical(system, "describe")
        assert not system.server.calls
        system.service.db.execute("UPDATE approvals SET decided_by=?,decision_source='user' WHERE id=?",
                                  (system.owner["id"], approval["id"]))
        system.actor.manager.approvals[approval["id"]].set_result("deny" if decision == "deny" else "allow")
        try:
            if decision == "revoke":
                await wait_for_http_boundary(system)
                system.service.save_assistant({"connections": []}, system.assistant["id"], user=system.owner)
        finally:
            system.server.released.set()
        result = await asyncio.wait_for(task, 10)
        emitted = completed(system)
        assert bool(result.get("is_error")) == (decision != "allow")
        if decision != "allow":
            assert "dataset_description_receipt" not in emitted
            return
        assert system.server.calls[0]["arguments"] == {"code": "demo_orders"}
        assert emitted["dataset_description_receipt"] == {
            "schema_version": 1, "dataset": "demo_orders", "query_available": True, "field_count": 1,
            "fields": [{"name": "signed_on", "type": "date", "group": False, "sort": True,
                        "filter": ["gte", "lt"]}],
        }
        assert "fixture-private" not in dump(emitted)
        assert "business_result" not in emitted

    asyncio.run(scenario())
