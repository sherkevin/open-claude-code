"""Old-database migration and backfill for seeded conversation forks."""
import sqlite3
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.db import dump, now, uid
from app.huawi_receipt_resume import require_readable_receipt_history
from app.security import AppError
from app.service import Service
from test_huawi_receipt_resume import host_event


def conversation_for(service, owner, assistant):
    cid, timestamp = uid(), now()
    service.db.execute(
        "INSERT INTO conversations(id,user_id,assistant_id,title,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?)",
        (cid, owner, assistant, "Synthetic history", timestamp, timestamp),
    )
    return cid


@pytest.fixture
def legacy(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_KNOWLEDGE_EMBEDDING_MODEL", "local-lexical-v1")
    service = Service(Settings(data_dir=tmp_path, provider_settings=""))
    owner = service.create_user({
        "username": "legacy-owner", "display_name": "Owner", "role": "admin",
        "password": "synthetic-legacy-password",
    })
    row = service.save_connection({"name": "orders", "url": "http://localhost:18999/mcp"}, user=owner)
    definitions = [{"name": tool, "inputSchema": {"type": "object"}} for tool in ("query", "describe")]
    service.db.execute("UPDATE connections SET status='connected',tools=? WHERE id=?", (dump(definitions), row["id"]))
    assistant = service.save_assistant({"name": "Synthetic", "connections": [
        {"connection_id": row["id"], "allowed_tools": ["query", "describe"], "auto_approved_tools": []}
    ]}, user=owner)

    parent = conversation_for(service, owner["id"], assistant["id"])
    boundary = uid()
    service.db.execute(
        "INSERT INTO messages(id,conversation_id,role,text,created_at)"
        " VALUES(?,?,'assistant','Synthetic fork message',?)", (boundary, parent, now()))
    run_id = uid()
    service.db.execute(
        "INSERT INTO runs(id,conversation_id,user_id,client_request_id,message_id,"
        "assistant_message_id,status,kind,created_at,completed_at,execution_meta)"
        " VALUES(?,?,?,?,?,?,'succeeded','chat',?,?,?)",
        (run_id, parent, owner["id"], uid(), uid(), boundary, now(), now(), dump({})),
    )

    child = conversation_for(service, owner["id"], assistant["id"])
    copied = uid()
    service.db.execute(
        "INSERT INTO messages(id,conversation_id,role,text,created_at)"
        " SELECT ?,?,role,text,created_at FROM messages WHERE id=?", (copied, child, boundary))
    service.db.execute(
        "UPDATE conversations SET runtime_type='harness',harness_session_id=? WHERE id=?",
        (f"workspace-{child}", child))
    service.db.execute(
        "INSERT INTO conversation_forks(conversation_id,inherited_through_id) VALUES(?,?)",
        (child, copied))
    service.db.close()

    # Rebuild the fork table exactly as it existed before the parent link.
    conn = sqlite3.connect(tmp_path / "app.sqlite3")
    conn.executescript("""
        CREATE TABLE conversation_forks_legacy(
            conversation_id TEXT PRIMARY KEY REFERENCES conversations(id),
            inherited_through_id TEXT NOT NULL REFERENCES messages(id));
        INSERT INTO conversation_forks_legacy
            SELECT conversation_id, inherited_through_id FROM conversation_forks;
        DROP TABLE conversation_forks;
        ALTER TABLE conversation_forks_legacy RENAME TO conversation_forks;
    """)
    conn.commit()
    conn.close()

    reopened = Service(Settings(data_dir=tmp_path, provider_settings=""))
    yield SimpleNamespace(service=reopened, owner=owner, assistant=assistant["id"],
                          parent=parent, child=child, run_id=run_id, connection=row["id"])
    reopened.db.close()


def link(legacy):
    return legacy.service.db.one(
        "SELECT parent_conversation_id,boundary_run_id FROM conversation_forks WHERE conversation_id=?",
        (legacy.child,))


def test_legacy_fork_is_backfilled_and_still_blocks_after_revocation(legacy):
    row = link(legacy)
    assert row["parent_conversation_id"] == legacy.parent
    assert row["boundary_run_id"] == legacy.run_id
    legacy.service.db.event(legacy.run_id, "tool.completed", host_event(legacy.connection, []))
    assert require_readable_receipt_history(legacy.service, legacy.child, legacy.owner["id"]) is None
    legacy.service.db.execute("UPDATE connections SET enabled=0 WHERE id=?", (legacy.connection,))
    with pytest.raises(AppError) as error:
        require_readable_receipt_history(legacy.service, legacy.child, legacy.owner["id"])
    assert (error.value.status, error.value.code) == (409, "BUSINESS_CONTEXT_REQUIRES_NEW_CONVERSATION")


def test_legacy_fork_without_business_results_is_not_refused(legacy):
    row = link(legacy)
    assert row["parent_conversation_id"] == legacy.parent
    assert row["boundary_run_id"] == legacy.run_id
    legacy.service.db.execute("UPDATE connections SET enabled=0 WHERE id=?", (legacy.connection,))
    assert require_readable_receipt_history(legacy.service, legacy.child, legacy.owner["id"]) is None


def test_legacy_event_without_tool_name_uses_the_sibling_started_event(legacy):
    data = host_event(legacy.connection, [])
    del data["tool_name"]
    legacy.service.db.event(legacy.run_id, "tool.started", {
        "tool_call_id": data["tool_call_id"],
        "tool_name": f"mcp__c{legacy.connection}__query",
    })
    legacy.service.db.event(legacy.run_id, "tool.completed", data)
    assert require_readable_receipt_history(legacy.service, legacy.child, legacy.owner["id"]) is None
    legacy.service.db.execute("UPDATE connections SET enabled=0 WHERE id=?", (legacy.connection,))
    with pytest.raises(AppError) as error:
        require_readable_receipt_history(legacy.service, legacy.child, legacy.owner["id"])
    assert (error.value.status, error.value.code) == (409, "BUSINESS_CONTEXT_REQUIRES_NEW_CONVERSATION")
