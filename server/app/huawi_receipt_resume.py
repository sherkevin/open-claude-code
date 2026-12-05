"""Admission for native history containing a host-projected business receipt."""

import json
import re

from .security import AppError


# Only a successful, non-subagent tool completion that survived a later
# discard can have entered native history as a structured business result.
# Candidate runs are this conversation's current native generation plus the
# parent runs a seeded fork copied through its boundary.
_CANDIDATE_RUNS = """
    WITH candidate_runs(run_id) AS (
        SELECT r.id
        FROM conversations c JOIN runs r ON r.conversation_id = c.id AND r.user_id = c.user_id
        WHERE c.id = :conversation AND c.user_id = :user
          AND COALESCE(json_extract(r.execution_meta, '$.native_epoch'), 0) = c.native_epoch
        UNION
        -- Legacy forks saved before the parent link was persisted fall back to
        -- their copied citations.  A reset replaces the fork's seeded session,
        -- so its old copies no longer apply.
        SELECT DISTINCT origin.run_id
        FROM conversations child
        JOIN conversation_forks f ON f.conversation_id = child.id
        JOIN messages boundary ON boundary.id = f.inherited_through_id AND boundary.conversation_id = child.id
        JOIN messages m ON m.conversation_id = child.id AND m.rowid <= boundary.rowid
        JOIN json_each(m.citations) citation ON citation.type = 'object'
        JOIN evidence_sources origin ON origin.id = json_extract(citation.value, '$.id')
        JOIN runs parent_run ON parent_run.id = origin.run_id AND parent_run.user_id = child.user_id
        JOIN conversations parent ON parent.id = parent_run.conversation_id AND parent.user_id = child.user_id
        WHERE child.id = :conversation AND child.user_id = :user
          AND child.harness_session_id = 'workspace-' || child.id
          AND m.run_id IS NULL AND m.role = 'assistant' AND parent.assistant_id = child.assistant_id
        UNION
        -- Forks created after the parent link was persisted inherit every
        -- parent run up to the exact boundary run, without depending on copied
        -- citations: a source-less parent result carries no citation to copy.
        -- A reset replaces the fork's seeded session and cuts the parent chain,
        -- so the parent runs are no longer candidates after a reset.
        SELECT pr.id
        FROM conversations child
        JOIN conversation_forks f ON f.conversation_id = child.id
        JOIN conversations parent ON parent.id = f.parent_conversation_id AND parent.user_id = child.user_id
        JOIN runs boundary_run ON boundary_run.id = f.boundary_run_id AND boundary_run.conversation_id = parent.id
        JOIN runs pr ON pr.conversation_id = parent.id AND pr.user_id = child.user_id
             AND pr.rowid <= boundary_run.rowid
             AND COALESCE(json_extract(pr.execution_meta, '$.native_epoch'), 0) =
                 COALESCE(parent.native_epoch, 0)
        WHERE child.id = :conversation AND child.user_id = :user
          AND child.harness_session_id = 'workspace-' || child.id
          AND parent.assistant_id = child.assistant_id
    )
"""
_BUSINESS_RESULTS = _CANDIDATE_RUNS + """
    SELECT e.run_id, e.id, e.data
    FROM candidate_runs r JOIN events e ON e.run_id = r.run_id AND e.type = 'tool.completed'
    WHERE json_type(e.data, '$.success') = 'true'
      AND json_extract(e.data, '$.subagent_child_id') IS NULL
      AND (json_type(e.data, '$.business_result') = 'object'
           OR json_type(e.data, '$.count_receipt') = 'object'
           OR json_type(e.data, '$.matrix_receipt') = 'object')
      AND NOT EXISTS (SELECT 1 FROM events discarded
                      WHERE discarded.run_id = e.run_id AND discarded.type = 'tool.discarded'
                        AND discarded.id > e.id
                        AND json_extract(discarded.data, '$.tool_call_id') = json_extract(e.data, '$.tool_call_id'))
"""


def _identifiers(value):
    """Return a non-empty array of opaque IDs, or None for absent provenance."""
    if value == []:
        return None
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise _denied()
    return value


def _connection_readable(service, conversation_id, user_id, tool_name):
    """Recheck the recorded read tool on a source-less event."""
    match = re.fullmatch(r"mcp__c([A-Za-z0-9_-]{1,100})__(query|describe)", tool_name) \
        if isinstance(tool_name, str) else None
    if match is None:
        return False
    try:
        user = service.require("users", user_id)
        if not user["enabled"]:
            return False
        connection = service.require_resource("connections", match.group(1), user)
        conversation = service.require("conversations", conversation_id, user)
        assistant = service.usable_assistant(conversation["assistant_id"], user)
    except AppError as exc:
        if exc.status not in (403, 404):
            raise
        return False
    bindings = assistant["connections"]
    bindings = json.loads(bindings) if isinstance(bindings, str) else bindings
    if not isinstance(bindings, list):
        return False
    bound = next((item for item in bindings if isinstance(item, dict)
                  and item.get("connection_id") == connection["id"]), None)
    return bool(connection["enabled"] and bound and match.group(2) in bound.get("allowed_tools", []))


def _event_tool_name(service, run_id, data):
    """Resolve the tool name, falling back to the sibling tool.started event."""
    tool_name = data.get("tool_name")
    if isinstance(tool_name, str) and tool_name:
        return tool_name
    tool_call_id = data.get("tool_call_id")
    if not isinstance(tool_call_id, str) or not tool_call_id:
        return None
    row = service.db.one("""
        SELECT json_extract(data, '$.tool_name') AS tool_name
        FROM events
        WHERE run_id = ? AND type = 'tool.started'
          AND json_extract(data, '$.tool_call_id') = ?
          AND json_type(data, '$.tool_name') = 'text'
        ORDER BY id DESC LIMIT 1
    """, (run_id, tool_call_id))
    return row["tool_name"] if row else None


def _require_provenance(service, conversation_id, user_id, run_id, data, verified):
    tool_name = _event_tool_name(service, run_id, data)
    from .private_metric_batch import CANONICAL
    if tool_name == CANONICAL:
        from .metric_settlement_history import readable_settlement
        return readable_settlement(service, conversation_id, user_id, run_id, data, verified)
    card = data.get("business_result")
    operation = "query"
    if isinstance(tool_name, str) and tool_name.endswith("__describe"):
        if not isinstance(card, dict) or any(k in data for k in (
                "count_receipt", "matrix_receipt", "metric_batch_receipt", "paged_count_receipt")):
            return False
        operation = "describe"
    event_ids = _identifiers(data.get("source_ids", []))
    if card is not None and not isinstance(card, dict):
        return False
    card_ids = _identifiers(card.get("source_ids", [])) if card is not None else None
    if card is not None:
        if event_ids is None and card_ids is None:
            # Legacy card with no provenance at all: the host-recorded read
            # connection is the only remaining authorization boundary.
            return _connection_readable(service, conversation_id, user_id, tool_name)
        if event_ids != card_ids:
            return False  # One side declares IDs; incomplete binding is not proven.
        declared = (*event_ids, *card_ids)
    else:
        if event_ids is None:
            return _connection_readable(service, conversation_id, user_id, tool_name)
        declared = tuple(event_ids)
    for source_id in dict.fromkeys(declared):
        source = service.db.one(
            "SELECT * FROM evidence_sources WHERE id=? AND run_id=?", (source_id, run_id))
        if (not source or source["kind"] != "data" or source["resource_type"] != "connection"
                or source["tool_name"] != operation
                or tool_name != "mcp__c" + str(source["resource_id"]) + "__" + operation):
            return False
        key = (run_id, source_id)
        if key not in verified:
            try:
                service.evidence.get(source_id, {"id": user_id})
            except AppError as exc:
                if exc.status not in (403, 404):
                    raise
                return False
            verified.add(key)
    return True


def require_publishable_receipt(service, run, data):
    """Check the new result inside the event transaction, before delivery to the model."""
    from .private_metric_batch import CANONICAL
    name = data.get("tool_name", "")
    if (name != CANONICAL and not re.fullmatch(r"mcp__c[A-Za-z0-9_-]{1,100}__(query|describe)", name)):
        return
    if data.get("subagent_child_id") or not any(
            isinstance(data.get(k), dict) for k in ("business_result", "count_receipt", "matrix_receipt")):
        return
    if not _require_provenance(service, run["conversation_id"], run["user_id"], run["id"], data, set()):
        raise _denied()


def _denied():
    return AppError(409, "BUSINESS_CONTEXT_REQUIRES_NEW_CONVERSATION",
                    "本次消息未提交。暂无法核实本会话的历史业务结果。请在新会话补上查询对象和筛选条件，再按当前权限查询。原对话仍可查看。")


def require_readable_receipt_history(service, conversation_id, user_id):
    with service.db.lock:
        from .manual_search import require_readable_history
        require_readable_history(service, conversation_id, user_id, _CANDIDATE_RUNS)
        verified = set()
        for event in service.db.all(_BUSINESS_RESULTS, {"conversation": conversation_id, "user": user_id}):
            try:
                data = json.loads(event["data"])
            except (TypeError, ValueError):
                raise _denied() from None
            if not _require_provenance(service, conversation_id, user_id, event["run_id"], data, verified):
                raise _denied()
