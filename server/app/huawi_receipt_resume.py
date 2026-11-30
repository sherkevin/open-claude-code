"""Admission for native history containing a host-projected business receipt."""

from .security import AppError


# An event source is usable as provenance only if the same host call attached it
# to the projected card and actually registered it against this run and tool.
_RECEIPT_SOURCES = """
    WITH candidate_runs(run_id, inherited_source) AS (
        SELECT r.id, NULL
        FROM conversations c JOIN runs r ON r.conversation_id = c.id AND r.user_id = c.user_id
        WHERE c.id = :conversation AND c.user_id = :user
          AND EXISTS (SELECT 1 FROM evidence_sources src WHERE src.run_id = r.id
                      AND src.resource_type = 'connection' AND src.tool_name = 'query')
          AND COALESCE(json_extract(r.execution_meta, '$.native_epoch'), 0) = c.native_epoch
        UNION ALL
        -- save_fork copies only authorized citations, without duplicating runs.
        -- A reset replaces the fork's seeded session, so its old copies no longer apply.
        SELECT DISTINCT origin.run_id, origin.id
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
    )
    SELECT DISTINCT s.id
    FROM candidate_runs r JOIN events e ON e.run_id = r.run_id AND e.type = 'tool.completed'
    JOIN json_each(e.data, '$.source_ids') ref ON ref.type = 'text'
    JOIN evidence_sources s ON s.id = ref.value AND s.run_id = r.run_id
    WHERE (r.inherited_source IS NULL OR r.inherited_source = s.id)
      AND json_type(e.data, '$.success') = 'true'
      AND json_extract(e.data, '$.subagent_child_id') IS NULL
      AND (json_type(e.data, '$.count_receipt') = 'object'
           OR json_type(e.data, '$.matrix_receipt') = 'object')
      AND json_type(e.data, '$.source_ids') = 'array'
      AND json_type(e.data, '$.business_result.source_ids') = 'array'
      AND EXISTS (SELECT 1 FROM json_each(e.data, '$.business_result.source_ids') card
                  WHERE card.type = 'text' AND card.value = s.id)
      AND s.kind = 'data' AND s.resource_type = 'connection' AND s.tool_name = 'query'
      AND json_extract(e.data, '$.tool_name') = 'mcp__c' || s.resource_id || '__query'
      AND NOT EXISTS (SELECT 1 FROM events discarded
                      WHERE discarded.run_id = r.run_id AND discarded.type = 'tool.discarded'
                        AND discarded.id > e.id
                        AND json_extract(discarded.data, '$.tool_call_id') = json_extract(e.data, '$.tool_call_id'))
"""


def require_readable_receipt_history(service, conversation_id, user_id):
    with service.db.lock:
        for source in service.db.all(_RECEIPT_SOURCES, {"conversation": conversation_id, "user": user_id}):
            try:
                service.evidence.get(source["id"], {"id": user_id})
            except AppError as exc:
                if exc.status not in (403, 404):
                    raise
                raise AppError(409, "BUSINESS_CONTEXT_REQUIRES_NEW_CONVERSATION",
                               "这段对话引用的业务来源已无法读取。请新建对话继续，原对话仍可查看。") from None
