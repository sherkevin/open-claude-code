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


@pytest.mark.parametrize("case", ["failed", "text", "different-event"])
def test_non_business_history_does_not_block_a_new_request(history, case):
    rid = completed_run(history)
    source = registered(history, rid, history.first)
    data = host_event(history.first, [source])
    event_type = "tool.completed"
    if case == "failed":
        data["success"] = False
    elif case == "text":
        data = {"text": "synthetic count_receipt " + source["id"]}
        event_type = "message.updated"
    elif case == "different-event":
        event_type = "tool.started"
    history.service.db.event(rid, event_type, data)
    revoke(history, history.first)
    revoke(history, history.second)
    assert check(history) is None


@pytest.mark.parametrize("case", [
    "source-less", "legacy-without-source-fields", "only-event-source",
    "only-card-source", "unregistered", "foreign-run", "foreign-connection",
    "foreign-registered-tool", "foreign-tool", "card-only", "receipt-only",
])
def test_legacy_business_result_without_complete_source_provenance_blocks(history, case):
    rid = completed_run(history)
    source = registered(
        history, rid, history.second if case == "foreign-connection" else history.first,
        "describe" if case == "foreign-registered-tool" else "query")
    data = host_event(history.first, [source])
    if case == "source-less":
        data["source_ids"] = data["business_result"]["source_ids"] = []
    elif case == "legacy-without-source-fields":
        del data["source_ids"]
        del data["business_result"]["source_ids"]
    elif case == "only-event-source":
        data["business_result"]["source_ids"] = []
    elif case == "only-card-source":
        data["source_ids"] = []
    elif case == "unregistered":
        data["source_ids"] = data["business_result"]["source_ids"] = [uid()]
    elif case == "foreign-run":
        other = completed_run(history)
        data["source_ids"] = data["business_result"]["source_ids"] = [
            registered(history, other, history.first)["id"]]
    elif case == "foreign-tool":
        data["tool_name"] = f"mcp__c{history.first}__describe"
    elif case == "card-only":
        del data["count_receipt"]
    elif case == "receipt-only":
        del data["business_result"]
    history.service.db.event(rid, "tool.completed", data)
    revoke(history, history.first)
    revoke(history, history.second)
    assert_new_conversation_required(history)


def test_legacy_business_result_card_rechecks_its_known_source(history):
    rid = completed_run(history)
    source = registered(history, rid, history.first)
    data = host_event(history.first, [source])
    del data["count_receipt"]  # A structured card without an aggregate receipt.
    history.service.db.event(rid, "tool.completed", data)
    assert check(history) is None
    revoke(history, history.first)
    assert_new_conversation_required(history)


def test_legacy_receipt_without_card_rechecks_its_known_source(history):
    rid = completed_run(history)
    source = registered(history, rid, history.first)
    data = host_event(history.first, [source])
    del data["business_result"]
    history.service.db.event(rid, "tool.completed", data)
    assert check(history) is None
    revoke(history, history.first)
    assert_new_conversation_required(history)


def test_source_less_legacy_result_rechecks_the_recorded_connection(history):
    rid = completed_run(history)
    data = host_event(history.first, [])
    history.service.db.event(rid, "tool.completed", data)
    assert check(history) is None
    revoke(history, history.second)
    assert check(history) is None
    revoke(history, history.first)
    assert_new_conversation_required(history)


def test_source_less_legacy_result_rechecks_the_assistant_query_grant(history):
    rid = completed_run(history)
    history.service.db.event(rid, "tool.completed", host_event(history.first, []))
    changed = [dict(history.bindings[0], allowed_tools=["describe"]), history.bindings[1]]
    history.service.save_assistant({"connections": changed}, history.assistant, user=history.owner)
    assert_new_conversation_required(history)


def test_ordinary_text_and_non_business_tool_history_is_not_blocked(history):
    rid = completed_run(history)
    history.service.db.event(rid, "message.updated", {
        "text": "Synthetic note with a business-looking number 17.",
        "count_receipt": {"counts": [{"alias": "cnt", "value": 17}]},
    })
    history.service.db.event(rid, "tool.completed", {
        "tool_name": f"mcp__c{history.first}__describe", "tool_call_id": uid(),
        "success": True, "source_ids": [], "result_facts": {},
    })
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


def seed_fork(history, child, boundary, *, parent=None, boundary_run=None):
    history.service.db.execute(
        "INSERT INTO conversation_forks(conversation_id,inherited_through_id,"
        "parent_conversation_id,boundary_run_id) VALUES(?,?,?,?)",
        (child, boundary, parent, boundary_run))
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


def test_seeded_fork_without_citation_cannot_recheck_a_source_less_parent_result(history):
    rid = completed_run(history)
    history.service.db.event(rid, "tool.completed", host_event(history.first, []))
    child = conversation_for(history.service, history.owner["id"], history.assistant)
    seed_fork(history, child, fork_message(history, child), parent=history.cid, boundary_run=rid)
    assert require_readable_receipt_history(history.service, child, history.owner["id"]) is None
    revoke(history, history.first)
    with pytest.raises(AppError) as error:
        require_readable_receipt_history(history.service, child, history.owner["id"])
    assert (error.value.status, error.value.code) == (
        409, "BUSINESS_CONTEXT_REQUIRES_NEW_CONVERSATION")


def test_linked_fork_after_reset_drops_the_parent_chain(history):
    rid = completed_run(history)
    history.service.db.event(rid, "tool.completed", host_event(history.first, []))
    child = conversation_for(history.service, history.owner["id"], history.assistant)
    seed_fork(history, child, fork_message(history, child), parent=history.cid, boundary_run=rid)
    revoke(history, history.first)
    history.service.db.execute(
        "UPDATE conversations SET native_epoch=native_epoch+1,harness_session_id=? WHERE id=?",
        (uid(), child))
    # A reset replaces the seeded session, so the inherited parent history is
    # gone; refusing here would be a false denial, not a safety win.
    assert require_readable_receipt_history(history.service, child, history.owner["id"]) is None


def test_linked_fork_inherits_parent_runs_up_to_the_boundary_only(history):
    boundary_rid = completed_run(history)
    history.service.db.event(boundary_rid, "tool.completed", host_event(history.first, []))
    child = conversation_for(history.service, history.owner["id"], history.assistant)
    seed_fork(history, child, fork_message(history, child), parent=history.cid, boundary_run=boundary_rid)
    later = completed_run(history)
    history.service.db.event(later, "tool.completed", host_event(history.second, []))
    revoke(history, history.second)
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
    if case == "other-source-in-parent-event":
        # The copied citation selects the parent run, whose structured result
        # was actually bound to the other, now unreadable source.
        with pytest.raises(AppError) as error:
            require_readable_receipt_history(history.service, child, child_owner["id"])
        assert (error.value.status, error.value.code) == (
            409, "BUSINESS_CONTEXT_REQUIRES_NEW_CONVERSATION")
    else:
        assert require_readable_receipt_history(history.service, child, child_owner["id"]) is None


def test_missing_event_tool_name_falls_back_to_sibling_tool_started(history):
    rid = completed_run(history)
    data = host_event(history.first, [])
    del data["tool_name"]
    history.service.db.event(rid, "tool.started", {
        "tool_call_id": data["tool_call_id"],
        "tool_name": f"mcp__c{history.first}__query",
    })
    history.service.db.event(rid, "tool.completed", data)
    assert check(history) is None
    revoke(history, history.first)
    assert_new_conversation_required(history)


@pytest.mark.parametrize("case", ["plain", "registered", "revoked", "mismatch", "other_tool", "malformed", "empty_id", "count"])
def test_directory_card_requires_its_own_read_grant(history, case):
    rid = completed_run(history)
    sources = [registered(history, rid, history.first, "query" if case == "other_tool" else "describe")]
    card = result_fact_metadata(True, {"structuredContent": {"records": [{"name": "quantity"}]}},
                                [] if case in {"plain", "revoked"} else sources)
    assert "business_result" in card
    card.update(success=True, tool_name=f"mcp__c{history.first}__describe", tool_call_id=uid())
    if case == "revoked":
        history.service.save_assistant({"connections": [dict(history.bindings[0], allowed_tools=["query"])]},
                                       history.assistant, user=history.owner)
    elif case == "mismatch":
        other = registered(history, rid, history.second, "describe")
        card["source_ids"] = [other["id"]]
    elif case in {"malformed", "empty_id"}:
        card["source_ids"] = card["business_result"]["source_ids"] = [1 if case == "malformed" else ""]
    elif case == "count":
        card["count_receipt"] = {}
    history.service.db.event(rid, "tool.completed", card)
    if case in {"plain", "registered"}:
        assert check(history) is None
    else:
        assert_new_conversation_required(history)
