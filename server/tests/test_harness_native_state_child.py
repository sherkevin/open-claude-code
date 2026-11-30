"""Product-path, no-model regression for the read-only native state RPCs.

This starts the *actual product dsh profile and child*: ``write_profile``
generates the locked composition, ``write_launcher`` performs the isolated
``execve``, and the official Python SDK starts and initializes the real pinned
Harness.  One balanced, persisted session is seeded directly through the
official JSONL layout, then restored with ``session/resume`` -- the product's
own reconnect path -- without sending a prompt.

The only HTTP endpoint is a loopback recorder; it must receive zero requests.
No tool, job producer, PTY backend, shell or second session is started.  After
the child is initialized but before the Agent exists, both state RPCs must
reject; after the model-free resume, both must return an available, empty,
live-only snapshot accepted by the real Pydantic receipt contract.

Run with the pinned checkout and a data3 temporary root::

    cd server
    TMPDIR=/media/data3/dengkw/acceptance/.../pytest \
    HARNESS_TEST_NODE=/media/data3/dengkw/projects/open-claude-code/.runtime/harness-toolchain/node-v24.9.0-linux-x64/bin/node \
    HARNESS_TEST_SOURCE=/media/data3/dengkw/projects/open-claude-code/.runtime/third_party/deepseek-harness \
    python -m pytest tests/test_harness_native_state_child.py -q

A present pinned checkout with a missing/broken Node, tsx, CLI or Python SDK
fails closed; it never silently skips.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from pydantic import BaseModel, ConfigDict, Field

from app.harness_native_state import JobsStateReceipt, TerminalStateReceipt, state_from_receipts
from app.harness_runtime import official_client, write_launcher
from harness.profile import write_profile

REPOSITORY = Path(__file__).resolve().parents[2]
PIN = "fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159"
SESSION_ID = "workspace-native-state-1"
SAFE_SEGMENT = re.compile(r"[A-Za-z0-9._-]")


def _pinned_source() -> Path:
    configured = os.getenv("HARNESS_TEST_SOURCE")
    source = Path(
        configured or str(REPOSITORY / ".runtime/third_party/deepseek-harness")
    ).resolve()
    if not source.is_dir():
        if configured:
            pytest.fail(f"HARNESS_TEST_SOURCE is not a directory: {source}")
        pytest.skip("pinned Harness source is not present in this checkout")
    required = (
        source / "packages/jobs/jobs-local/src/index.ts",
        source / "packages/terminal/terminal/src/index.ts",
        source / "apps/cli/src/bin.ts",
        source / "python/sdk/src/deepseek_harness/client.py",
    )
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        pytest.fail("Pinned Harness source is incomplete; missing: " + ", ".join(missing))
    return source


def _pinned_node(source: Path) -> Path:
    configured = os.getenv("HARNESS_TEST_NODE")
    if configured:
        # An explicit controller path must be the one actually used; falling
        # back would hide a missing or stale toolchain.
        node = Path(configured)
    else:
        node = REPOSITORY / ".runtime/harness-toolchain/node-v24.9.0-linux-x64/bin/node"
        if not node.is_file():
            sibling = source.parents[1] / "harness-toolchain/node-v24.9.0-linux-x64/bin/node"
            if sibling.is_file():
                node = sibling
    missing = [
        str(path) for path in (
            node,
            source / "node_modules/tsx/dist/esm/index.mjs",
            source / "tsconfig.json",
        ) if not path.exists()
    ]
    if missing:
        pytest.fail("Pinned Harness runtime is incomplete; missing: " + ", ".join(missing))
    return node.resolve()


def _escape_code_unit(value: str) -> str:
    return "~" + format(ord(value), "04X")


def _encode_segment(raw: str) -> str:
    """Mirror the pinned backend's injective single-path-segment encoding."""
    if not raw:
        raise ValueError("empty session id")
    if raw == ".":
        return "~002E"
    if raw == "..":
        return "~002E~002E"
    return "".join(
        value if value != "~" and SAFE_SEGMENT.fullmatch(value) else _escape_code_unit(value)
        for value in raw
    )


def _project_key(cwd: str) -> str:
    """Mirror the pinned backend's human-navigable project directory key."""
    readable: list[str] = []
    separator_run = False
    for value in cwd:
        if value in "/\\:":
            if not separator_run:
                readable.append("-")
            separator_run = True
        elif value != "~" and SAFE_SEGMENT.fullmatch(value):
            readable.append(value)
            separator_run = False
        else:
            readable.append(_escape_code_unit(value))
            separator_run = False
    slug = "".join(readable).lstrip("-") or "root"
    return f"--{slug[:251]}--"


def _seed_balanced_session(sessions_root: Path, session_id: str, cwd: Path) -> Path:
    """Write the smallest resumable official JSONL session without a model call.

    The pinned persistence tests use one completed turn (start + end) as the
    smallest loadable history; an empty header-only artifact is deliberately
    not resumable.
    """
    log = (sessions_root / _project_key(str(cwd)) / _encode_segment(session_id)
           / "session.v4.jsonl")
    log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    records = [
        {
            "type": "session", "version": 4, "id": session_id, "createdAt": 1,
            "cwd": str(cwd), "isSeeded": False, "delegationDepth": 0,
        },
        {"type": "turn/start", "seq": 0, "time": 1, "data": {"turn": 1}},
        {
            "type": "turn/end", "seq": 1, "time": 2,
            "data": {"turn": 1, "reason": {"kind": "completed"}},
        },
    ]
    log.write_text(
        "\n".join(json.dumps(value, separators=(",", ":"), ensure_ascii=False)
                  for value in records) + "\n",
        encoding="utf-8",
    )
    return log


class Inspection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_: str = Field(alias="schema")
    sourceCommit: str
    sessionId: str
    tools: list[str]
    maxSteps: int
    initialized: bool


def _assert_rpc_rejected(client, method: str, params, fragment: str, model) -> None:
    from deepseek_harness.errors import JsonRpcError
    with pytest.raises(JsonRpcError) as error:
        client.request(method, params, response_model=model)
    assert fragment in error.value.message


@pytest.fixture
def isolated_root():
    """Keep every artifact under the data3 worktree and remove it afterwards."""
    base = REPOSITORY / ".runtime/tmp"
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix="native-state-child-", dir=base) as path:
        yield Path(path)


def test_product_profile_defaults_keep_native_state_off(isolated_root):
    source = _pinned_source()
    workspace = isolated_root / "default-workspace"
    private = isolated_root / "default-private"
    workspace.mkdir()
    result = write_profile(
        profile_root=private, source_dir=source, cwd=workspace,
        session_id="default-workspace-session", system_prompt="literal fixture",
        provider={"baseURL": "http://127.0.0.1:9/v1", "model": "fixture",
                  "apiKeyEnv": "WORKSPACE_MODEL_API_KEY", "reasoningEffort": "off"},
        tools=[], max_steps=1,
    )
    entries = json.loads(
        (Path(result["profile_dir"]) / "cordis.patch.yml").read_text(encoding="utf-8")
    )[0]["insert"]
    identifiers = [entry["id"] for entry in entries]
    assert "jobs-local" not in identifiers
    assert "terminal" not in identifiers
    host = next(entry for entry in entries if entry["id"] == "workspace-host")["config"]
    assert "jobsState" not in host and "terminalState" not in host
    # Enabling either switch must not add any producer/PTY/shell capability.
    assert not any(name in identifiers for name in (
        "terminal-bash", "subprocess", "tool-terminal", "tool-jobs", "sandbox"))


def test_actual_product_child_serves_read_only_state_after_model_free_resume(
        isolated_root, monkeypatch):
    source = _pinned_source()
    node = _pinned_node(source)

    # No ambient provider credential may be read by this test process.
    for name in tuple(os.environ):
        if name.startswith(("ANTHROPIC_", "OPENAI_", "TOKENHUB_")) or name in {
            "DEEPSEEK_API_KEY", "WORKSPACE_MODEL_API_KEY",
        }:
            monkeypatch.delenv(name, raising=False)

    received: list[tuple[str, str]] = []

    class Recorder(BaseHTTPRequestHandler):
        def _record(self):
            received.append((self.command, self.path))
            self.send_response(503)
            self.end_headers()

        do_GET = _record
        do_POST = _record

        def log_message(self, *_args):
            pass

    endpoint = ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
    thread = threading.Thread(target=endpoint.serve_forever, daemon=True)
    thread.start()
    client = None
    process = None
    try:
        workspace = isolated_root / "workspace"
        private = isolated_root / "private"
        workspace.mkdir()
        private.mkdir()
        sessions = private / "sessions"
        seeded = _seed_balanced_session(sessions, SESSION_ID, workspace)

        result = write_profile(
            profile_root=private, source_dir=source, cwd=workspace,
            session_id=SESSION_ID, system_prompt="literal fixture",
            provider={
                "baseURL": f"http://127.0.0.1:{endpoint.server_port}/v1",
                "model": "fixture", "apiKeyEnv": "WORKSPACE_MODEL_API_KEY",
                "reasoningEffort": "off",
            },
            tools=[], max_steps=1, jobs_state=True, terminal_state=True,
        )
        entries = json.loads(
            (Path(result["profile_dir"]) / "cordis.patch.yml").read_text(encoding="utf-8")
        )[0]["insert"]
        identifiers = [entry["id"] for entry in entries]
        # The read-only registries mount before sdk-app-startup creates/resumes
        # the Agent; no producer, PTY, shell or tool package is inserted.
        assert identifiers.index("jobs-local") < identifiers.index("sdk-app-startup")
        assert identifiers.index("terminal") < identifiers.index("sdk-app-startup")
        assert not any(name in identifiers for name in (
            "terminal-bash", "subprocess", "tool-terminal", "tool-jobs", "sandbox"))
        host = next(entry for entry in entries if entry["id"] == "workspace-host")["config"]
        assert host["jobsState"] is True and host["terminalState"] is True

        launcher = write_launcher(private, node, source, workspace)
        Client, Config = official_client(source)
        client = Client(Config(
            dsh_bin=str(launcher), profile=result["profile"], dsh_home=str(private),
            cwd=str(workspace), env={"WORKSPACE_MODEL_API_KEY": "synthetic-loopback-only"},
            initialize_timeout_seconds=60, request_timeout_seconds=20,
            shutdown_timeout_seconds=5,
        ))
        client.start()
        process = client._proc
        assert process is not None
        client.initialize(
            cwd=str(workspace), provider="deepseek-official", model="fixture",
            reasoning_effort="off", approval_requests=True,
        )
        inspection = client.request(
            "workspace/inspect", {}, response_model=Inspection, timeout_seconds=10)
        assert inspection.schema_ == "workspace-profile/v1"
        assert inspection.sourceCommit == PIN
        assert inspection.sessionId == SESSION_ID
        assert inspection.tools == [] and inspection.maxSteps == 1
        assert inspection.initialized is True

        # initialize alone must not create or touch a session artifact.
        assert sorted(sessions.glob("*/*/session.v*.jsonl")) == [seeded]

        # initialize alone does not create an Agent.  Both state RPCs must fail
        # until the product's own model-free reconnect path has restored one.
        _assert_rpc_rejected(
            client, "workspace/jobs-state", {"sessionId": SESSION_ID},
            "Jobs session unavailable", JobsStateReceipt)
        _assert_rpc_rejected(
            client, "workspace/terminal-state", {"sessionId": SESSION_ID},
            "Terminal session unavailable", TerminalStateReceipt)

        client.resume_session(SESSION_ID)

        jobs = client.request(
            "workspace/jobs-state", {"sessionId": SESSION_ID},
            response_model=JobsStateReceipt, timeout_seconds=10)
        terminals = client.request(
            "workspace/terminal-state", {"sessionId": SESSION_ID},
            response_model=TerminalStateReceipt, timeout_seconds=10)
        assert jobs.available is True and jobs.jobs == []
        assert terminals.available is True and terminals.terminals == []
        state = state_from_receipts(
            jobs, terminals, session_id=SESSION_ID,
            now_ms=int(time.time() * 1000))
        assert state.session_id == SESSION_ID
        assert state.live_jobs == 0 and state.live_terminals == 0
        assert state.jobs == () and state.terminals == ()

        # Foreign/extra-session reads never fall through to the live Agent.
        for method, fragment, model in (
            ("workspace/jobs-state", "Unauthorized jobs request", JobsStateReceipt),
            ("workspace/terminal-state", "Unauthorized terminal request", TerminalStateReceipt),
        ):
            for params in (
                {"sessionId": "foreign-session"},
                {"sessionId": SESSION_ID, "extra": True},
                {"sessionId": SESSION_ID, "sessionId2": SESSION_ID},
            ):
                _assert_rpc_rejected(client, method, params, fragment, model)

        # The isolated home contains exactly the one seeded session; no prompt,
        # job, PTY, shell or tool execution created another one.
        logs = sorted(sessions.glob("*/*/session.v*.jsonl"))
        assert logs == [seeded]
    finally:
        if client is not None:
            client.close()
        endpoint.shutdown()
        endpoint.server_close()
        thread.join(timeout=2)

    assert process is not None and process.poll() == 0
    assert received == []
    assert sorted(sessions.glob("*/*/session.v*.jsonl")) == [seeded]
