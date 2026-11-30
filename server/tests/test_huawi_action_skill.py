"""E06: explicit Skill operations with synthetic rules, separate users and sessions."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fastapi.testclient import TestClient

from app.main import create_app
from test_api import FakeRuntime, PASSWORD, client, configured, conversation, login, poll, send


def member(client, username):
    response = client.post("/api/v1/users", json={"username": username, "password": PASSWORD,
                           "display_name": "Synthetic member", "role": "member"})
    assert response.status_code == 201


def test_discussion_creates_no_rule_explicit_save_and_scoped_restoration(client):
    member(client, "author")
    member(client, "peer")
    login(client, "author")
    cid = conversation(client)["id"]
    run = send(client, cid, "Discuss synthetic preference without saving it.", "discussion")
    assert poll(client, run["run_id"])["status"] == "succeeded"
    route = "/api/v1/skills"
    assert client.get(route).json() == []
    fields = {"name": "Fixture preference", "instructions": "Show synthetic totals first"}
    assert client.post(route, json={**fields, "scope": "team"}).status_code == 403
    created = client.post(route, json=fields)
    assert created.status_code == 201, created.text
    first = created.json()
    item = route + "/" + first["id"]
    assert first["scope"] == "private" and first["revision"] == 1
    second = client.patch(item, json={"instructions": "Show synthetic units first", "expected_revision": 1})
    assert second.status_code == 200 and second.json()["revision"] == 2
    for username in ("peer", "admin"):
        login(client, username)
        assert client.get(item).status_code == 404
        assert client.get(item + "/versions").status_code == 404
        assert client.patch(item, json={"instructions": "other", "expected_revision": 2}).status_code == 404
    login(client, "author")
    history = client.get(item + "/versions").json()
    assert [v["revision"] for v in history] == [2, 1]
    assert client.patch(item, json={"scope": "team", "expected_revision": 2}).status_code == 403
    # Restore just the reviewed rule text without reviving old permissions or versions.
    restore = {"instructions": history[1]["instructions"], "expected_revision": 2}
    third = client.patch(item, json=restore)
    assert third.status_code == 200 and third.json()["revision"] == 3
    assert third.json()["scope"] == "private" and third.json()["instructions"] == fields["instructions"]
    assert client.patch(item, json=restore).status_code == 409
    assert [v["revision"] for v in client.get(item + "/versions").json()] == [3, 2, 1]


def test_same_base_concurrent_writers_on_independent_connections(client, configured):
    created = client.post("/api/v1/skills", json={"name": "Contended rule", "instructions": "Original"})
    assert created.status_code == 201
    item = "/api/v1/skills/" + created.json()["id"]
    start = Barrier(2, timeout=5)

    def save(session, note):
        start.wait()
        return session.patch(item, json={"instructions": note, "expected_revision": 1})

    with TestClient(create_app(configured, runtime_factory=FakeRuntime)) as other:
        login(other)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(save, session, note) for session, note in ((client, "Alpha"), (other, "Beta"))]
            responses = [future.result(timeout=12) for future in futures]
    assert sorted(r.status_code for r in responses) == [200, 409]
    winner = next(r.json() for r in responses if r.status_code == 200)
    assert client.get(item).json()["instructions"] == winner["instructions"]
    assert [v["revision"] for v in client.get(item + "/versions").json()] == [2, 1]
    # Existing manual API clients that omitted the new field still work.
    assert client.patch(item, json={"description": "Legacy caller"}).json()["revision"] == 3
