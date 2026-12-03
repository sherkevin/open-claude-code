from fastapi.testclient import TestClient

from app.main import create_app
from test_api import configured, FakeRuntime, login, PASSWORD


def test_only_the_current_account_can_set_an_available_default(configured):
    app = create_app(configured, runtime_factory=FakeRuntime)
    route = "/api/v1/auth/me/default-assistant"
    with TestClient(app) as browser:
        service = app.state.service
        owners = [service.create_user({"username": name, "password": PASSWORD, "display_name": name, "role": "member"})
                  for name in ("owner", "other")]
        choices = [service.save_assistant({"name": name, "instructions": "", "scope": "private", "connections": []}, user=owner)
                   for name, owner in zip(("First", "Second"), owners)]
        target, foreign = (a["id"] for a in choices)
        assert browser.put(route, json={"assistant_id": target}).status_code == 401
        assert "default_assistant_id" not in login(browser, "owner")
        assert browser.put(route, json={"assistant_id": target}).json()["default_assistant_id"] == target
        assert browser.put(route, json={"assistant_id": foreign}).status_code == 404
        assert browser.put(route, json={"assistant_id": None, "user_id": owners[1]["id"]}).status_code == 422
        assert browser.put(route, json={}).status_code == 422
        assert browser.get("/api/v1/auth/me").json()["default_assistant_id"] == target

        fresh = TestClient(app)
        try:
            assert login(fresh, "owner")["default_assistant_id"] == target
            assert "default_assistant_id" not in login(fresh, "other")
            assert fresh.put(route, json={"assistant_id": target}).status_code == 404
        finally:
            fresh.close()

        service.save_assistant({"enabled": False}, target, user=owners[0])
        assert browser.put(route, json={"assistant_id": target}).status_code == 403
        assert "default_assistant_id" not in browser.put(route, json={"assistant_id": None}).json()
        assert "default_assistant_id" not in login(browser, "owner")
