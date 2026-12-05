import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.harness_runtime import HarnessRuntime, prompt_with_skills
from app.main import create_app
from app.runtime import SessionActor
from app.security import AppError
from app.skill_discovery import CANONICAL, NAME, PAGE_CHARS
from app.skills import save_skill
from test_api import FakeRuntime


def test_bound_skill_pages_follow_active_member_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_KNOWLEDGE_EMBEDDING_MODEL", "local-lexical-v1")
    app = create_app(Settings(data_dir=tmp_path, model="synthetic", provider_settings="", runtime_type="harness",
                              origins=("http://testserver",)), runtime_factory=FakeRuntime)
    with TestClient(app):
        svc = app.state.service
        user = svc.create_user({"username": "reader", "display_name": "Reader", "role": "member",
                                "password": "sample-fixture-only-123"})
        spec = {"name": "仓库查询", "instructions": "查" * PAGE_CHARS + "第二页",
                "scope": "private", "required_tools": [CANONICAL], "resources": {"字段": "数量单位"}}
        skill = save_skill(svc, spec, user)
        explicit = save_skill(svc, {**spec, "name": "手选", "required_tools": []}, user)
        asst = svc.save_assistant({"name": "查询", "scope": "private",
                                   "skill_ids": [skill["id"], explicit["id"]]}, user=user)
        cid = svc.create_conversation({"assistant_id": asst["id"]}, user)["id"]
        run, _ = svc.prepare_run(cid, {"text": "查仓库", "client_request_id": "browse",
                                       "file_ids": [], "skill_ids": []}, user)
        rid = run["run_id"]
        svc.db.execute("UPDATE runs SET status='running' WHERE id=?", (rid,))
        actor = SessionActor.__new__(SessionActor)
        actor.service, actor.cancelled, actor.conversation_id, actor.current_run_id = svc, False, cid, rid
        actor.manager = SimpleNamespace(service=svc, approvals={}, context_requests={}, maintenance_busy=lambda _: False)
        rt = HarnessRuntime(svc, cid, svc.runtime_config(cid), actor.approve, actor.emit)
        actor.runtime, rt.current_run = rt, svc.require("runs", rid)
        catalog = rt.config["assistant_snapshot"]["discoverable_skills"]
        assert [item["id"] for item in catalog] == [skill["id"]]
        assert "instructions" not in catalog[0]
        assert json.loads(rt.current_run["skill_snapshots"]) == []
        tool = next(t for t in rt.bridge.definitions() if t["name"] == NAME)
        assert skill["id"] in tool["description"] and explicit["id"] not in tool["description"]
        assert tool["input_schema"]["required"] == ["skill_id"]
        assert "首次只传 skill_id" in tool["description"]
        assert "resources" in tool["description"] and "不要猜" in tool["description"]

        def read(call, **args):
            payload = {"schema": "workspace-tool/v1", "sessionId": rt.session_id, "callId": call,
                       "toolName": NAME, "arguments": {"skill_id": skill["id"], **args}}
            result = asyncio.run(rt.bridge.invoke(payload))
            assert not result.get("is_error"), result
            return json.loads(result["content"][0]["text"])

        first = read("first")
        assert first["text"] == "查" * PAGE_CHARS and first["resources"] == ["字段"]
        last = read("next", offset=first["next_offset"])
        assert last["text"] == "第二页" and last["next_offset"] is None
        assert read("resource", resource="字段")["text"] == "数量单位"
        invalid = asyncio.run(rt.bridge.invoke({
            "schema": "workspace-tool/v1", "sessionId": rt.session_id, "callId": "invalid-resource",
            "toolName": NAME, "arguments": {"skill_id": skill["id"], "resource": "猜测的名称"}}))
        assert invalid["is_error"] is True
        guidance = invalid["content"][0]["text"]
        assert "resource" in guidance and "resources" in guidance
        assert "字段" in guidance and "不要猜" in guidance
        with pytest.raises(AppError):
            svc.authorize_tool(cid, CANONICAL, {"skill_id": explicit["id"]})
        with pytest.raises(AppError):
            svc.authorize_tool(cid, CANONICAL, {"skill_id": "arbitrary-id"})
        save_skill(svc, {"instructions": "修改后的新版本"}, user, skill["id"])
        with pytest.raises(AppError):
            svc.authorize_tool(cid, CANONICAL, {"skill_id": skill["id"]})

        assert svc.runtime_config(cid)["assistant_snapshot"]["discoverable_skills"] == []


def test_automatic_skill_guidance_does_not_override_other_capabilities():
    text = prompt_with_skills("分类计数", [{"id": "auto", "name": "单值批次", "description": "多个独立指标"}],
                              selected_ids=set())
    assert "自动应用的 Skills" in text
    assert "不代表本问题必须使用它" in text
    assert "分组查询" in text and "已授权工具" in text
