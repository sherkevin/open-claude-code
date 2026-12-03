import asyncio
import copy
from io import BytesIO
import json
import logging
import os
import time
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from app import private_detail_export as export
from app.main import create_app
from app.security import AppError
from app.skill_discovery import CANONICAL as READ
from test_api import PASSWORD, login, send
from test_harness_mcp_tools import SYNTHETIC_CREDENTIAL, mcp_server
from test_harness_real_runtime import image_fixture_settings, model_server, wait_run

REQUEST = {
    "title": "分类目录",
    "dataset": "fixture_classes",
    "select": [{"field": "Label"}],
    "order_by": [{"field": "Code", "direction": "asc"}],
    "filters": [],
}


def page(q, rows, total, more):
    return {
        "structuredContent": {
            "dataset": q["dataset"],
            "page": q["page"],
            "rows": q["rows"],
            "columns": [{"name": "Label", "label": "名称"}, {"name": "Code", "label": "编号"}],
            "data": rows,
            "has_more": more,
            "total": total,
        }
    }


@pytest.mark.parametrize(
    "failure",
    [
        "",
        "duplicate",
        "missing",
        "drift",
        "extra",
        "wrong_page",
        "schema",
        "bad_xml",
        "revoked",
        "too_large",
        "empty",
    ],
)
def test_full_contract(tmp_path, failure):
    root = tmp_path / "workspaces" / "member-conversation"
    calls = []

    def guard():
        if failure == "revoked" and len(calls) == 2:
            raise AppError(403, "REVOKED", "授权变更")

    async def read(q, capture):
        calls.append(copy.deepcopy(q))
        if failure == "empty":
            capture(page(q, [], 0, False))
            return
        rows = [["0009", "0001"], ["=text", "0002"]] if q["page"] == 1 else [["three", "0003"]]
        reply = page(q, rows, 3, q["page"] == 1)
        data = reply["structuredContent"]
        if q["page"] == 2:
            if failure == "duplicate":
                data["data"][0][1] = "0001"
            if failure == "missing":
                data["data"] = []
            if failure == "drift":
                data["total"] = 4
            if failure == "extra":
                data["columns"].append({"name": "Unrequested"})
            if failure == "wrong_page":
                data["page"] = 1
            if failure == "schema":
                data["columns"][0]["label"] = "Changed"
            if failure == "bad_xml":
                data["data"][0][0] = "a" + chr(1)
        summary = capture(reply)
        assert "data" not in summary["structuredContent"] and "0001" not in str(summary)

    async def publish(name, path):
        directory = root / "artifacts"
        directory.mkdir(parents=True)
        (directory / name).write_bytes(path.read_bytes())
        return "member-file"

    job = export.execute(
        export.plan(REQUEST),
        tmp_path / "export-staging",
        guard,
        read,
        publish,
        page_rows=2,
        max_file_bytes=1 if failure == "too_large" else 100000,
    )
    if failure in ("", "empty"):
        result = asyncio.run(job)
        if failure == "empty":
            assert result["status"] == "empty" and not list(root.rglob("*.xlsx"))
        else:
            assert result["pages"] == 2 and result["rows"] == result["total"] == 3
            assert all(
                x["select"] == [{"field": "Label"}, {"field": "Code"}] and x["include_total"] for x in calls
            )
            with ZipFile(root / "artifacts" / result["name"]) as wb:
                body = ET.fromstring(wb.read("xl/worksheets/sheet1.xml"))
                cells = [c.text for c in body.findall(".//{*}t")]
                assert cells == ["名称", "0009", "=text", "three"]
                assert not body.findall(".//{*}f")
                assert body.find(".//{*}pane").get("state") == "frozen"
                assert body.find(".//{*}autoFilter").get("ref") == "A1:A4"
                assert int(body.find(".//{*}col").get("width")) >= 10
                assert ET.fromstring(wb.read("xl/styles.xml")).find("{*}cellXfs").get("count") == "4"
    else:
        with pytest.raises(AppError):
            asyncio.run(job)
        assert not list(root.rglob("*.xlsx"))
    assert not list((tmp_path / "export-staging").iterdir())


@pytest.mark.parametrize(
    "question,allowed",
    [
        ("请把当前目录导出为 Excel 附件", True),
        ("Export the catalogue to Excel, please.", True),
        ("查一下本月数量，不用导出", False),
        ("如何导出这张表？", False),
        ("看看例句“请导出这些记录”", False),
        ("查本季度数据", False),
    ],
)
def test_host_checks_user_request(question, allowed):
    assert export.requested_file(question) is allowed


def scripted():
    step = 0

    def respond(body, blocks, result):
        nonlocal step
        assert export.NAME in {v["name"] for v in body["tools"]}
        step += 1
        return ("", (export.NAME, REQUEST)) if step == 1 else ("The attachment is ready.", None)

    return respond


@pytest.mark.parametrize("model_server", [scripted], indirect=True)
def test_real_harness_exports_without_model_rows(tmp_path, model_server, mcp_server, monkeypatch):
    original_warning = logging.Logger.warning

    def diagnostic(logger, message, *args, **kwargs):
        if message.startswith("Run failed:"):
            kwargs["exc_info"] = True
        return original_warning(logger, message, *args, **kwargs)

    monkeypatch.setattr(logging.Logger, "warning", diagnostic)
    node, source = os.getenv("HARNESS_TEST_NODE"), os.getenv("HARNESS_TEST_SOURCE")
    if not node or not source:
        pytest.skip("requires pinned Node Harness")
    base, requests = model_server
    settings = image_fixture_settings(tmp_path, node, source, base)
    settings.mcp_hosts = ("127.0.0.1",)
    mcp_server.tools = [
        {"name": "query", "description": "Synthetic catalogue", "inputSchema": {"type": "object"}}
    ]
    mcp_server.structured_override = page(
        {"dataset": REQUEST["dataset"], "page": 1, "rows": 100}, [["ONLY_IN_WORKBOOK", "0007"]], 1, False
    )["structuredContent"]
    app = create_app(settings)
    with TestClient(app) as client:
        app.state.service.create_user(
            {"username": "fixture-member", "display_name": "Fixture", "role": "member", "password": PASSWORD}
        )
        login(client, "fixture-member")
        conn = client.post(
            "/api/v1/connections",
            json={
                "name": "Fixture ERP",
                "url": mcp_server.url,
                "scope": "private",
                "auth_type": "bearer",
                "credential": SYNTHETIC_CREDENTIAL,
            },
        ).json()
        cid = conn["id"]
        canonical = f"mcp__c{cid}__query"
        assert client.post(f"/api/v1/connections/{cid}/test").json()["status"] == "connected"
        skill = client.post(
            "/api/v1/skills",
            json={
                "name": export.SKILL,
                "scope": "private",
                "enabled": True,
                "description": "Fixture",
                "instructions": "Export only on request.",
                "required_tools": [READ, export.CANONICAL, canonical],
            },
        ).json()
        ass = client.post(
            "/api/v1/assistants",
            json={
                "name": "Fixture",
                "scope": "private",
                "connections": [
                    {"connection_id": cid, "allowed_tools": ["query"], "auto_approved_tools": []}
                ],
            },
        ).json()
        assert (
            client.patch(
                "/api/v1/assistants/" + ass["id"],
                json={"skill_ids": [skill["id"]], "expected_revision": ass["revision"]},
            ).status_code
            == 200
        )
        conv = client.post(
            "/api/v1/conversations", json={"assistant_id": ass["id"], "permission_mode": "manual"}
        ).json()
        run = send(client, conv["id"], "Export the catalogue to Excel, please.", "verify-detail-export")[
            "run_id"
        ]
        approved = []
        for _ in range(650):
            current = client.get("/api/v1/runs/" + run).json()
            if current["status"] in ("succeeded", "failed", "cancelled"):
                break
            for decision in current["approvals"]:
                if decision["status"] != "pending" or decision["id"] in approved:
                    continue
                expected = export.CANONICAL if not approved else canonical
                assert decision["tool_name"] == expected and not mcp_server.calls
                assert (
                    client.post(
                        "/api/v1/approvals/" + decision["id"] + "/decision", json={"decision": "allow"}
                    ).status_code
                    == 200
                )
                approved.append(decision["id"])
            time.sleep(0.1)
        assert current["status"] == "succeeded" and len(approved) == 2 and len(mcp_server.calls) == 1
        events = client.get("/api/v1/runs/" + run + "/trace").json()["events"]
        (file,) = [e["data"] for e in events if e["type"] == "artifact.created"]
        assert any(e["data"].get("detail_export_page", {}).get("total") == 1 for e in events)
        assert "ONLY_IN_WORKBOOK" not in json.dumps(events) and "ONLY_IN_WORKBOOK" not in str(requests)
        raw = client.get("/api/v1/files/" + file["id"] + "/content").content
        with ZipFile(BytesIO(raw)) as wb:
            assert b"ONLY_IN_WORKBOOK" in wb.read("xl/worksheets/sheet1.xml")
