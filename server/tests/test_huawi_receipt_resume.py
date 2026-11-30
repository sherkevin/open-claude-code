"""Offline continuation-policy tests with persisted, synthetic host events."""
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.db import dump, now, uid
from app.huawi_receipt_resume import require_readable_receipt_history
from app.runtime import result_fact_metadata
from app.security import AppError
from app.service import Service
from test_huawi_aggregate_runtime import COUNT_QUERY, aggregate_payload, envelope
from test_huawi_matrix_projection import example_query, example_result


def conversation_for(service, owner, assistant):
    cid, timestamp = uid(), now()
    service.db.execute(
        "INSERT INTO conversations(id,user_id,assistant_id,title,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?)",
        (cid, owner, assistant, "Synthetic history", timestamp, timestamp),
    )
    return cid


def completed_run(history, *, epoch=None):
    rid = uid()
    history.service.db.execute(
        "INSERT INTO runs(id,conversation_id,user_id,client_request_id,message_id,status,"
        "created_at,completed_at,execution_meta) VALUES(?,?,?,?,?,'succeeded',?,?,?)",
        (rid, history.cid, history.owner["id"], uid(), uid(), now(), now(),
         dump({} if epoch is None else {"native_epoch": epoch})),
    )
    return rid


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_KNOWLEDGE_EMBEDDING_MODEL", "local-lexical-v1")
    service = Service(Settings(data_dir=tmp_path, provider_settings=""))
    try:
        owner = service.create_user({
            "username": "history-owner", "display_name": "Owner", "role": "admin",
            "password": "synthetic-history-password",
        })
        connections = []
        bindings = []
        for name in ("orders", "stock"):
            row = service.save_connection({"name": name, "url": "http://localhost:18999/mcp"}, user=owner)
            definitions = [{"name": tool, "inputSchema": {"type": "object"}} for tool in ("query", "describe")]
            service.db.execute("UPDATE connections SET status='connected',tools=? WHERE id=?",
                               (dump(definitions), row["id"]))
            connections.append(row["id"])
            bindings.append({"connection_id": row["id"], "allowed_tools": ["query", "describe"],
                             "auto_approved_tools": []})
        assistant = service.save_assistant({"name": "Synthetic history", "connections": bindings}, user=owner)
        cid = conversation_for(service, owner["id"], assistant["id"])
        yield SimpleNamespace(service=service, owner=owner, assistant=assistant["id"], cid=cid,
                              first=connections[0], second=connections[1], bindings=bindings)
    finally:
        service.db.close()


def registered(history, rid, connection, tool="query"):
    return history.service.evidence.register(
        rid, "data", "Synthetic source", {"table": "synthetic"}, "synthetic excerpt",
        resource_type="connection", resource_id=connection, tool_name=tool,
    )


def host_event(connection, sources, kind="count"):
    if kind == "count":
        response, query = envelope(aggregate_payload(total=1)), COUNT_QUERY
    else:
        response, query = example_result(), example_query()
        query["group_by"] = ["order_code"]
    data = result_fact_metadata(True, response, sources, query)
    assert kind + "_receipt" in data
    assert data["source_ids"] == data["business_result"]["source_ids"] == [s["id"] for s in sources]
    return {"tool_name": f"mcp__c{connection}__query", "tool_call_id": uid(), "success": True, **data}


def revoke(history, connection):
    history.service.db.execute("UPDATE connections SET enabled=0 WHERE id=?", (connection,))


def check(history):
    return require_readable_receipt_history(history.service, history.cid, history.owner["id"])


def assert_new_conversation_required(history):
    with pytest.raises(AppError) as error:
        check(history)
    assert (error.value.status, error.value.code) == (409, "BUSINESS_CONTEXT_REQUIRES_NEW_CONVERSATION")


@pytest.mark.parametrize("kind", ["count", "matrix"])
def test_registered_query_receipt_rechecks_current_source_access(history, kind):
    rid = completed_run(history)
    source = registered(history, rid, history.first)
    history.service.db.event(rid, "tool.completed", host_event(history.first, [source], kind))
    assert check(history) is None
    revoke(history, history.first)
    assert_new_conversation_required(history)


def test_removing_only_query_from_the_assistant_revokes_the_bound_source(history):
    rid = completed_run(history)
    source = registered(history, rid, history.first)
    history.service.db.event(rid, "tool.completed", host_event(history.first, [source]))
    changed = [dict(history.bindings[0], allowed_tools=["describe"]), history.bindings[1]]
    history.service.save_assistant({"connections": changed}, history.assistant, user=history.owner)
    assert_new_conversation_required(history)


@pytest.mark.parametrize("case", [
    "failed", "ordinary-card", "text", "different-event", "missing-card", "no-source",
    "only-event-id", "only-card-id", "unregistered", "different-run",
    "different-connection", "different-registered-tool", "different-event-tool",
])
def test_unproven_history_does_not_block_a_new_request(history, case):
    rid = completed_run(history)
    source_rid = completed_run(history) if case == "different-run" else rid
    source = registered(history, source_rid,
                        history.second if case == "different-connection" else history.first,
                        "describe" if case == "different-registered-tool" else "query")
    data = host_event(history.first, [source])
    event_type = "tool.completed"
    if case == "failed":
        data["success"] = False
    elif case == "ordinary-card":
        del data["count_receipt"]
    elif case == "text":
        data = {"text": "synthetic count_receipt " + source["id"]}
        event_type = "message.updated"
    elif case == "different-event":
        event_type = "tool.started"
    elif case == "missing-card":
        del data["business_result"]
    elif case == "no-source":
        data = host_event(history.first, [])
    elif case == "only-event-id":
        data["business_result"]["source_ids"] = []
    elif case == "only-card-id":
        data["source_ids"] = []
    elif case == "unregistered":
        data["source_ids"] = data["business_result"]["source_ids"] = [uid()]
    elif case == "different-event-tool":
        data["tool_name"] = f"mcp__c{history.first}__describe"
    history.service.db.event(rid, event_type, data)
    revoke(history, history.first)
    revoke(history, history.second)
    assert check(history) is None


@pytest.mark.parametrize("revoked_first", [False, True])
def test_any_bound_denial_blocks_even_with_a_second_readable_receipt(history, revoked_first):
    for connection in (history.first, history.second):
        rid = completed_run(history)
        source = registered(history, rid, connection)
        history.service.db.event(rid, "tool.completed", host_event(connection, [source]))
    assert check(history) is None
    revoke(history, history.first if revoked_first else history.second)
    assert_new_conversation_required(history)


def test_unrelated_conversation_subject_and_prior_epoch_are_excluded(history):
    rid = completed_run(history)
    source = registered(history, rid, history.first)
    history.service.db.event(rid, "tool.completed", host_event(history.first, [source]))
    revoke(history, history.first)
    assert_new_conversation_required(history)  # Missing historical epoch means epoch zero.
    fresh = conversation_for(history.service, history.owner["id"], history.assistant)
    assert require_readable_receipt_history(history.service, fresh, history.owner["id"]) is None
    other = history.service.create_user({
        "username": "other-subject", "display_name": "Other", "role": "member",
        "password": "synthetic-other-password",
    })
    assert require_readable_receipt_history(history.service, history.cid, other["id"]) is None
    history.service.db.execute("UPDATE conversations SET native_epoch=1 WHERE id=?", (history.cid,))
    assert check(history) is None
    rid = completed_run(history, epoch=1)
    history.service.db.execute("UPDATE connections SET enabled=1 WHERE id=?", (history.first,))
    source = registered(history, rid, history.first)
    history.service.db.event(rid, "tool.completed", host_event(history.first, [source]))
    revoke(history, history.first)
    assert_new_conversation_required(history)


@pytest.mark.parametrize("discard_same_call", [True, False])
def test_later_discard_excludes_only_the_original_completed_call(history, discard_same_call):
    rid = completed_run(history)
    source = registered(history, rid, history.first)
    data = host_event(history.first, [source])
    history.service.db.event(rid, "tool.completed", data)
    history.service.db.event(rid, "tool.discarded", {
        "tool_call_id": data["tool_call_id"] if discard_same_call else uid(),
        "tool_name": data["tool_name"],
    })
    revoke(history, history.first)
    if discard_same_call:
        assert check(history) is None
    else:
        assert_new_conversation_required(history)


def test_subagent_completion_does_not_bind_the_parent_history(history):
    rid = completed_run(history)
    source = registered(history, rid, history.first)
    data = host_event(history.first, [source])
    history.service.db.event(rid, "tool.completed", {**data, "subagent_child_id": uid()})
    revoke(history, history.first)
    assert check(history) is None


def fork_message(history, cid, *, citations=(), role="assistant", run_id=None):
    message_id = uid()
    history.service.db.execute(
        "INSERT INTO messages(id,conversation_id,role,run_id,text,citations,created_at)"
        " VALUES(?,?,?,?,'Synthetic fork message',?,?)",
        (message_id, cid, role, run_id, dump(citations), now()),
    )
    return message_id


def seed_fork(history, child, boundary):
    history.service.db.execute("INSERT INTO conversation_forks VALUES(?,?)", (child, boundary))
    history.service.db.execute(
        "UPDATE conversations SET runtime_type='harness',harness_session_id=? WHERE id=?",
        (f"workspace-{child}", child),
    )


def test_seeded_fork_rechecks_the_copied_parent_receipt_until_session_replacement(history):
    rid = completed_run(history)
    source = registered(history, rid, history.first)
    history.service.db.event(rid, "tool.completed", host_event(history.first, [source], "matrix"))
    child = conversation_for(history.service, history.owner["id"], history.assistant)
    fork_message(history, child, citations=[source])
    seed_fork(history, child, fork_message(history, child))
    assert require_readable_receipt_history(history.service, child, history.owner["id"]) is None
    revoke(history, history.first)
    with pytest.raises(AppError) as error:
        require_readable_receipt_history(history.service, child, history.owner["id"])
    assert (error.value.status, error.value.code) == (409, "BUSINESS_CONTEXT_REQUIRES_NEW_CONVERSATION")
    history.service.db.execute(
        "UPDATE conversations SET native_epoch=native_epoch+1,harness_session_id=? WHERE id=?",
        (uid(), child),
    )
    assert require_readable_receipt_history(history.service, child, history.owner["id"]) is None


@pytest.mark.parametrize("case", [
    "no-parent-receipt", "other-source-in-parent-event", "fake-id", "user-message",
    "after-boundary", "child-run-message", "different-owner", "different-assistant",
])
def test_fork_requires_a_copied_assistant_citation_to_the_proven_parent_source(history, case):
    rid = completed_run(history)
    source = registered(history, rid, history.first)
    if case != "no-parent-receipt":
        event_source = registered(history, rid, history.second) if case == "other-source-in-parent-event" else source
        connection = history.second if case == "other-source-in-parent-event" else history.first
        history.service.db.event(rid, "tool.completed", host_event(connection, [event_source]))
    child_owner, assistant = history.owner, history.assistant
    if case == "different-owner":
        child_owner = history.service.create_user({
            "username": "fork-member", "display_name": "Member", "role": "member",
            "password": "synthetic-fork-member",
        })
    if case == "different-assistant":
        assistant = history.service.save_assistant({"name": "Other", "connections": []}, user=child_owner)["id"]
    child = conversation_for(history.service, child_owner["id"], assistant)
    if case == "after-boundary":
        seed_fork(history, child, fork_message(history, child))
    child_run = None
    if case == "child-run-message":
        child_run = completed_run(SimpleNamespace(service=history.service, owner=child_owner, cid=child))
    message = fork_message(history, child, citations=[{"id": uid()}] if case == "fake-id" else [source],
                           role="user" if case == "user-message" else "assistant", run_id=child_run)
    if case != "after-boundary":
        seed_fork(history, child, message)
    revoke(history, history.first)
    revoke(history, history.second)
    assert require_readable_receipt_history(history.service, child, child_owner["id"]) is None
