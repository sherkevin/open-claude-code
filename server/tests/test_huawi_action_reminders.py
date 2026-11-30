"""E04: advance the product scheduler by hand; only a local SQLite inbox receives."""
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import conversation_schedules as schedules
from app.main import create_app
from app.message_queue import MessageQueue
from app.runtime import RunManager
from test_api import FakeRuntime, PASSWORD, configured, conversation, login, poll, send


@pytest.fixture
def clock(monkeypatch):
    class Clock(datetime):
        instant = datetime.fromisoformat("2026-03-06T12:00:00+00:00")

        @classmethod
        def now(cls, tz=None):
            assert tz is not None
            return cls.instant.astimezone(tz)

        @classmethod
        def set(cls, stamp):
            cls.instant = datetime.fromisoformat(stamp)
            assert cls.instant.tzinfo is not None

    monkeypatch.setattr(schedules, "datetime", Clock)
    monkeypatch.setattr(schedules, "now", lambda: Clock.now(timezone.utc).isoformat())
    # Tests tick the real enqueue and queue dispatch routines without a background race.
    monkeypatch.setattr(RunManager, "start_queue_worker", lambda self: None)
    return Clock


@pytest.fixture
def inbox(configured, tmp_path):
    database = tmp_path / "receiver.sqlite"
    with closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE attempts(slot TEXT, cid TEXT, body TEXT, accepted INTEGER)")

    class Receiver(FakeRuntime):
        fail = False
        lose_acknowledgement = False

        async def execute(self, run, message):
            slot = json.loads(run["execution_meta"]).get("schedule_id")
            if slot:
                with closing(sqlite3.connect(database)) as db, db:
                    db.execute("INSERT INTO attempts VALUES(?,?,?,?)",
                               (slot, self.conversation_id, message["text"], not self.fail))
                if self.lose_acknowledgement:
                    raise RuntimeError("synthetic receipt lost after acceptance")
                if self.fail:
                    raise RuntimeError("synthetic receiver unavailable")
            await super().execute(run, message)

        @classmethod
        def rows(cls):
            with closing(sqlite3.connect(database)) as db:
                return db.execute("SELECT * FROM attempts ORDER BY rowid").fetchall()

        @classmethod
        @contextmanager
        def app(cls):
            with TestClient(create_app(configured, runtime_factory=cls)) as client:
                if not client.app.state.service.db.one("SELECT id FROM users WHERE username='admin'"):
                    client.app.state.service.create_user({"username": "admin", "display_name": "Synthetic owner",
                                                          "role": "admin", "password": PASSWORD})
                login(client)
                yield client

    return Receiver


def schedule(client, route, recurrence, stamp, zone="America/New_York"):
    result = client.post(route, json={"text": "synthetic reminder", "timezone": zone,
                                      "recurrence": recurrence, "scheduled_at": stamp})
    assert result.status_code == 201, result.text
    return result.json()["id"]


def tick(client, *, dispatch=True):
    service = client.app.state.service
    schedules.enqueue_due_schedules(service)
    if not dispatch:
        return []
    queue = MessageQueue(service)
    states = []
    for candidate in queue.ready():
        run = queue.advance(candidate)
        if run:
            client.portal.call(service.manager.submit, run)
            states.append(poll(client, run)["status"])
    return states


@pytest.mark.parametrize("recurrence,second", [
    ("daily", "2026-03-08T13:00:00+00:00"), ("weekly", "2026-03-14T13:00:00+00:00"),
])
def test_wall_clock_delivery_restart_dedup_and_cancel(clock, inbox, recurrence, second):
    first = "2026-03-07T14:00:00+00:00"  # 09:00 New York, before DST.
    with inbox.app() as client:
        cid = conversation(client)["id"]
        route = f"/api/v1/conversations/{cid}/schedules"
        series = schedule(client, route, recurrence, first)
        assert tick(client) == [] and inbox.rows() == []
        clock.set(first)
        tick(client, dispatch=False)
        tick(client, dispatch=False)
        assert inbox.rows() == []
    # New ASGI lifespan, new DB connection, same durable scheduler and receiver files.
    with inbox.app() as client:
        assert tick(client) == ["succeeded"]
        assert tick(client) == []
        first_rows = inbox.rows()
        assert len(first_rows) == 1 and first_rows[0][1:] == (cid, "synthetic reminder", 1)
        entry = next(row for row in client.get(route).json() if row["id"] == series)
        assert entry["scheduled_at"] == second and entry["timezone"] == "America/New_York"
        clock.set(second)
        assert tick(client) == ["succeeded"] and tick(client) == []
        both = inbox.rows()
        assert len(both) == len({row[0] for row in both}) == 2
        assert both[1][1:] == both[0][1:]
        assert client.delete(f"{route}/{series}").status_code == 204
    clock.set("2026-03-25T14:00:00+00:00")
    with inbox.app() as client:
        assert tick(client) == [] and inbox.rows() == both


def test_denied_create_cancel_then_cancel_before_dispatch(clock, inbox):
    with inbox.app() as client:
        cid = conversation(client)["id"]
        route = f"/api/v1/conversations/{cid}/schedules"
        stamp = "2026-03-07T01:00:00+00:00"
        identity = schedule(client, route, "once", stamp, zone="Asia/Shanghai")
        assert client.post("/api/v1/users", json={"username": "peer", "password": PASSWORD,
                           "display_name": "Synthetic peer", "role": "member"}).status_code == 201
        login(client, "peer")
        assert client.delete(f"{route}/{identity}").status_code in (403, 404)
        assert client.post(route, json={"text": "other", "scheduled_at": stamp}).status_code in (403, 404)
        login(client)
        assert len(client.get(route).json()) == 1
        clock.set(stamp)
        tick(client, dispatch=False)
        assert client.delete(f"{route}/{identity}").status_code == 204
        assert tick(client) == [] and inbox.rows() == []


def test_receiver_failure_pauses_until_ack_and_future_slot(clock, inbox):
    with inbox.app() as client:
        cid = conversation(client)["id"]
        route = f"/api/v1/conversations/{cid}/schedules"
        first = "2026-03-07T01:00:00+00:00"
        series = schedule(client, route, "daily", first, zone="Asia/Shanghai")
        clock.set(first)
        inbox.fail = True
        assert tick(client) == ["failed"]
        assert tick(client) == []
        rows = inbox.rows()
        assert len(rows) == 1 and rows[0][-1] == 0
        paused = next(row for row in client.get(route).json() if row["id"] == series)
        assert paused["status"] == "paused" and paused["error"]
        assert client.post(f"{route}/{series}/resume", json={}).status_code == 409
    with inbox.app() as client:
        assert tick(client) == [] and inbox.rows() == rows
        inbox.fail = False
        # The product queue also requires resolution of the failed conversation run.
        manual = send(client, cid, "reviewed synthetic failure", "manual-review")
        assert poll(client, manual["run_id"])["status"] == "succeeded"
        resumed = client.post(f"{route}/{series}/resume", json={"acknowledge_failure": True})
        assert resumed.status_code == 200
        assert resumed.json()["scheduled_at"] == "2026-03-08T01:00:00+00:00"
        assert tick(client) == [] and inbox.rows() == rows
        clock.set(resumed.json()["scheduled_at"])
        assert tick(client) == ["succeeded"] and tick(client) == []
        after = inbox.rows()
        assert len(after) == 2 and after[1][-1] == 1 and after[0][0] != after[1][0]


def test_once_accepted_without_acknowledgement_is_not_replayed_after_restart(clock, inbox):
    stamp = "2026-03-07T01:00:00+00:00"
    with inbox.app() as client:
        cid = conversation(client)["id"]
        route = f"/api/v1/conversations/{cid}/schedules"
        identity = schedule(client, route, "once", stamp, zone="Asia/Shanghai")
        clock.set(stamp)
        inbox.lose_acknowledgement = True
        assert tick(client) == ["failed"]
        received = [(identity, cid, "synthetic reminder", 1)]
        assert inbox.rows() == received
    with inbox.app() as client:
        inbox.lose_acknowledgement = False
        assert tick(client) == [] and tick(client) == []
        entry = next(row for row in client.get(route).json() if row["id"] == identity)
        assert entry["status"] == "failed"
        assert inbox.rows() == received
