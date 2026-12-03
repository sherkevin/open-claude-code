"""D05-01 synthetic checks: catalog, private import/binding, install/update boundaries.

No external ClawHub or customer system is reached.  The test only uses the
existing in-process API and synthetic runtime fixture.
"""
from test_api import PASSWORD, client, configured, login  # noqa: F401


def _member(client, username):
    result = client.post(
        "/api/v1/users",
        json={"username": username, "password": PASSWORD, "display_name": username},
    )
    assert result.status_code == 201, result.text
    return result.json()


def _skills(client):
    response = client.get("/api/v1/skills")
    assert response.status_code == 200, response.text
    return {item["id"]: item for item in response.json()}


def _available(client, assistant_id):
    response = client.get(f"/api/v1/assistants/{assistant_id}/skills")
    assert response.status_code == 200, response.text
    return {item["id"]: item for item in response.json()}


def test_member_skill_lifecycle_respects_scope_version_and_revocation(client):
    # One shared (team) catalog entry is created by the administrator; one
    # administrator-private entry must stay invisible to members.
    team_skill = client.post(
        "/api/v1/skills",
        json={"name": "Team catalog", "instructions": "team instructions", "scope": "team"},
    )
    assert team_skill.status_code == 201, team_skill.text
    team_skill = team_skill.json()
    admin_private = client.post(
        "/api/v1/skills",
        json={"name": "Admin private", "instructions": "admin only"},
    )
    assert admin_private.status_code == 201, admin_private.text
    admin_private = admin_private.json()

    _member(client, "d05-alice")
    _member(client, "d05-bob")
    login(client, "d05-alice")

    # A member can import/create only their own private Skill.
    private = client.post(
        "/api/v1/skills",
        json={"name": "Alice private", "instructions": "private v1"},
    )
    assert private.status_code == 201, private.text
    private = private.json()
    assert private["scope"] == "private"
    published = client.post(
        "/api/v1/skills",
        json={"name": "Alice tries team", "instructions": "not allowed", "scope": "team"},
    )
    assert published.status_code == 403
    assert published.json()["error"]["code"] == "ADMIN_REQUIRED"

    # Discovery catalog: shared entries plus only the member's own private one.
    catalog = _skills(client)
    assert team_skill["id"] in catalog
    assert private["id"] in catalog
    assert admin_private["id"] not in catalog

    # Install (bind) a shared Skill and a private Skill to a private assistant.
    assistant = client.post(
        "/api/v1/assistants",
        json={"name": "Alice assistant", "skill_ids": [team_skill["id"], private["id"]]},
    )
    assert assistant.status_code == 201, assistant.text
    assistant = assistant.json()
    available = _available(client, assistant["id"])
    assert set(available) == {team_skill["id"], private["id"]}
    assert available[private["id"]]["revision"] == 1
    conversation = client.post(
        "/api/v1/conversations", json={"assistant_id": assistant["id"]}
    )
    assert conversation.status_code == 201, conversation.text
    conversation = conversation.json()

    # Private Skills do not leak to another member or to the administrator.
    login(client, "d05-bob")
    assert private["id"] not in _skills(client)
    assert client.get(f"/api/v1/skills/{private['id']}").status_code == 404
    assert client.patch(
        f"/api/v1/skills/{private['id']}", json={"name": "stolen"}
    ).status_code == 404
    assert client.post(
        "/api/v1/assistants",
        json={"name": "Bob steals", "skill_ids": [private["id"]]},
    ).status_code == 404
    login(client, "admin")
    assert client.get(f"/api/v1/skills/{private['id']}").status_code == 404

    # Update creates a new revision; old content stays in version history and
    # the assistant availability reflects the current revision.
    login(client, "d05-alice")
    updated = client.patch(
        f"/api/v1/skills/{private['id']}", json={"instructions": "private v2"}
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["revision"] == 2
    versions = client.get(f"/api/v1/skills/{private['id']}/versions")
    assert versions.status_code == 200, versions.text
    versions = versions.json()
    assert [item["revision"] for item in versions] == [2, 1]
    assert next(item for item in versions if item["revision"] == 1)["instructions"] == "private v1"
    assert _available(client, assistant["id"])[private["id"]]["revision"] == 2

    # A stale expected_revision is rejected instead of overwriting v2.
    conflict = client.patch(
        f"/api/v1/skills/{private['id']}",
        json={"expected_revision": 1, "instructions": "stale write"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "SKILL_REVISION_CONFLICT"
    assert client.get(f"/api/v1/skills/{private['id']}").json()["instructions"] == "private v2"

    # Revoking the binding removes the Skill from selection; no message or run
    # may be written for the refused request.
    unbound = client.patch(
        f"/api/v1/assistants/{assistant['id']}",
        json={"skill_ids": [team_skill["id"]]},
    )
    assert unbound.status_code == 200, unbound.text
    assert set(_available(client, assistant["id"])) == {team_skill["id"]}
    before = client.get(f"/api/v1/conversations/{conversation['id']}/messages").json()
    refused = client.post(
        f"/api/v1/conversations/{conversation['id']}/messages",
        json={
            "client_request_id": "d05-revoked",
            "text": "use the revoked skill",
            "file_ids": [],
            "skill_ids": [private["id"]],
        },
    )
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "SKILL_UNAVAILABLE"
    assert client.get(f"/api/v1/conversations/{conversation['id']}/messages").json() == before
    rebound = client.patch(
        f"/api/v1/assistants/{assistant['id']}",
        json={"skill_ids": [team_skill["id"], private["id"]]},
    )
    assert rebound.status_code == 200, rebound.text

    # Disabling is also enforced at selection time; re-enabling restores use.
    disabled = client.patch(
        f"/api/v1/skills/{private['id']}",
        json={"expected_revision": 2, "enabled": False},
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["revision"] == 3
    assert private["id"] not in _available(client, assistant["id"])
    denied = client.post(
        f"/api/v1/conversations/{conversation['id']}/messages",
        json={
            "client_request_id": "d05-disabled",
            "text": "use the disabled skill",
            "file_ids": [],
            "skill_ids": [private["id"]],
        },
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "SKILL_UNAVAILABLE"
    enabled = client.patch(
        f"/api/v1/skills/{private['id']}",
        json={"expected_revision": 3, "enabled": True},
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["revision"] == 4
    accepted = client.post(
        f"/api/v1/conversations/{conversation['id']}/messages",
        json={
            "client_request_id": "d05-reenabled",
            "text": "use the re-enabled skill",
            "file_ids": [],
            "skill_ids": [private["id"]],
        },
    )
    assert accepted.status_code == 202, accepted.text

    # A team assistant cannot install a private Skill; a shared Skill bound to
    # assistants cannot silently become private.
    login(client, "admin")
    team_assistant = client.post(
        "/api/v1/assistants", json={"name": "Team assistant", "scope": "team"}
    )
    assert team_assistant.status_code == 201, team_assistant.text
    team_assistant = team_assistant.json()
    private_dependency = client.patch(
        f"/api/v1/assistants/{team_assistant['id']}",
        json={"skill_ids": [admin_private["id"]]},
    )
    assert private_dependency.status_code == 422
    assert private_dependency.json()["error"]["code"] == "PRIVATE_DEPENDENCY"
    installed = client.patch(
        f"/api/v1/assistants/{team_assistant['id']}",
        json={"skill_ids": [team_skill["id"]]},
    )
    assert installed.status_code == 200, installed.text
    narrowed = client.patch(
        f"/api/v1/skills/{team_skill['id']}", json={"scope": "private"}
    )
    assert narrowed.status_code == 409
    assert narrowed.json()["error"]["code"] == "RESOURCE_IN_USE"
