"""Real Node and HTTP MCP: hold and authorize each physical page before any business call."""
import json
import os
import time
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from app import private_detail_export as export
from app.main import create_app
from app.skill_discovery import CANONICAL as READ_SKILL
from test_api import PASSWORD, login, send
from test_harness_mcp_tools import SYNTHETIC_CREDENTIAL, mcp_server
from test_harness_real_runtime import image_fixture_settings, model_server

PLAN = {
    "title": "分页资料",
    "dataset": "fixture_stock",
    "select": [{"field":"Label"}, {"field":"Code"}],
    "order_by": [{"field":"Code","direction":"asc"}],
    "filters": [{"field":"Status","op":"eq","value":"active"}],
}
HEADERS = ["说明","库存编号"]
ROWS = [[f"仅供附件核对的原始值-{i:03}",f"{i:06}"] for i in range(1,104)]
ROWS[100][0] = '原样保存 { "说明" : "第二页" }'
SHEET_NS = {"s":"http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def scripted_export():
    def respond(body, blocks, result):
        if result is None:
            assert export.NAME in {tool["name"] for tool in body["tools"]}
            return "", (export.NAME,PLAN)
        return ("导出工具已返回。",None)
    return respond


def physical_page(page_num):
    return {
        "dataset":PLAN["dataset"], "page":page_num, "rows":100,
        "columns":[{"name":"Label","label":HEADERS[0]}, {"name":"Code","label":HEADERS[1]}],
        "data":ROWS[(page_num-1)*100:page_num*100], "total":len(ROWS), "has_more":page_num==1,
    }


def expected_query(page_num):
    return {k:PLAN[k] for k in ("dataset","select","filters","order_by")} | {
        "page":page_num,"rows":100,"include_total":True,
    }


def user_chat(client, mcp_url):
    app=client.app.state.service
    app.create_user({"username":"export-pager","display_name":"分页验收","role":"member","password":PASSWORD})
    login(client,"export-pager")
    connection=client.post("/api/v1/connections",json={"name":"隔离分页数据","url":mcp_url,
        "scope":"private","auth_type":"bearer","credential":SYNTHETIC_CREDENTIAL}).json()
    connection_id=connection["id"]
    canonical=f"mcp__c{connection_id}__query"
    assert client.post(f"/api/v1/connections/{connection_id}/test").json()["status"]=="connected"
    skill=client.post("/api/v1/skills",json={"name":export.SKILL,"scope":"private","enabled":True,
        "description":"分页验收","instructions":"Only export on explicit request.",
        "required_tools":[READ_SKILL,export.CANONICAL,canonical]}).json()
    assistant=client.post("/api/v1/assistants",json={"name":"分页明细导出","scope":"private","skill_ids":[skill["id"]],
        "connections":[{"connection_id":connection_id,"allowed_tools":["query"],"auto_approved_tools":[]}]}).json()
    cid=client.post("/api/v1/conversations",json={"assistant_id":assistant["id"],"permission_mode":"manual"}).json()["id"]
    return cid,canonical


def workbook_rows(payload):
    with ZipFile(BytesIO(payload)) as wb:
        sheet=ET.fromstring(wb.read("xl/worksheets/sheet1.xml"))
    result=[]
    for row in sheet.findall(".//s:sheetData/s:row",SHEET_NS):
        values=[]
        for cell in row.findall("s:c",SHEET_NS):
            assert cell.find("s:f",SHEET_NS) is None
            values.append("".join(t.text or "" for t in cell.findall(".//s:t",SHEET_NS)))
        result.append(values)
    return result


@pytest.mark.parametrize("model_server",[scripted_export],indirect=True)
@pytest.mark.parametrize("denied_page",[None,1,2],ids=["both-approved","first-denied","second-denied"])
def test_real_member_two_page_details(tmp_path,model_server,mcp_server,denied_page):
    node,source=os.getenv("HARNESS_TEST_NODE"),os.getenv("HARNESS_TEST_SOURCE")
    if not node or not source:
        pytest.skip("requires pinned Node Harness")
    base,model_requests=model_server
    settings=image_fixture_settings(tmp_path,node,source,base)
    settings.mcp_hosts=("127.0.0.1",)
    mcp_server.tools=[{"name":"query","description":"Synthetic paginated source","inputSchema":{"type":"object"}}]
    with TestClient(create_app(settings)) as client:
        cid,canonical=user_chat(client,mcp_server.url)
        run_id=send(client,cid,"请把本次仓库资料的全部明细导出为 Excel。","verify-independent-pages")["run_id"]
        receipts=[]
        deadline=time.monotonic()+75
        while time.monotonic()<deadline:
            run=client.get(f"/api/v1/runs/{run_id}").json()
            if run["status"] in {"succeeded","failed","cancelled","interrupted"}:
                break
            for approval in run["approvals"]:
                if approval["status"]!="pending" or approval["id"] in receipts:
                    continue
                stage=len(receipts)
                assert approval["tool_name"]==(export.CANONICAL if stage==0 else canonical)
                args=approval["arguments"]
                if isinstance(args,str):
                    args=json.loads(args)
                if stage:
                    assert stage in (1,2) and args==expected_query(stage)
                    # Approval for page N becomes visible before its tools/call is dispatched.
                    assert [call["arguments"] for call in mcp_server.calls]==[expected_query(i) for i in range(1,stage)]
                    mcp_server.structured_override=physical_page(stage)
                else:
                    assert args==PLAN and not mcp_server.calls
                choice="deny" if denied_page==stage else "allow"
                response=client.post(f"/api/v1/approvals/{approval['id']}/decision",json={"decision":choice})
                assert response.status_code==200,response.text
                receipts.append(approval["id"])
            time.sleep(.055)
        assert run["status"] in {"succeeded","failed"},(run["status"],run.get("error_code"))
        expected_pages=2 if denied_page is None else denied_page-1
        assert len(receipts)==(3 if denied_page is None else denied_page+1)
        assert [call["arguments"] for call in mcp_server.calls]==[expected_query(i) for i in range(1,expected_pages+1)]
        events=client.get(f"/api/v1/runs/{run_id}/trace").json()["events"]
        (final_tool,)=[e["data"] for e in events if e["type"]=="tool.completed" and e["data"]["tool_name"]==export.CANONICAL]
        assert final_tool["success"]==(denied_page is None)
        cards=[e["data"]["detail_export_page"] for e in events if e["data"].get("detail_export_page")]
        assert [e["returned_rows"] for e in cards]==[100,3][:expected_pages]
        assert [e["page"] for e in cards]==list(range(1,expected_pages+1))
        assert len(model_requests)>=2
        exposed=json.dumps([model_requests,events],ensure_ascii=False)
        assert not any(value[0] in exposed for value in ROWS)
        artifacts=[e["data"] for e in events if e["type"]=="artifact.created"]
        msg=next(m for m in client.get(f"/api/v1/conversations/{cid}/messages").json() if m["id"]==run["assistant_message_id"])
        if denied_page is not None:
            assert artifacts==[] and msg["file_ids"]==[]
            assert client.app.state.service.db.one("SELECT count(*) AS n FROM files WHERE conversation_id=?",(cid,))["n"]==0
            assert not list((tmp_path/"export-staging").rglob("*.xlsx"))
        else:
            (artifact,)=artifacts
            assert msg["file_ids"]==[artifact["id"]]
            content=client.get(f"/api/v1/files/{artifact['id']}/content")
            assert content.status_code==200
            assert workbook_rows(content.content)==[HEADERS,*ROWS]
