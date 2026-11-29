"""Real local API, synthetic users and data; no production calls."""
from __future__ import annotations
import importlib.util
from pathlib import Path

import pytest

from test_huawi_account_bundle import private_bundle, member
from test_api import client, configured, login  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("bundle_migration", ROOT / "scripts/migrate_private_business_bundle.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def get(client, path):
    response = client.get("/api/v1" + path)
    assert response.status_code == 200
    return response.json()


def plan_for(bundle):
    a, c, s = [bundle[k] for k in ("assistant", "connection", "skill")]
    return {
        "username": bundle["owner"]["username"],
        "assistant_id": a["id"],
        "assistant_base_revision": a["revision"],
        "assistant_base_sha256": m.digest(a["instructions"]),
        "connection_id": c["id"],
        "connection_revision": c["revision"],
        "existing_skill_ids": a["skill_ids"],
        "skills": [{"name": s["name"], "id": s["id"],
                    "body_sha256": m.digest(s["instructions"]), "default": True}],
    }


def test_preview_apply_and_idempotent_real_api(client):
    bundle = private_bundle(client, with_skill=True)
    plan = plan_for(bundle)
    path = "/assistants/" + plan["assistant_id"]
    old = get(client, path)
    conn = get(client, "/connections/" + plan["connection_id"])
    preview = m.apply_bundle(client, plan)
    assert preview["status"] == "preview"
    assert get(client, path) == old
    result = m.apply_bundle(client, plan, apply=True)
    assert result["status"] == "applied"
    assert result["assistant_revision"] == old["revision"] + 1
    new = get(client, path)
    assert m.invariant(new) == m.invariant(old)
    assert new["skill_ids"] == old["skill_ids"]
    assert new["instructions"].startswith(old["instructions"] + m.MARKER)
    assert bundle["skill"]["instructions"] in new["instructions"]
    assert get(client, "/connections/" + plan["connection_id"]) == conn
    again = m.apply_bundle(client, plan, apply=True)
    assert again["status"] == "already_applied"
    assert get(client, path) == new


def test_create_reviewed_private_skill_once_and_bind(client):
    bundle = private_bundle(client, with_skill=True)
    plan = plan_for(bundle)
    body = "# Reviewed rules\n\nNever guess a field."
    plan["skills"].append({"name":"reviewed-extra-v1", "markdown":"---\nname: reviewed-extra-v1\ndescription: synthetic\n---\n"+body,
                           "body_sha256":m.digest(body),"default":False})
    preview = m.apply_bundle(client,plan)
    assert preview["create_skill_names"] == ["reviewed-extra-v1"]
    assert not any(x["name"]=="reviewed-extra-v1" for x in get(client,"/skills"))
    result = m.apply_bundle(client,plan,apply=True)
    assert len(result["created_skill_ids"]) == 1
    assert get(client,"/skills/"+result["created_skill_ids"][0])["scope"] == "private"
    assert m.apply_bundle(client,plan,apply=True)["status"] == "already_applied"
    assert sum(x["name"]=="reviewed-extra-v1" for x in get(client,"/skills")) == 1


def test_wrong_skill_hash_blocks_before_writes(client):
    bundle=private_bundle(client,with_skill=True)
    plan=plan_for(bundle)
    old=get(client,"/assistants/"+plan["assistant_id"])
    plan["skills"][0]["body_sha256"]="0"*64
    with pytest.raises(m.MigrationError,match="Skill body differs"):
        m.apply_bundle(client,plan,apply=True)
    assert get(client,"/assistants/"+plan["assistant_id"])==old


def test_revision_conflict_blocks_before_writes(client):
    bundle=private_bundle(client,with_skill=True)
    plan=plan_for(bundle)
    response=client.patch("/api/v1/assistants/"+plan["assistant_id"],json={"description":"Concurrent edit"})
    assert response.status_code==200
    with pytest.raises(m.MigrationError,match="revision or bindings changed"):
        m.apply_bundle(client,plan,apply=True)
    assert get(client,"/assistants/"+plan["assistant_id"])["description"]=="Concurrent edit"


def test_cross_account_and_admin_denied(client):
    bundle=private_bundle(client,with_skill=True)
    plan=plan_for(bundle)
    login(client,"admin")
    member(client,"other-member")
    with pytest.raises(m.MigrationError,match="exact intended member"):
        m.apply_bundle(client,plan,apply=True)
    login(client,"other-member")
    with pytest.raises(m.MigrationError,match="exact intended member"):
        m.apply_bundle(client,plan,apply=True)
    plan["username"]="other-member"
    with pytest.raises(m.MigrationError,match="HTTP 404"):
        m.apply_bundle(client,plan,apply=True)


def test_unreviewed_extra_tool_metadata_rejected(client):
    bundle=private_bundle(client,with_skill=True)
    plan=plan_for(bundle)
    body="# Synthetic body"
    plan["skills"].append({"name":"unsafe", "markdown":"---\nname: unsafe\nallowed-tools: call\n---\n"+body,
                           "body_sha256":m.digest(body),"default":False})
    with pytest.raises(m.MigrationError,match="metadata"):
        m.apply_bundle(client,plan,apply=True)
    assert not any(x["name"]=="unsafe" for x in get(client,"/skills"))


def test_assistant_manual_boundary_preserved(client):
    bundle=private_bundle(client,with_skill=True)
    plan=plan_for(bundle)
    response=client.patch("/api/v1/assistants/"+plan["assistant_id"],json={"connections":[{"connection_id":plan["connection_id"],"allowed_tools":["describe","query","call"],"auto_approved_tools":[]}]})
    assert response.status_code==200
    with pytest.raises(m.MigrationError,match="not manual read-only"):
        m.apply_bundle(client,plan,apply=True)


def test_rollback_exact_applied_version_without_deleting_skill(client):
    bundle=private_bundle(client,with_skill=True)
    plan=plan_for(bundle)
    path="/assistants/"+plan["assistant_id"]
    old=get(client,path)
    m.apply_bundle(client,plan,apply=True)
    result=m.apply_bundle(client,plan,rollback=True)
    assert result["status"]=="rolled_back"
    after=get(client,path)
    assert after["instructions"]==old["instructions"]
    assert after["skill_ids"]==old["skill_ids"]
    assert m.invariant(after)==m.invariant(old)
    assert after["revision"]==old["revision"]+2
    assert get(client,"/skills/"+bundle["skill"]["id"])["enabled"] is True


def test_rollback_rejects_later_edit(client):
    bundle=private_bundle(client,with_skill=True)
    plan=plan_for(bundle)
    m.apply_bundle(client,plan,apply=True)
    path="/api/v1/assistants/"+plan["assistant_id"]
    assert client.patch(path,json={"description":"later owner edit"}).status_code==200
    with pytest.raises(m.MigrationError,match="Rollback target"):
        m.apply_bundle(client,plan,rollback=True)
    assert client.get(path).json()["description"]=="later owner edit"


def test_https_subpath_relative_api_routes():
    import httpx
    called=[]
    def handle(request):
        called.append(str(request.url))
        return httpx.Response(200,json={"ok":True})
    with httpx.Client(base_url="https://example.invalid/project/kaiwu/",
                      transport=httpx.MockTransport(handle)) as client:
        assert m.request(client,"GET","api/v1/auth/me")=={"ok":True}
    assert called==["https://example.invalid/project/kaiwu/api/v1/auth/me"]
