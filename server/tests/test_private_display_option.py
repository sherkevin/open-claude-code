import os
import time
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import private_display_option as feature
from app.main import create_app
from app.security import AppError
from app.skill_discovery import CANONICAL as READ
from test_api import PASSWORD, login, send
from test_harness_mcp_tools import SYNTHETIC_CREDENTIAL, mcp_server
from test_harness_real_runtime import image_fixture_settings, model_server, wait_run


@pytest.mark.parametrize("args", [{}, {"measure":"other"}, {"measure":"shown","action":"other"},
                                  {"measure":"registered","dataset":"other"}, {"measure":["shown"]}])
def test_display_tool_has_no_free_query_arguments(args):
    with pytest.raises(AppError):
        feature.fixed_query(args)


def public_count(n):
    return {"dataset":"fin_sys_parameter","columns":[{"name":"matched_count","label":"count","type":"integer"}],
            "page":1,"rows":1,"total":1,"has_more":False,"data":[[n]]}


def test_display_alias_exposes_only_a_valid_count():
    q=feature.fixed_query({"measure":"shown"})
    for n in (0,1,2):
        safe=feature.count_result(q,{"content":[{"type":"text","text":"unrelated provider note"}],"structuredContent":public_count(n)})
        assert safe["structuredContent"]["data"]==[[n]] and "provider note" not in str(safe)
    for change in ({"data":[[True]]},{"dataset":"unrelated"},{"has_more":True},{"data":[[1, 7]]},{"page":2}):
        with pytest.raises(AppError):
            feature.count_result(q, {"structuredContent":{**public_count(1),**change}})


def test_alias_needs_private_owned_version_and_the_exact_existing_source():
    src=SimpleNamespace(name="source",server_tool="query",canonical_name="mcp__c001__query")
    row={"id":"one","scope":"private","enabled":True,"revision":4,"name":feature.SKILL,
         "owner_id":"member","required_tools":json.dumps([READ,feature.CANONICAL,src.canonical_name])}
    service=SimpleNamespace(policy=SimpleNamespace(is_trial=False,tool_allowed=lambda _:True),
                            require_resource=lambda *args:row)
    config={"runtime_type":"harness","user":{"id":"member"},"assistant_snapshot":{"discoverable_skills":[
            {"name":feature.SKILL,"id":"one","revision":4}]}}
    runtime=SimpleNamespace(service=service,config=config)
    assert feature.binding(runtime,{"source":src}).source is src
    assert feature.binding(runtime,{}) is None
    assert feature.binding(runtime,{"source":src,feature.ALIAS:src}) is None
    for key,value in (("scope","team"),("owner_id","other"),("enabled",False),("revision",5),
                      ("required_tools",json.dumps([READ,src.canonical_name])),
                      ("required_tools",json.dumps([READ,feature.CANONICAL,src.canonical_name,"mcp__c002__query"])),
                      ("required_tools",json.dumps([READ,feature.CANONICAL,"mcp__c002__query"]))):
        original=row[key];row[key]=value
        assert feature.binding(runtime,{"source":src}) is None
        row[key]=original
    for key in ("recovery_only","subagent_child_id"):
        config[key]=True
        assert feature.binding(runtime,{"source":src}) is None
        del config[key]


def scripted():
    pos=0
    def respond(body, blocks, result):
        nonlocal pos
        names={t["name"] for t in body["tools"]}
        assert feature.ALIAS in names and len([n for n in names if n.startswith("external_")])==2
        sequence=[("",(feature.ALIAS,{"measure":"registered"})),("",(feature.ALIAS,{"measure":"shown"})),("The setting is shown.",None)]
        answer=sequence[pos];pos+=1
        return answer
    return respond


@pytest.mark.parametrize("model_server",[scripted],indirect=True)
def test_member_alias_uses_original_approvals_source_and_count_cards(tmp_path, model_server, mcp_server):
    node, source=os.getenv("HARNESS_TEST_NODE"),os.getenv("HARNESS_TEST_SOURCE")
    if not node or not source:
        pytest.skip("requires pinned Node Harness")
    base, requests=model_server
    settings=image_fixture_settings(tmp_path,node,source,base)
    settings.mcp_hosts=("127.0.0.1",)
    mcp_server.tools=[{"name":"query","description":"Synthetic ERP read","inputSchema":{"type":"object"}}]
    mcp_server.structured_override=public_count(1)
    app=create_app(settings)
    with TestClient(app) as client:
        app.state.service.create_user({"username":"fixture-member","display_name":"Fixture","role":"member","password":PASSWORD})
        login(client,"fixture-member")
        conn=client.post("/api/v1/connections",json={"name":"Fixture ERP","url":mcp_server.url,"scope":"private",
                         "auth_type":"bearer","credential":SYNTHETIC_CREDENTIAL}).json()
        cid=conn["id"];canonical=f"mcp__c{cid}__query"
        assert client.post(f"/api/v1/connections/{cid}/test").json()["status"]=="connected"
        valid=client.post("/api/v1/skills",json={"name":feature.SKILL,"scope":"private","enabled":True,"description":"Fixture",
                 "instructions":"Check only the button.","required_tools":[READ,feature.CANONICAL,canonical]}).json()
        conf=[{"connection_id":cid,"allowed_tools":["query"],"auto_approved_tools":[]}]
        assistant=client.post("/api/v1/assistants",json={"name":"Fixture","scope":"private","connections":conf}).json()
        previous=client.get("/api/v1/assistants/"+assistant["id"]).json()
        patch=client.patch("/api/v1/assistants/"+assistant["id"],json={"skill_ids":[valid["id"]],"expected_revision":previous["revision"]})
        assert patch.status_code==200,patch.text
        actual=client.get("/api/v1/assistants/"+assistant["id"]).json()
        assert actual["connections"]==previous["connections"]
        conv=client.post("/api/v1/conversations",json={"assistant_id":assistant["id"],"permission_mode":"manual"}).json()
        run=send(client,conv["id"],"Is the button shown?","verify-option")["run_id"]
        for i,measure in enumerate(("registered","shown")):
            wait_run(client,run,{"awaiting_approval"})
            for _ in range(100):
                current=client.get("/api/v1/runs/"+run).json()
                pending=[x for x in current["approvals"] if x["status"]=="pending"]
                if pending:break
                time.sleep(0.05)
            approval,=pending
            assert approval["tool_name"]==canonical and approval["arguments"]==feature.fixed_query({"measure":measure})
            assert len(mcp_server.calls)==i
            assert client.post(f"/api/v1/approvals/{approval['id']}/decision",json={"decision":"allow"}).status_code==200
        assert wait_run(client,run)["status"]=="succeeded"
        assert [x["arguments"] for x in mcp_server.calls]==[feature.fixed_query({"measure":i}) for i in ("registered","shown")]
        events=client.get("/api/v1/runs/"+run+"/trace").json()["events"]
        starts=[e["data"] for e in events if e["type"]=="tool.started" and e["data"].get("tool_name")==canonical]
        assert len(starts)==2 and all(e["source_alias"]==feature.CANONICAL for e in starts)
        cards=[e["data"]["business_result"] for e in events if e["type"]=="tool.completed" and e["data"].get("tool_name")==canonical]
        assert len(cards)==2 and all(card["rows"]==[{"matched_count":1}] for card in cards)
