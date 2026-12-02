"""Integration: publish the actual authorized workbook even if the next model turn fails."""
import json
import os
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from urllib.request import Request, urlopen
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from app import private_detail_export as export
from app.main import create_app
from app.skill_discovery import CANONICAL as READ
from test_api import PASSWORD, login, send
from test_harness_mcp_tools import SYNTHETIC_CREDENTIAL, mcp_server
from test_harness_real_runtime import image_fixture_settings, model_server
from test_private_detail_export import REQUEST, page, scripted


@contextmanager
def limited_after_tool_result(upstream):
    """Proxy only the initial synthetic request; every post-tool request gets a real HTTP 429."""
    observed = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            request = self.rfile.read(int(self.headers["Content-Length"]))
            body = json.loads(request)
            last = body["messages"][-1]["content"]
            tool_results = [c for c in last if isinstance(c,dict) and c.get("type")=="tool_result"] if isinstance(last,list) else []
            if tool_results:
                observed.extend(tool_results)
                reply = json.dumps({"type":"error","error":{"type":"rate_limit_error",
                                   "message":"Rate limit exceeded after export."}}).encode()
                self.send_response(429)
                self.send_header("Content-Type","application/json")
                self.send_header("Retry-After","0")
                self.send_header("retry-after-ms","20")
            else:
                with urlopen(Request(upstream+"/messages",data=request,headers={"Content-Type":"application/json"}), timeout=5) as response:
                    reply = response.read()
                    self.send_response(response.status)
                    self.send_header("Content-Type",response.headers["Content-Type"])
            self.send_header("Content-Length",str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

    server = ThreadingHTTPServer(("127.0.0.1",0), Handler)
    thread = threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", observed
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


@pytest.mark.parametrize("model_server",[scripted],indirect=True)
def test_owner_download_after_final_model_failure(tmp_path,model_server,mcp_server):
    node,source=os.getenv("HARNESS_TEST_NODE"),os.getenv("HARNESS_TEST_SOURCE")
    if not node or not source:
        pytest.skip("requires pinned Node Harness")
    upstream,_=model_server
    unique="OWNER_ONLY_AFTER_LIMIT"
    mcp_server.tools=[{"name":"query","description":"Synthetic detail query","inputSchema":{"type":"object"}}]
    mcp_server.structured_override=page({"dataset":REQUEST["dataset"],"page":1,"rows":100},
                                         [[unique,"0007"]],1,False)["structuredContent"]
    with limited_after_tool_result(upstream) as (model_url, after_tool):
        settings=image_fixture_settings(tmp_path,node,source,model_url)
        settings.mcp_hosts=("127.0.0.1",)
        with TestClient(create_app(settings)) as client:
            service=client.app.state.service
            for username in ("export-owner","export-neighbor"):
                service.create_user({"username":username,"display_name":username,"role":"member","password":PASSWORD})
            login(client,"export-owner")
            conn=client.post("/api/v1/connections",json={"name":"Private test ERP","url":mcp_server.url,
                                "scope":"private","auth_type":"bearer","credential":SYNTHETIC_CREDENTIAL}).json()
            conn_id=conn["id"]
            query=f"mcp__c{conn_id}__query"
            assert client.post(f"/api/v1/connections/{conn_id}/test").json()["status"]=="connected"
            skill=client.post("/api/v1/skills",json={"name":export.SKILL,"scope":"private","enabled":True,
                              "description":"测试导出","instructions":"Only export on explicit request.",
                              "required_tools":[READ,export.CANONICAL,query]}).json()
            assistant=client.post("/api/v1/assistants",json={"name":"Private test export","scope":"private",
                                  "skill_ids":[skill["id"]],"connections":[{"connection_id":conn_id,
                                  "allowed_tools":["query"],"auto_approved_tools":[]}]}).json()
            cid=client.post("/api/v1/conversations",json={"assistant_id":assistant["id"],"permission_mode":"manual"}).json()["id"]
            rid=send(client,cid,"请将本次分类目录明细导出为 Excel。","export-then-rate-limited")["run_id"]
            approved=[]
            deadline=time.monotonic()+90
            while time.monotonic()<deadline:
                state=client.get(f"/api/v1/runs/{rid}").json()
                if state["status"] in {"succeeded","failed","cancelled","interrupted"}:
                    break
                for decision in state["approvals"]:
                    if decision["status"]!="pending" or decision["id"] in approved:
                        continue
                    expected=export.CANONICAL if not approved else query
                    assert decision["tool_name"]==expected and not mcp_server.calls
                    response=client.post(f"/api/v1/approvals/{decision['id']}/decision",json={"decision":"allow"})
                    assert response.status_code==200,response.text
                    approved.append(decision["id"])
                time.sleep(.05)
            assert len(approved)==2 and len(mcp_server.calls)==1
            assert after_tool and unique not in json.dumps(after_tool)
            assert state["status"]=="failed" and state["error_code"]=="MODEL_RATE_LIMITED", (state["status"],state.get("error_code"))
            events=client.get(f"/api/v1/runs/{rid}/trace").json()["events"]
            (artifact,)=[e for e in events if e["type"]=="artifact.created"]
            assert unique not in json.dumps(events)
            file_id=artifact["data"]["id"]
            assert file_id in json.dumps(after_tool)
            assistant_message=next(m for m in client.get(f"/api/v1/conversations/{cid}/messages").json()
                                   if m["id"]==state["assistant_message_id"])
            assert file_id in assistant_message["file_ids"]
            content=f"/api/v1/files/{file_id}/content"
            download=client.get(content)
            assert download.status_code==200 and "attachment" in download.headers["content-disposition"]
            with ZipFile(BytesIO(download.content)) as wb:
                assert unique.encode() in wb.read("xl/worksheets/sheet1.xml")
            login(client,"export-neighbor")
            assert client.get(content).status_code==404
            assert client.get(f"/api/v1/files/{file_id}").status_code==404
            assert client.get(f"/api/v1/conversations/{cid}/messages").status_code==404
