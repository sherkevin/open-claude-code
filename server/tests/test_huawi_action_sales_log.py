"""E03: real host approval and MCP on loopback; the log contract is synthetic."""
import asyncio
import copy
import json
import sqlite3
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest

from app.main import create_app
from app.runtime import RunManager
from app.security import AppError
from test_harness_mcp_tools import (
    SYNTHETIC_CREDENTIAL, TOOL_DEFINITIONS, canonical, completed, pending_approval,
    request as tool_request, system,
)


class FixtureLog:
    """Receiver owns transaction, deduplication and compensation in this fixture."""
    def __init__(self, db_path):
        self.path = db_path
        self.fail_before_commit = False
        self.lose_reply = False
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE entries(id TEXT PRIMARY KEY, parent TEXT, note TEXT);
                CREATE TABLE receipts(request TEXT PRIMARY KEY, arguments TEXT, reply TEXT);
            """)

    def entries(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT * FROM entries ORDER BY id").fetchall()

    def execute(self, args):
        key = args["request"]
        encoded = json.dumps(args, sort_keys=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT arguments,reply FROM receipts WHERE request=?", (key,)).fetchone()
            if previous:
                if previous[0] != encoded:
                    raise ValueError("request content changed")
                return json.loads(previous[1])
            action, target = args["action"], args["target"]
            if action == "add":
                db.execute("INSERT INTO entries VALUES(?,NULL,?)", (target, args["note"]))
            elif action == "reply":
                if not db.execute("SELECT 1 FROM entries WHERE id=? AND parent IS NULL", (target,)).fetchone():
                    raise ValueError("missing parent")
                db.execute("INSERT INTO entries VALUES(?,?,?)", (key, target, args["note"]))
            elif action == "withdraw":
                if db.execute("SELECT 1 FROM entries WHERE parent=?", (target,)).fetchone():
                    raise ValueError("withdraw replies first")
                if not db.execute("DELETE FROM entries WHERE id=?", (target,)).rowcount:
                    raise ValueError("unknown entry")
            else:
                raise ValueError("unknown action")
            if self.fail_before_commit:
                raise ValueError("synthetic failure before commit")
            reply = {"request": key, "action": action, "target": target}
            db.execute("INSERT INTO receipts VALUES(?,?,?)", (key, encoded, json.dumps(reply)))
        if self.lose_reply:
            raise ValueError("synthetic acknowledgement lost after commit")
        return reply


@pytest.fixture
def mcp_server(tmp_path):
    log = FixtureLog(tmp_path / "sales.sqlite")
    tools = copy.deepcopy(TOOL_DEFINITIONS)
    definition = tools[1]
    definition["inputSchema"] = {
        "type": "object", "properties": {
            "action": {"enum": ["add", "reply", "withdraw"]}, "target": {"type": "string"},
            "note": {"type": "string"}, "request": {"type": "string"},
        }, "required": ["action", "target", "note", "request"], "additionalProperties": False,
    }
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *unused):
            pass

        def do_POST(self):
            if self.headers.get("Authorization") != "Bearer " + SYNTHETIC_CREDENTIAL:
                self.send_error(401)
                return
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "id" not in body:
                self.send_response(202)
                self.end_headers()
                return
            method = body["method"]
            if method == "initialize":
                result = {"protocolVersion": body["params"]["protocolVersion"], "capabilities": {"tools": {}},
                          "serverInfo": {"name": "synthetic-sales", "version": "1"}}
            elif method == "tools/list":
                result = {"tools": tools}
            elif method == "tools/call" and body["params"]["name"] == "write_record":
                args = body["params"]["arguments"]
                calls.append(args)
                try:
                    reply = log.execute(args)
                    result = {"content": [{"type": "text", "text": json.dumps(reply)}]}
                except (sqlite3.IntegrityError, ValueError) as exc:
                    result = {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
            else:
                self.send_error(405)
                return
            data = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            yield SimpleNamespace(url=f"http://127.0.0.1:{http.server_port}/mcp", log=log, calls=calls,
                                  tools=tools)
        finally:
            http.shutdown()
            thread.join()


def args(action="add", target="synthetic-log", note="synthetic note", key="add-01"):
    return {"action": action, "target": target, "note": note, "request": key}


async def review(system, api, arguments, call_id, decision="allow"):
    payload = tool_request(system, "write_record", arguments)
    task = asyncio.create_task(system.runtime.bridge.invoke(dict(payload, callId=call_id)))
    row = await pending_approval(system)
    assert row["tool_name"] == canonical(system, "write_record")
    assert json.loads(row["arguments"]) == arguments
    endpoint = "/api/v1/approvals/" + row["id"] + "/decision"
    response = await api.post(endpoint, json={"decision": decision})
    assert response.status_code == 200, response.text
    result = await asyncio.wait_for(task, 8)
    assert system.service.require("approvals", row["id"])["decided_by"] == system.owner["id"]
    return result


def approval_api(system):
    app = create_app(system.service.settings)
    app.state.service = system.service
    app.state.login_attempts = {}
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


async def login(api, name="owner"):
    response = await api.post("/api/v1/auth/login", json={"username": name, "password": "local-mcp-tests-only-123"})
    assert response.status_code == 200, response.text


def test_approved_add_reply_and_ordered_compensation(system):
    async def scenario(api):
        await login(api)
        log = system.server.log
        add = args()
        assert log.entries() == []
        assert not (await review(system, api, add, "a")).get("is_error")
        assert log.entries() == [("synthetic-log", None, "synthetic note")]
        reply = args("reply", note="synthetic reply", key="reply-01")
        assert not (await review(system, api, reply, "b")).get("is_error")
        both = [("reply-01", "synthetic-log", "synthetic reply"), ("synthetic-log", None, "synthetic note")]
        assert log.entries() == both
        undo = args("withdraw", note="", key="undo-parent")
        assert (await review(system, api, undo, "c"))["is_error"]
        assert not completed(system)["success"] and log.entries() == both
        assert not (await review(system, api, args("withdraw", "reply-01", "", "undo-reply"), "d")).get("is_error")
        assert not (await review(system, api, undo, "e")).get("is_error")
        assert log.entries() == []
        assert len(system.server.calls) == 5
    run_api(system, scenario)


def run_api(system, scenario):
    async def run():
        async with approval_api(system) as api:
            await scenario(api)
    asyncio.run(run())


def test_deny_expire_change_identity_and_parameters(system):
    async def scenario(api):
        await login(api)
        assert (await review(system, api, args(), "denied", "deny"))["is_error"]
        assert not system.server.calls
        system.service.create_user({"username": "peer", "role": "member", "display_name": "Synthetic peer",
                                    "password": "local-mcp-tests-only-123"})
        payload = dict(tool_request(system, "write_record", args()), callId="scope")
        task = asyncio.create_task(system.runtime.bridge.invoke(payload))
        row = await pending_approval(system)
        endpoint = "/api/v1/approvals/" + row["id"] + "/decision"
        await login(api, "peer")
        assert (await api.post(endpoint, json={"decision": "allow"})).status_code in (403, 404)
        await login(api)
        changed = args(note="different note")
        assert (await api.post(endpoint, json={"decision": "allow", "arguments": changed})).status_code == 422
        assert system.service.require("approvals", row["id"])["status"] == "pending"
        assert not system.server.calls
        assert (await api.post(endpoint, json={"decision": "deny"})).status_code == 200
        assert (await task)["is_error"]
        system.service.settings.approval_seconds = 0.2
        expired = asyncio.create_task(system.runtime.bridge.invoke(dict(payload, callId="expired", arguments=changed)))
        row = await pending_approval(system)
        assert (await expired)["is_error"]
        assert system.service.require("approvals", row["id"])["decision_source"] == "timeout"
        assert not system.server.calls and system.server.log.entries() == []
    run_api(system, scenario)


def test_failed_commit_lost_receipt_and_retry(system):
    async def scenario(api):
        await login(api)
        log = system.server.log
        log.fail_before_commit = True
        assert (await review(system, api, args(), "failed"))["is_error"]
        assert log.entries() == []
        log.fail_before_commit, log.lose_reply = False, True
        assert (await review(system, api, args(), "uncertain"))["is_error"]
        after = log.entries()
        assert after == [("synthetic-log", None, "synthetic note")]
        log.lose_reply = False
        assert not (await review(system, api, args(), "retry")).get("is_error")
        with pytest.raises(AppError) as rejected:
            await system.runtime.bridge.invoke(dict(tool_request(system, "write_record", args()), callId="retry"))
        assert rejected.value.code == "HARNESS_TOOL_DENIED"
        assert len(system.server.calls) == 3
        assert (await review(system, api, args(note="changed content"), "conflict"))["is_error"]
        assert log.entries() == after
        assert len(system.server.calls) == 4
    run_api(system, scenario)


@pytest.mark.parametrize("receipt", ["lost", "oversized"])
def test_committed_write_without_receipt_replaces_retry_instruction(system, receipt):
    async def scenario(api):
        await login(api)
        log = system.server.log
        if receipt == "oversized":
            execute = log.execute
            log.execute = lambda data: {**execute(data), "description": "x" * 48_000}
        else:
            log.lose_reply = True
        assert (await review(system, api, args(), "lost"))["is_error"]
        assert log.entries() == [("synthetic-log", None, "synthetic note")]
        run_id = system.actor.current_run_id
        run = system.service.require("runs", run_id)
        synthetic = "新增失败，记录没有保存，请直接再发一次。"
        system.service.db.execute("UPDATE messages SET text=? WHERE id=?", (synthetic, run["assistant_message_id"]))
        RunManager(system.service).finish(run_id, "succeeded")
        final = system.service.require("messages", run["assistant_message_id"])["text"]
        assert final != synthetic
        assert "可能已经生效" in final and "核实对应记录" in final
        assert "不要直接重新提交" in final and "不会自动重试" in final and "不能确认" in final
        assert "没有保存" not in final and "再发一次" not in final
        assert len(system.server.calls) == 1
        assert system.service.require("runs", run_id)["status"] == "succeeded"
        correction = [event for event in system.service.db.events(run_id, 0)
                      if event["type"] == "business.outcome_uncertain"][0]["data"]
        assert correction["original_answer"] == synthetic
        assert correction["replacement"] == final
        assert len(correction["tool_call_ids"]) == 1
    run_api(system, scenario)


def test_read_only_failure_denied_and_successful_writes_keep_answer(system):
    async def scenario(api):
        await login(api)
        assert not (await review(system, api, args(target="kept-log"), "ok")).get("is_error")
        assert (await review(system, api, args(target="denied-log", key="denied"), "denied", "deny"))["is_error"]
        payload = tool_request(system, "read_records")
        assert (await system.runtime.bridge.invoke(dict(payload, callId="read-only-failure")))["is_error"]
        run_id = system.actor.current_run_id
        run = system.service.require("runs", run_id)
        original = "按本次审批结果处理完成。"
        system.service.db.execute("UPDATE messages SET text=? WHERE id=?", (original, run["assistant_message_id"]))
        RunManager(system.service).finish(run_id, "succeeded")
        assert system.service.require("messages", run["assistant_message_id"])["text"] == original
        assert not [event for event in system.service.db.events(run_id, 0)
                    if event["type"] == "business.outcome_uncertain"]
    run_api(system, scenario)


def test_cancelled_run_keeps_answer_after_uncertain_write(system):
    async def scenario(api):
        await login(api)
        system.server.log.lose_reply = True
        assert (await review(system, api, args(), "lost"))["is_error"]
        run_id = system.actor.current_run_id
        run = system.service.require("runs", run_id)
        original = "（运行已取消）"
        system.service.db.execute("UPDATE messages SET text=? WHERE id=?", (original, run["assistant_message_id"]))
        RunManager(system.service).finish(run_id, "cancelled")
        assert system.service.require("messages", run["assistant_message_id"])["text"] == original
        assert system.service.require("runs", run_id)["status"] == "cancelled"
        assert not [event for event in system.service.db.events(run_id, 0)
                    if event["type"] == "business.outcome_uncertain"]
    run_api(system, scenario)
