"""HW-037g: bounded, owner-authenticated verification of one private business run.

This client is deliberately narrow. It reuses the already merged
``migrate_private_business_bundle.py`` request/``apply_bundle`` functions, so the
member identity, private assistant, private owner connection, reviewed migration
receipt and the manual ``describe``/``query`` binding are verified by the same
code that performed the migration.

It can:

* read-only verify that the reviewed migration is already applied (it never
  applies, rolls back or changes permissions);
* create exactly one dedicated conversation and submit exactly one run after an
  explicit start flag and operator confirmation; and
* read one explicitly supplied run, scoped to its expected conversation.

It never grants tools, calls a business tool itself, decides/creates approvals,
exports rows, dumps a full trace, retries an uncertain POST or touches another
run. Reports contain only statuses, identifiers, hashes, safe counts and a
strictly projected aggregation receipt; no question, answer, row, label or
credential text is written anywhere.

A genuine run is only "evidence structure verified". The receipt itself reports
``scope_verified=False``; this client therefore never asserts customer scope,
data completeness or live customer parity.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import importlib.util
import json
import os
import re
import secrets
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx


def _load_migration_client():
    path = Path(__file__).resolve().with_name("migrate_private_business_bundle.py")
    if not path.is_file():
        raise RuntimeError("The merged private business migration client is unavailable")
    spec = importlib.util.spec_from_file_location("kaiwu_private_business_bundle", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Reuse the merged client instead of duplicating authentication, resource
# scoping or migration hashing rules.
migration = _load_migration_client()
MigrationError = migration.MigrationError
request = migration.request
apply_bundle = migration.apply_bundle
load_plan = migration.load_plan
digest = migration.digest

SCHEMA = "hw037g-private-business-run-verification/v1"
RECEIPT_SCHEMA = "hw037g-private-business-run-receipt/v1"
TERMINAL = frozenset({"succeeded", "failed", "cancelled", "interrupted"})
AWAITING = "awaiting_approval"
CLIENT_REQUEST_ID = re.compile(r"^hw037g-[a-f0-9]{32}$")
SAFE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,99}$")
MAX_SAFE_INTEGER = 9_007_199_254_740_991
MAX_QUESTION_CHARACTERS = 50_000
ALLOWED_TOOLS = ("describe", "query")
_ISSUED_REQUEST_IDS: set[str] = set()

NEXT_STEP = {
    "awaiting_approval": (
        "The run is waiting for manual approval. Open the dedicated conversation "
        "in the workbench and decide the pending tool request in the normal "
        "manual approval UI. This client does not create, vote on or approve "
        "any approval and will not resubmit the run."
    ),
    "poll_timeout": (
        "The bounded observation window ended before the run became terminal. "
        "Re-run this read-only command with the same conversation/run id later; "
        "do not submit the question again."
    ),
    "snapshot": (
        "This was a single read-only snapshot; the run was not terminal yet. "
        "Re-run with the same conversation/run id to continue observing; do not "
        "submit the question again."
    ),
}


class VerificationError(RuntimeError):
    """A controlled verification failure; never carries credentials or rows."""


def check(condition, message):
    if not condition:
        raise VerificationError(message)


def _now():
    return datetime.now(timezone.utc).isoformat()


def new_client_request_id():
    """Return a process-unique, non-guessable request id for exactly one run."""
    while True:
        value = "hw037g-" + secrets.token_hex(16)
        if value not in _ISSUED_REQUEST_IDS:
            _ISSUED_REQUEST_IDS.add(value)
            return value


class ScopedReceipt:
    """Create-once, atomically updated, mode-0600 receipt for this exact scope.

    The first write uses O_EXCL so a pre-existing file is never overwritten.
    Later writes only replace this process's own file via an atomic rename.
    """

    def __init__(self, path):
        check(path is not None, "A receipt path is required to record run identifiers")
        self.path = Path(path)
        check(self.path.parent.is_dir(), "Receipt directory does not exist")
        check(not self.path.exists(), "Receipt already exists; inspect instead of overwriting")
        self._created = False

    def write(self, payload):
        text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        check(self.path.parent.is_dir(), "Receipt directory does not exist")
        if not self._created:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            self._created = True
        else:
            temp = self.path.with_name(self.path.name + ".tmp-" + secrets.token_hex(6))
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    stream.write(text)
            except BaseException:
                try:
                    os.unlink(temp)
                except OSError:
                    pass
                raise
            os.replace(temp, self.path)
            return
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)


def _record(receipt, state):
    state["receipt_updated_at"] = _now()
    state.setdefault("receipt_schema", RECEIPT_SCHEMA)
    try:
        receipt.write(state)
    except OSError as exc:
        raise VerificationError(
            "Could not write the scoped receipt; stop and inspect the current "
            "conversation/run state instead of resubmitting"
        ) from exc


# ---------------------------------------------------------------------------
# Read-only configuration verification (never applies or edits anything)
# ---------------------------------------------------------------------------

def _sha256_json(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def verify_config(client, plan, *, prefix="/api/v1"):
    """Prove the exact member/private/manual migration is already in effect.

    ``apply_bundle`` is invoked in preview mode only. A preview means the
    reviewed migration is not applied, so this client fails closed instead of
    silently writing it.
    """
    try:
        preview = apply_bundle(client, plan, prefix=prefix)
    except MigrationError as exc:
        raise VerificationError(
            f"Reviewed private configuration is not verified: {exc}"
        ) from exc

    check(
        preview.get("status") == "already_applied",
        "Reviewed migration is not already applied; this client never applies it. "
        "Run the reviewed migration client separately, then verify again",
    )

    user = request(client, "GET", prefix + "/auth/me")
    check(
        user.get("username") == plan["username"] and user.get("role") == "member",
        "Sign in as the exact intended member, not an administrator",
    )
    owner = migration.resource_id(user.get("id"))

    assistant = request(
        client, "GET", f"{prefix}/assistants/{migration.resource_id(plan['assistant_id'])}"
    )
    connection = request(
        client, "GET", f"{prefix}/connections/{migration.resource_id(plan['connection_id'])}"
    )
    migration.private(assistant, owner, "Assistant")
    migration.private(connection, owner, "Connection")

    check(
        connection.get("revision") == plan["connection_revision"]
        == preview.get("connection_revision"),
        "Connection revision differs from the approved manifest",
    )
    check(connection.get("status") == "connected", "Owner connection is not connected")
    tools = {tool.get("name") for tool in connection.get("tools", [])}
    check(set(ALLOWED_TOOLS) <= tools, "Read-only tool catalog missing describe/query")

    bindings = assistant.get("connections", [])
    check(len(bindings) == 1, "Assistant must bind exactly the owner connection")
    binding = bindings[0]
    check(
        binding.get("connection_id") == plan["connection_id"],
        "Assistant is not bound to the approved owner connection",
    )
    check(
        set(binding.get("allowed_tools", [])) == set(ALLOWED_TOOLS),
        "Assistant tool scope is not exactly describe/query",
    )
    check(
        binding.get("auto_approved_tools") == [],
        "Assistant auto-approves business tools; manual approval is required",
    )

    check(
        assistant.get("revision") == preview.get("assistant_revision"),
        "Assistant revision changed during verification",
    )
    check(
        digest(assistant.get("instructions", "")) == preview.get("instructions_sha256"),
        "Assistant instructions hash differs from the migration receipt",
    )
    check(
        assistant.get("skill_ids") == preview.get("skill_ids"),
        "Assistant skill bindings differ from the migration receipt",
    )

    config_material = {
        "assistant_id": assistant["id"],
        "assistant_revision": assistant["revision"],
        "instructions_sha256": digest(assistant["instructions"]),
        "skill_ids": sorted(assistant.get("skill_ids", [])),
        "connection_id": connection["id"],
        "connection_revision": connection["revision"],
        "connection_status": connection["status"],
        "allowed_tools": sorted(binding.get("allowed_tools", [])),
        "auto_approved_tools": sorted(binding.get("auto_approved_tools", [])),
    }
    return {
        "status": "verified",
        "migration_status": "already_applied",
        "member_username": plan["username"],
        "assistant_id": assistant["id"],
        "assistant_revision": assistant["revision"],
        "assistant_base_sha256": plan["assistant_base_sha256"],
        "instructions_sha256": digest(assistant["instructions"]),
        "skill_count": len(assistant.get("skill_ids", [])),
        "connection_id": connection["id"],
        "connection_revision": connection["revision"],
        "allowed_tools": sorted(binding.get("allowed_tools", [])),
        "auto_approved_tools": [],
        "manual_only": True,
        "config_sha256": _sha256_json(config_material),
    }


# ---------------------------------------------------------------------------
# Strict, minimal projection of returned evidence
# ---------------------------------------------------------------------------

def sanitize_count_receipt(receipt):
    """Return only allowlisted, typed aggregate cells; drop rows, labels, extras."""
    if not isinstance(receipt, dict):
        return None
    result = {}
    dataset = receipt.get("dataset")
    if isinstance(dataset, str) and SAFE_NAME.fullmatch(dataset):
        result["dataset"] = dataset
    if receipt.get("receipt_kind") == "tool_reported_count_cells":
        result["receipt_kind"] = "tool_reported_count_cells"
    for key in ("returned_aggregate_rows", "page_size"):
        value = receipt.get(key)
        if type(value) is int and 0 <= value <= MAX_SAFE_INTEGER:
            result[key] = value
    if type(receipt.get("scope_verified")) is bool:
        result["scope_verified"] = receipt["scope_verified"]
    counts = receipt.get("counts")
    if isinstance(counts, list) and 0 < len(counts) <= 32:
        safe = []
        for item in counts:
            if not isinstance(item, dict):
                continue
            alias = item.get("alias")
            aggregate = item.get("aggregate")
            value = item.get("value")
            if (
                isinstance(alias, str)
                and SAFE_NAME.fullmatch(alias)
                and aggregate in ("count", "count_distinct")
                and type(value) is int
                and 0 <= value <= MAX_SAFE_INTEGER
            ):
                safe.append(
                    {"alias": alias, "aggregate": aggregate, "value": value}
                )
        if safe:
            result["counts"] = safe
    return result if result.get("receipt_kind") == "tool_reported_count_cells" and result.get("counts") else None


def evidence_from_trace(trace, *, run_id, conversation_id):
    """Project only scoped counts and safe aggregation cells from one trace."""
    check(isinstance(trace, dict), "Run trace is not an object")
    trace_run = trace.get("run")
    check(isinstance(trace_run, dict), "Run trace has no run object")
    check(trace_run.get("id") == run_id, "Run trace belongs to a different run")
    check(
        trace_run.get("conversation_id") == conversation_id,
        "Run trace belongs to a different conversation",
    )
    events = trace.get("events")
    check(isinstance(events, list), "Run trace has no event list")

    completed_events = [
        event
        for event in events
        if isinstance(event, dict)
        and event.get("type") == "tool.completed"
        and isinstance(event.get("data"), dict)
        and not event["data"].get("subagent_child_id")
    ]
    receipts = []
    matrix_receipts = 0
    successes = 0
    for event in completed_events:
        data = event["data"]
        if data.get("success") is True:
            successes += 1
        if data.get("success") is True:
            projected = sanitize_count_receipt(data.get("count_receipt"))
            if projected is not None:
                receipts.append(projected)
            if data.get("matrix_receipt") is not None:
                matrix_receipts += 1

    approval_required = sum(
        1
        for event in events
        if isinstance(event, dict) and event.get("type") == "approval.required"
    )
    approval_resolved = sum(
        1
        for event in events
        if isinstance(event, dict) and event.get("type") == "approval.resolved"
    )
    return {
        "tool_completed_count": len(completed_events),
        "tool_success_count": successes,
        "tool_failure_count": len(completed_events) - successes,
        "approval_required_count": approval_required,
        "approval_resolved_count": approval_resolved,
        "aggregation_receipt_count": len(receipts),
        "aggregation_receipts": receipts[:8],
        "matrix_receipt_count": matrix_receipts,
        "manual_gate_observed": approval_required > 0,
    }


def _read_trace(client, prefix, run_id):
    trace = request(client, "GET", f"{prefix}/runs/{migration.resource_id(run_id)}/trace")
    check(isinstance(trace, dict), "Run trace is not an object")
    return trace


def _answer_evidence(trace, conversation_id, run_id, expected_question):
    # The owner-authorized run trace contains only this run's messages.
    # Do not read the entire conversation (which may contain unrelated turns).
    messages = trace.get("messages")
    check(isinstance(messages, list), "Conversation messages are not a list")
    check(all(isinstance(item, dict) and item.get("run_id") == run_id
              and item.get("conversation_id") == conversation_id for item in messages),
          "Trace messages are not scoped to the exact run/conversation")
    scoped = messages
    user_messages = [item for item in scoped if item.get("role") == "user"]
    assistant_messages = [item for item in scoped if item.get("role") == "assistant"]
    check(
        len(user_messages) == 1,
        "Expected exactly one user message for the supplied run in this conversation",
    )
    check(len(assistant_messages) <= 1, "Unexpected duplicate assistant messages")

    user_message = user_messages[0]
    selected_skills = user_message.get("skills") or []
    if expected_question is not None:
        check(
            user_message.get("text") == expected_question,
            "Submitted question differs from the exact supplied question",
        )
        check(
            selected_skills == [],
            "Run selected explicit skills; this contract requires an empty skill list",
        )

    answer = assistant_messages[0].get("text") if assistant_messages else ""
    answer = answer if isinstance(answer, str) else ""
    user_text = user_message.get("text")
    user_text = user_text if isinstance(user_text, str) else ""
    return {
        "model_answer": {
            "state": "present" if answer.strip() else "absent",
            "characters": len(answer),
            "sha256": hashlib.sha256(answer.encode("utf-8")).hexdigest(),
        },
        "question": {
            "sha256": hashlib.sha256(user_text.encode("utf-8")).hexdigest(),
            "characters": len(user_text),
            "explicit_skills": len(selected_skills),
            "exact_match_verified": expected_question is not None,
        },
    }


# ---------------------------------------------------------------------------
# Bounded read/poll of exactly one run
# ---------------------------------------------------------------------------

def _read_conversation(client, prefix, conversation_id):
    conversation = request(
        client, "GET", f"{prefix}/conversations/{migration.resource_id(conversation_id)}"
    )
    check(isinstance(conversation, dict), "Conversation is not an object")
    return conversation


def _poll_run(client, *, prefix, run_id, conversation_id, model_id, reasoning_level,
              seconds, interval):
    """Read only this run until terminal/awaiting approval or the deadline.

    Never calls cancel, steering, approval or any other mutating endpoint.
    """
    deadline = time.monotonic() + max(0, seconds)
    while True:
        run = request(client, "GET", f"{prefix}/runs/{run_id}")
        check(isinstance(run, dict), "Run view is not an object")
        check(run.get("id") == run_id, "Run view does not match the requested run")
        check(
            run.get("conversation_id") == conversation_id,
            "Run does not belong to the expected conversation",
        )
        if model_id is not None:
            check(
                run.get("model_id") == model_id
                and run.get("reasoning_level") == reasoning_level,
                "Run model/reasoning differs from the fixed intended selection",
            )
        status = run.get("status")
        if status in TERMINAL:
            return run, "terminal"
        if status == AWAITING or run.get("approvals"):
            return run, "awaiting_approval"
        if seconds <= 0:
            return run, "snapshot"
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return run, "poll_timeout"
        time.sleep(min(max(interval, 0.05), remaining))


def _stop_status(run, stop):
    if stop == "awaiting_approval":
        return AWAITING
    if stop == "terminal":
        return run.get("status")
    return stop


def _base_state(mode):
    return {
        "schema": SCHEMA,
        "receipt_schema": RECEIPT_SCHEMA,
        "mode": mode,
        "customer_parity": "not_asserted",
        "live_customer_data_exported": False,
        "full_trace_dumped": False,
        "started_at": _now(),
    }


def _finish_report(state, *, status, next_step, **extra):
    state.update(
        status=status,
        next_step=next_step,
        customer_parity="not_asserted",
        finished_at=_now(),
    )
    state.update(extra)
    state["verification"] = {
        "member": "verified",
        "private_assistant_connection": "verified",
        "migration_config_hashes": "verified",
        "manual_tool_scope": "verified",
        "run_ownership": extra.get("run_ownership", "verified"),
        "manual_at_run_time": extra.get("manual_at_run_time", "unknown"),
        "model_answer": (extra.get("evidence") or {}).get("model_answer", {}).get(
            "state", "unknown"
        ),
        "business_evidence": (
            "structure_verified"
            if (extra.get("evidence") or {}).get("aggregation_receipt_count")
            else (
                "tool_events_without_aggregate_receipt"
                if (extra.get("evidence") or {}).get("tool_completed_count")
                else "none"
            )
        ),
        "aggregation_scope": "unknown",
        "customer_parity": "not_asserted",
    }
    state["unknowns"] = [
        "business data correctness and completeness",
        "identity-to-business-scope mapping",
        "live customer parity",
    ]
    return state


# ---------------------------------------------------------------------------
# One new dedicated run (explicit start + operator confirmation only)
# ---------------------------------------------------------------------------

def verify_new_run(client, plan, *, question, model_id, reasoning_level, receipt_path,
                   start=False, operator_confirmed=False, prefix="/api/v1",
                   poll_seconds=180, poll_interval=0.5,
                   title="HW-037g R3 只读后端验收"):
    check(
        start is True and operator_confirmed is True,
        "Refusing to create a run without the explicit start flag and operator confirmation",
    )
    check(isinstance(question, str), "Question must be text")
    check(question.strip() and len(question) <= MAX_QUESTION_CHARACTERS,
          "Question is empty or exceeds the service limit")
    check(isinstance(model_id, str) and 1 <= len(model_id) <= 100, "Invalid model id")
    check(isinstance(reasoning_level, str) and 1 <= len(reasoning_level) <= 30,
          "Invalid reasoning level")
    check(isinstance(poll_seconds, int) and 0 <= poll_seconds <= 600,
          "Poll window must be 0..600 seconds")

    # Fail before any network call or side effect if the receipt cannot be
    # created safely.
    receipt = ScopedReceipt(receipt_path)
    config = verify_config(client, plan, prefix=prefix)
    state = _base_state("new_run")
    state["config"] = config

    conversation_payload = {
        "assistant_id": plan["assistant_id"],
        "title": title,
        "model_id": model_id,
        "reasoning_level": reasoning_level,
        "auto_model_routing": False,
        "permission_mode": "manual",
    }
    state["status"] = "conversation_creation_started"
    _record(receipt, state)
    try:
        conversation = request(
            client, "POST", f"{prefix}/conversations", expected=201,
            payload=conversation_payload,
        )
    except MigrationError as exc:
        raise VerificationError(
            f"Conversation creation is uncertain: {exc}. Inspect the workbench "
            "before doing anything else; this client does not retry."
        ) from exc
    check(isinstance(conversation, dict), "Conversation response is not an object")
    conversation_id = migration.resource_id(conversation.get("id"))
    state["conversation"] = {
        "id": conversation_id,
        "assistant_id": conversation.get("assistant_id"),
        "permission_mode": conversation.get("permission_mode"),
        "auto_model_routing": conversation.get("auto_model_routing"),
        "model_id": conversation.get("model_id"),
        "reasoning_level": conversation.get("reasoning_level"),
    }
    state["status"] = "conversation_created"
    _record(receipt, state)

    check(
        conversation.get("assistant_id") == plan["assistant_id"],
        "Dedicated conversation is not bound to the approved assistant",
    )
    check(
        conversation.get("model_id") == model_id
        and conversation.get("reasoning_level") == reasoning_level,
        "Dedicated conversation did not fix the intended model/reasoning",
    )
    check(
        conversation.get("auto_model_routing") is False,
        "Dedicated conversation enabled automatic model routing",
    )
    check(
        conversation.get("permission_mode") == "manual"
        and "manual" in (conversation.get("permission_modes") or []),
        "Dedicated conversation is not in manual permission mode",
    )

    # Re-read immediately before submit: the mode and model must still be the
    # exact manual/fixed configuration the operator confirmed.
    current = _read_conversation(client, prefix, conversation_id)
    check(current.get("id") == conversation_id and current.get("assistant_id") == plan["assistant_id"],
          "Conversation identity or assistant changed before submission")
    check(verify_config(client, plan, prefix=prefix) == config,
          "Approved configuration changed before submission")
    check(
        current.get("permission_mode") == "manual",
        "Conversation permission mode changed before submission",
    )
    check(
        current.get("auto_model_routing") is False
        and current.get("model_id") == model_id
        and current.get("reasoning_level") == reasoning_level,
        "Conversation model/routing changed before submission",
    )

    client_request_id = new_client_request_id()
    check(CLIENT_REQUEST_ID.fullmatch(client_request_id), "Invalid request identifier")
    state["request"] = {
        "client_request_id": client_request_id,
        "question_sha256": hashlib.sha256(question.encode("utf-8")).hexdigest(),
        "question_characters": len(question),
        "empty_explicit_skills": True,
        "auto_route": False,
        "manual_permission_mode": True,
        "fixed_model_id": model_id,
        "fixed_reasoning_level": reasoning_level,
    }
    message_payload = {
        "client_request_id": client_request_id,
        "text": question,
        "file_ids": [],
        "skill_ids": [],
        "model_id": model_id,
        "reasoning_level": reasoning_level,
        "auto_route": False,
    }
    state["status"] = "submission_started"
    _record(receipt, state)
    try:
        submitted = request(
            client, "POST", f"{prefix}/conversations/{conversation_id}/messages",
            expected=202, payload=message_payload,
        )
    except MigrationError as exc:
        state["status"] = "submission_uncertain"
        state["next_step"] = (
            "The single POST result is uncertain. Do not resubmit. Inspect the "
            "dedicated conversation for a new run and record its id manually."
        )
        _record(receipt, state)
        raise VerificationError(
            f"Run submission is uncertain: {exc}. Do not resubmit; inspect the "
            f"dedicated conversation {conversation_id}."
        ) from exc

    check(isinstance(submitted, dict), "Message submission response is not an object")
    run_id = migration.resource_id(submitted.get("run_id"))
    state["run"] = {"id": run_id, "status": "unverified", "conversation_id": conversation_id}
    state["status"] = "run_id_received"
    _record(receipt, state)
    message = submitted.get("message")
    check(isinstance(message, dict), "Message submission has no message object")
    check(message.get("run_id") == run_id, "Submitted message does not match the run")
    check(message.get("conversation_id") == conversation_id,
          "Submitted message belongs to a different conversation")
    check(message.get("role") == "user", "Submitted message is not the user turn")
    check(message.get("text") == question, "Submitted text is not the exact question")
    check(message.get("file_ids") == [], "Submitted message unexpectedly has files")
    check(message.get("skills") == [], "Submitted message unexpectedly selected skills")

    state["run"] = {
        "id": run_id,
        "status": "queued",
        "conversation_id": conversation_id,
    }
    state["status"] = "run_submitted"
    _record(receipt, state)

    try:
        run, stop = _poll_run(
            client, prefix=prefix, run_id=run_id, conversation_id=conversation_id,
            model_id=model_id, reasoning_level=reasoning_level,
            seconds=poll_seconds, interval=poll_interval,
        )
        status = _stop_status(run, stop)
        trace = _read_trace(client, prefix, run_id)
        evidence = evidence_from_trace(
            trace, run_id=run_id, conversation_id=conversation_id
        )
        answers = _answer_evidence(
            trace, conversation_id, run_id, expected_question=question
        )
        evidence.update(answers)
    except (MigrationError, VerificationError) as exc:
        state["status"] = "observe_failed"
        state["next_step"] = (
            "Observation failed after the run was submitted. Do not resubmit; "
            "read the same conversation/run id later."
        )
        _record(receipt, state)
        raise VerificationError(
            f"Run {run_id} was submitted but observation failed: {exc}. "
            "Do not resubmit."
        ) from exc

    state["run"] = {
        "id": run_id,
        "status": run.get("status"),
        "conversation_id": run.get("conversation_id"),
        "model_id": run.get("model_id"),
        "reasoning_level": run.get("reasoning_level"),
        "pending_approval_count": len(run.get("approvals") or []),
    }
    state["evidence"] = evidence
    next_step = NEXT_STEP.get(
        stop,
        "Evidence recorded. This verifies the configured contract and returned "
        "structure only; it does not assert data scope, completeness or customer parity."
        if status in TERMINAL
        else "Read-only observation finished.",
    )
    report = _finish_report(
        state,
        status=status,
        next_step=next_step,
        evidence=evidence,
        run_ownership="verified",
        manual_at_run_time="verified_at_submit",
    )
    _record(receipt, report)
    return report


# ---------------------------------------------------------------------------
# Read one explicitly supplied run (no creation, no mutation)
# ---------------------------------------------------------------------------

def verify_existing_run(client, plan, *, conversation_id, run_id,
                        expected_question=None, model_id=None, reasoning_level=None,
                        receipt_path=None, prefix="/api/v1",
                        poll_seconds=0, poll_interval=0.5):
    check(
        expected_question is None
        or (isinstance(expected_question, str) and expected_question.strip()
            and len(expected_question) <= MAX_QUESTION_CHARACTERS),
        "Supplied question is empty or exceeds the service limit",
    )
    check(model_id is None or (isinstance(model_id, str) and 1 <= len(model_id) <= 100),
          "Invalid model id")
    check(reasoning_level is None
          or (isinstance(reasoning_level, str) and 1 <= len(reasoning_level) <= 30),
          "Invalid reasoning level")
    check((model_id is None) == (reasoning_level is None),
          "Supply both model id and reasoning level, or neither")
    check(isinstance(poll_seconds, int) and 0 <= poll_seconds <= 600,
          "Poll window must be 0..600 seconds")

    # No side effect is possible in this mode, but a pre-existing receipt is
    # still refused rather than overwritten.
    receipt = ScopedReceipt(receipt_path) if receipt_path is not None else None
    config = verify_config(client, plan, prefix=prefix)
    state = _base_state("existing_run")
    state["config"] = config

    conversation_id = migration.resource_id(conversation_id)
    run_id = migration.resource_id(run_id)
    state["conversation"] = {"id": conversation_id}
    state["run"] = {"id": run_id, "status": "unread"}
    state["status"] = "read_started"
    if receipt is not None:
        _record(receipt, state)

    conversation = _read_conversation(client, prefix, conversation_id)
    check(
        conversation.get("assistant_id") == plan["assistant_id"],
        "Conversation is not bound to the expected private assistant",
    )
    check(
        conversation.get("permission_mode") == "manual",
        "Conversation is not in manual permission mode; refusing to treat the run as manual",
    )
    check(
        conversation.get("auto_model_routing") is False,
        "Conversation has automatic model routing enabled",
    )
    state["conversation"] = {
        "id": conversation_id,
        "assistant_id": conversation.get("assistant_id"),
        "permission_mode": conversation.get("permission_mode"),
        "auto_model_routing": conversation.get("auto_model_routing"),
        "model_id": conversation.get("model_id"),
        "reasoning_level": conversation.get("reasoning_level"),
    }

    run, stop = _poll_run(
        client, prefix=prefix, run_id=run_id, conversation_id=conversation_id,
        model_id=model_id, reasoning_level=reasoning_level,
        seconds=poll_seconds, interval=poll_interval,
    )
    status = _stop_status(run, stop)

    trace = _read_trace(client, prefix, run_id)
    evidence = evidence_from_trace(
        trace, run_id=run_id, conversation_id=conversation_id
    )
    answers = _answer_evidence(
        trace, conversation_id, run_id, expected_question=expected_question
    )
    evidence.update(answers)
    state["request"] = {"question_sha256": answers["question"]["sha256"],
                        "question_characters": answers["question"]["characters"],
                        "exact_match_verified": answers["question"]["exact_match_verified"]}

    state["run"] = {
        "id": run_id,
        "status": run.get("status"),
        "conversation_id": run.get("conversation_id"),
        "model_id": run.get("model_id"),
        "reasoning_level": run.get("reasoning_level"),
        "pending_approval_count": len(run.get("approvals") or []),
    }
    state["evidence"] = evidence
    next_step = NEXT_STEP.get(
        stop,
        "Read-only evidence recorded. No run was created, retried or mutated; "
        "customer scope and parity remain unasserted."
        if status in TERMINAL
        else "Read-only observation finished.",
    )
    report = _finish_report(
        state,
        status=status,
        next_step=next_step,
        evidence=evidence,
        run_ownership="verified",
        manual_at_run_time="not_exposed_by_api",
    )
    if receipt is not None:
        _record(receipt, report)
    return report


# ---------------------------------------------------------------------------
# CLI (owner sign-in only in a trusted interactive terminal)
# ---------------------------------------------------------------------------

def _load_question(args, *, required):
    if args.question is not None and args.question_file is not None:
        raise VerificationError("Choose either --question or --question-file, not both")
    if args.question_file is not None:
        path = Path(args.question_file)
        check(path.is_file(), "Question file does not exist")
        text = path.read_text(encoding="utf-8")
        # A single editor-added trailing newline is not part of the question.
        if text.endswith("\r\n"):
            text = text[:-2]
        elif text.endswith("\n"):
            text = text[:-1]
    elif args.question is not None:
        text = args.question
    elif required:
        raise VerificationError("An exact question is required for a new run")
    else:
        return None
    check(text.strip() and len(text) <= MAX_QUESTION_CHARACTERS,
          "Question is empty or exceeds the service limit")
    return text


def _confirm_interactively(question, model_id, reasoning_level):
    check(sys.stdin.isatty(), "Interactive terminal required for operator confirmation")
    print(
        "About to submit exactly one manual run: "
        f"model={model_id}, reasoning={reasoning_level}, "
        f"question_characters={len(question)}, "
        f"question_sha256={hashlib.sha256(question.encode('utf-8')).hexdigest()}."
    )
    answer = input("Type CONFIRM to submit exactly one run: ")
    check(answer == "CONFIRM", "Operator confirmation not given")


def _valid_base_url(value):
    parsed = urlsplit(value)
    check(
        parsed.scheme == "https"
        and bool(parsed.hostname)
        and not parsed.username
        and not parsed.password
        and not parsed.query
        and not parsed.fragment,
        "Use the intended HTTPS workbench URL",
    )


def _dispatch(client, plan, args):
    prefix = "/api/v1"
    if args.config_only:
        report = verify_config(client, plan, prefix=prefix)
        if args.receipt is not None:
            receipt = ScopedReceipt(args.receipt)
            state = _base_state("config_only")
            state.update(report)
            _record(receipt, state)
        return report
    if args.run_id or args.conversation_id:
        check(args.run_id and args.conversation_id,
              "Existing-run mode requires both --run-id and --conversation-id")
        check(not args.start, "--start is not allowed with --run-id")
        return verify_existing_run(
            client, plan,
            conversation_id=args.conversation_id,
            run_id=args.run_id,
            expected_question=_load_question(args, required=False),
            model_id=args.model_id,
            reasoning_level=args.reasoning_level,
            receipt_path=args.receipt,
            prefix=prefix,
            poll_seconds=args.poll_seconds,
        )
    check(args.start and args.confirm,
          "New run requires --start and --confirm; nothing was submitted")
    check(args.receipt, "New run requires --receipt to record identifiers immediately")
    check(args.model_id and args.reasoning_level,
          "New run requires explicit --model-id and --reasoning-level")
    question = _load_question(args, required=True)
    _confirm_interactively(question, args.model_id, args.reasoning_level)
    return verify_new_run(
        client, plan,
        question=question,
        model_id=args.model_id,
        reasoning_level=args.reasoning_level,
        receipt_path=args.receipt,
        start=True,
        operator_confirmed=True,
        prefix=prefix,
        poll_seconds=args.poll_seconds,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--base-url", default="https://flintw.com/project/kaiwu")
    parser.add_argument("--config-only", action="store_true",
                        help="Read-only verification; never create a run")
    parser.add_argument("--start", action="store_true",
                        help="Explicitly authorize exactly one new run")
    parser.add_argument("--confirm", action="store_true",
                        help="Second explicit operator confirmation for a new run")
    parser.add_argument("--question", help="Exact question text for one new run")
    parser.add_argument("--question-file", help="File containing the exact question")
    parser.add_argument("--run-id", help="Existing run id to read only")
    parser.add_argument("--conversation-id", help="Expected conversation for --run-id")
    parser.add_argument("--model-id")
    parser.add_argument("--reasoning-level")
    parser.add_argument("--poll-seconds", type=int, default=180,
                        help="Bounded read window in seconds (0..600)")
    parser.add_argument("--receipt", type=Path,
                        help="Create a non-secret scoped receipt at this new path")
    args = parser.parse_args()
    try:
        check(0 <= args.poll_seconds <= 600,
              "Poll window must be 0..600 seconds")
        check(not (args.config_only and (args.run_id or args.conversation_id or args.start)),
              "--config-only cannot be combined with --run-id/--conversation-id/--start")
        check(not (args.start and (args.run_id or args.conversation_id)),
              "--start cannot be combined with an existing --run-id")
        _valid_base_url(args.base_url)
        plan = load_plan(args.manifest)
        check(sys.stdin.isatty(), "Interactive terminal required for owner sign-in")
        if args.receipt is not None:
            check(not args.receipt.exists(),
                  "Receipt already exists; inspect instead of overwriting")
        print(f"Sign in to {args.base_url} as {plan['username']}.")
        password = getpass.getpass("Member password (not stored): ")
        with httpx.Client(
            base_url=args.base_url.rstrip("/") + "/",
            timeout=15,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            try:
                request(client, "POST", "api/v1/auth/login",
                        payload={"username": plan["username"], "password": password})
            finally:
                del password
            try:
                report = _dispatch(client, plan, args)
                output = json.dumps(report, ensure_ascii=False, indent=2)
                print(output)
            finally:
                # Revoke only this newly created API session.
                try:
                    request(client, "POST", "api/v1/auth/logout")
                except MigrationError:
                    print("Warning: API session logout not confirmed", file=sys.stderr)
    except (VerificationError, MigrationError, ValueError, OSError, KeyError, TypeError) as exc:
        print(str(exc) if isinstance(exc, (VerificationError, MigrationError))
              else "Invalid manifest or local input", file=sys.stderr)
        return 1
    except Exception:
        # Never dump a transport payload or credential on an unexpected path.
        print("Verification failed; details withheld", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
