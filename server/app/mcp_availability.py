"""Recover configured MCP discovery on demand, without executing business tools."""
from __future__ import annotations

import asyncio
import json
import time
from collections import OrderedDict

from .db import dump, offload, offload_write
from .security import AppError

DISCOVERY_RETRY_SECONDS = 10
DISCOVERY_TIMEOUT_SECONDS = 2
MAX_CONCURRENT_DISCOVERIES = 6
MAX_TRACKED_CONNECTIONS = 1024


class MCPAvailability:
    def __init__(self, service):
        self.service = service
        self.in_flight = set()
        self.next_attempt = OrderedDict()

    def _candidates(self, conversation_id):
        service = self.service
        conversation = service.require("conversations", conversation_id)
        if conversation["archived"] or not conversation["active_run_id"]:
            return []
        user = service.require("users", conversation["user_id"])
        if not user["enabled"]:
            return []
        assistant = service.usable_assistant(conversation["assistant_id"], user)
        current_ids = {item["connection_id"] for item in json.loads(assistant["connections"])
                       if item["allowed_tools"]}
        run = service.require("runs", conversation["active_run_id"])
        if run["status"] not in {"queued", "running"}:
            return []
        if json.loads(run.get("execution_meta") or "{}").get("recovery_mode") == "answer_only":
            return []
        snapshot = json.loads(run.get("capability_snapshot") or "null")
        if not snapshot:
            return []
        candidates = []
        for item in snapshot.get("connections", []):
            connection_id = item["connection_id"]
            if connection_id not in current_ids or not item["allowed_tools"]:
                continue
            try:
                row = service.require_resource("connections", connection_id, user)
            except AppError:
                continue
            if (row["enabled"] and row["status"] == "failed"
                    and row["revision"] == snapshot.get("connection_revisions", {}).get(connection_id)):
                candidates.append(row)
        return candidates

    def _reserve(self, row):
        key = row["id"], row["revision"]
        current = time.monotonic()
        if (len(self.in_flight) >= MAX_CONCURRENT_DISCOVERIES or key in self.in_flight
                or current < self.next_attempt.get(key, 0)):
            return None
        self.in_flight.add(key)
        self.next_attempt[key] = current + DISCOVERY_RETRY_SECONDS
        self.next_attempt.move_to_end(key)
        if len(self.next_attempt) > MAX_TRACKED_CONNECTIONS:
            self.next_attempt.popitem(last=False)
        return key

    async def remember_schema(self, row, remote, credential, run):
        """Use the completed tools/list only for future runs, never retest or replay a call."""
        from .connection_read_review import current_review, require_session_tool_eligible
        from .mcp_tools import contains_credential
        from .read_only_tools import discovered_definition

        if (self.service.policy.is_trial or not run or row["scope"] != "private"
                or row["owner_id"] != run["user_id"] or not row["read_only_review_revision"]):
            return False
        review = current_review(self.service, row, remote.name, run["created_at"])
        if not review:
            return False
        key = self._reserve(row)
        if not key:
            return False
        try:
            tools = json.loads(row["tools"])
            matches = [tool for tool in tools if tool["name"] == remote.name]
            if len(matches) != 1:
                return False
            stored = matches[0]
            candidate = discovered_definition(remote)
            if (candidate != {**stored, "inputSchema": remote.inputSchema}
                    or credential and contains_credential(candidate, credential)):
                return False
            if review["definition_digest"] == require_session_tool_eligible(candidate):
                return False
            stored["inputSchema"] = remote.inputSchema
            result = await offload_write(
                self.service.db.execute,
                "UPDATE connections SET tools=? WHERE id=? AND revision=? AND enabled=1 AND deleted=0 "
                "AND scope='private' AND owner_id=? AND status='connected' AND last_tested_at IS ? "
                "AND tools=? AND read_only_review_revision=? AND read_only_certifications=?",
                (dump(tools), row["id"], row["revision"], run["user_id"], row["last_tested_at"],
                 row["tools"], row["read_only_review_revision"], row["read_only_certifications"]),
            )
            return result.rowcount == 1
        finally:
            self.in_flight.discard(key)

    async def _probe(self, key, row):
        try:
            await self.service.probe_connection(row, timeout=DISCOVERY_TIMEOUT_SECONDS)
        finally:
            self.in_flight.discard(key)

    async def refresh(self, conversation_id):
        if self.service.policy.is_trial:
            return
        candidates = await offload(self._candidates, conversation_id)
        probes = []
        for row in candidates:
            key = self._reserve(row)
            if key:
                probes.append(self._probe(key, row))
        await asyncio.gather(*probes)
