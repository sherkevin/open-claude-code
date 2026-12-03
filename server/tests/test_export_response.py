"""Source-shaped ERP receipts, and the transport boundary before workbook projection."""
import asyncio
from copy import deepcopy
import json

import pytest

from app.export_response import confirmed_export_page
from app.mcp_tools import build_mcp_tools
from app.security import AppError
from test_harness_mcp_tools import SYNTHETIC_CREDENTIAL, mcp_server, request, system  # noqa: F401


LITERAL = '{ "note" : "资料" }'


def page(value=LITERAL):
    return {"dataset":"fixture", "page":1, "rows":100, "has_more":False, "total":1,
            "columns":[{"name":"Note","label":"说明"}], "data":[[value]]}


def text(value):
    return {"type":"text","text":json.dumps(value, ensure_ascii=False)}


@pytest.mark.parametrize("mode", ["structured", "text", "equal", "equal_repeated"])
def test_original_representations_preserve_literal(mode):
    p=page()
    body={"content":[] if mode=="structured" else [text(p)]}
    if mode!="text":body["structuredContent"]=p
    if mode=="equal_repeated":body["content"].append(text(dict(reversed(list(p.items())))))
    frozen=deepcopy(body)
    assert confirmed_export_page(body)=={"content":[], "structuredContent":p}
    assert body==frozen


@pytest.mark.parametrize("mirror", [
    '{"metric":true}', '{"metric":1.0000000000000000000000001}',
    '{"metric":2,"metric":1}', '{"metric":NaN}', '{"metric":Infinity}', 'plain text',
])
def test_rejects_wrong_ambiguous_or_nonfinite_mirror(mirror):
    body={"structuredContent":{"metric":1},"content":[{"type":"text","text":mirror}]}
    with pytest.raises(AppError):confirmed_export_page(body)


@pytest.mark.parametrize("extra", [
    {"synthetic":True},{"truncated":True},{"complete":False},{"_meta":{"truncated":True}},
    {"meta":{"is_synthetic":True}},{"isError":True},
])
@pytest.mark.parametrize("level", ["transport", "business"])
def test_marker_is_not_a_completed_page(extra,level):
    p=page()
    if level=="business":p.update(extra)
    body={"content":[text(p)]}
    if level=="transport":body.update(extra)
    with pytest.raises(AppError):confirmed_export_page(body)


@pytest.mark.parametrize("field", ["api_token","__oc_capability_ticket","accessToken","用户密码","privateKey"])
def test_sensitive_fields_are_rejected_in_metadata_and_embedded_json(field):
    p=page();p["columns"][0]["name"]=field
    for value in (p,page(json.dumps({field:"fixture"})),page(json.dumps({field:"fixture"},ensure_ascii=True))):
        with pytest.raises(AppError):confirmed_export_page({"content":[text(value)]})


@pytest.mark.parametrize("value", ["fixture-bearer-key","fixture-oauth-key",
    '{"opaque":"fixture-\\u006fauth-key"}','"fixture-\\u006fauth-key"'])
def test_each_actual_connection_secret_rejected_without_echo(value):
    with pytest.raises(AppError) as caught:
        confirmed_export_page({"content":[text(page(value))]},"fixture-bearer-key","fixture-oauth-key")
    assert "fixture-" not in str(caught.value)


def test_text_only_numeric_precision_and_unsupported_shape():
    envelope={"content":[{"type":"text","text":'{"data":[[9007199254740993,0.1234567890123456789012,0.25]]}'}]}
    assert confirmed_export_page(envelope)["structuredContent"]["data"]==[[9007199254740993,"0.1234567890123456789012",0.25]]
    for receipt in ({"content":[]},{"content":[{"type":"image","data":"test"}]},{"content":[text([])]}):
        with pytest.raises(AppError):confirmed_export_page(receipt)


def test_real_wire_private_receipt_only_and_normal_budget(system):
    req=request(system);tool=build_mcp_tools(system.runtime)[req["toolName"]]
    p=page(LITERAL+"x"*34000)
    system.server.structured_override=p
    receipt={"content":[{"type":"text","text":"1 row"}],"structuredContent":{"count":1}}
    seen=[]
    def project(original):
        assert original["structuredContent"]==p
        seen.append(True)
        return receipt
    assert asyncio.run(tool.invoke(req["arguments"],lambda:None,project_export_page=project))==receipt
    assert seen==[True]
    with pytest.raises(AppError) as caught:
        asyncio.run(tool.invoke(req["arguments"],lambda:None))
    assert caught.value.code=="MCP_RESULT_TOO_LARGE"
    system.server.structured_override=page(SYNTHETIC_CREDENTIAL)
    with pytest.raises(AppError) as caught:
        asyncio.run(tool.invoke(req["arguments"],lambda:None,project_export_page=project))
    assert caught.value.code=="MCP_EXPORT_PAGE_INVALID" and seen==[True]
    system.server.structured_override=page("x"*600000)
    with pytest.raises(AppError) as caught:
        asyncio.run(tool.invoke(req["arguments"],lambda:None,project_export_page=project))
    assert caught.value.code=="HARNESS_MCP_RESPONSE_TOO_LARGE" and seen==[True]


def test_real_transport_export_checks_current_oauth_token_and_connection_secret(system, monkeypatch):
    req=request(system)
    tool=build_mcp_tools(system.runtime)[req["toolName"]]
    tool.oauth=True
    tool.credential="isolated-stored-connector-secret"
    received=[]
    async def access_token(row):
        assert row["id"]==system.connection["id"]
        return SYNTHETIC_CREDENTIAL
    monkeypatch.setattr(system.service.mcp_oauth, "access_token", access_token)
    for secret in (tool.credential, SYNTHETIC_CREDENTIAL):
        system.server.structured_override=page(secret)
        with pytest.raises(AppError) as caught:
            asyncio.run(tool.invoke(req["arguments"],lambda:None,project_export_page=received.append))
        assert caught.value.code=="MCP_EXPORT_PAGE_INVALID"
    assert not received
