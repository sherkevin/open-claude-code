"""Read-only native Jobs/Terminal state regression for the product workspace plugin.

The integration cases write the real product profile through ``write_profile``,
extract the generated ``workspace-host`` config, and run the actual
``server/harness/workspace_plugin.ts`` with that exact config.  The focused
cases substitute only the memory transport and the two official registry
interfaces (``ctx.jobs.list(caller)`` / ``ctx.terminals.list(owner)``); no
Harness child, model request, provider, job producer, PTY backend, shell or
sandbox is started.  The Node output is then accepted by the real Pydantic
receipt contract in ``app/harness_native_state.py``.

``test_actual_pinned_registries_are_empty_and_bound_by_service_id`` mounts the
real pinned Cordis ``jobs-local`` and ``terminal`` modules through absolute
source URLs and the isolated tsx toolchain, then reads them through the actual
projection functions and the generated product config.  It is required when
the pinned checkout is present; an import or mount failure fails the test.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from app.harness_native_state import (
    JobsStateReceipt,
    LeaseStateError,
    TerminalStateReceipt,
    state_from_receipts,
)
from harness.profile import KERNEL_MODULES, write_profile
from test_harness_profile import plugin_runner  # noqa: F401 - imported pytest fixture

REPOSITORY = Path(__file__).resolve().parents[2]
PINNED_SOURCE = Path(os.getenv("HARNESS_TEST_SOURCE", str(REPOSITORY / ".runtime/third_party/deepseek-harness")))


# ---------------------------------------------------------------------------
# Focused plugin guards through the existing memory transport.
# ---------------------------------------------------------------------------

def test_native_state_rpcs_are_default_disabled(plugin_runner):
    plugin_runner("""
for (const method of ['workspace/jobs-state','workspace/terminal-state']) {
  await assert.rejects(transport.handle(method,{sessionId:'only-session'}),
    /Unauthorized (jobs|terminal) request/)
}
assert.equal(transport.requests.length,0)
""")


def test_native_state_rpcs_are_unavailable_before_initialize(plugin_runner):
    plugin_runner("""
await apply(ctx,config)
for (const method of ['workspace/jobs-state','workspace/terminal-state']) {
  await assert.rejects(transport.handle(method,{sessionId:'only-session'}),
    /Unauthorized (jobs|terminal) request/)
}
assert.equal(transport.requests.length,0)
""", configure="config.jobsState=true\nconfig.terminalState=true\n", start=False)


def test_enabled_without_mounted_services_is_unavailable_not_empty_truth(plugin_runner):
    plugin_runner("""
for (const [method, schema, listName] of [
  ['workspace/jobs-state','workspace-jobs-state/v1','jobs'],
  ['workspace/terminal-state','workspace-terminal-state/v1','terminals'],
]) {
  const value = await transport.handle(method,{sessionId:'only-session'})
  assert.equal(value.schema, schema)
  assert.equal(value.sourceCommit, 'fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159')
  assert.equal(value.sessionId, 'only-session')
  assert.equal(value.liveOnly, true)
  assert.equal(Number.isSafeInteger(value.observedAt), true)
  assert.equal(value.available, false)
  assert.deepEqual(value[listName], [])
}
assert.equal(transport.requests.length,0)
""", configure="config.jobsState=true\nconfig.terminalState=true\n")


def test_mounted_service_without_list_is_rejected_not_reported_empty(plugin_runner):
    plugin_runner("""
ctx.jobs = {}
ctx.terminals = {}
await assert.rejects(transport.handle('workspace/jobs-state',{sessionId:'only-session'}),
  /Jobs state unavailable/)
await assert.rejects(transport.handle('workspace/terminal-state',{sessionId:'only-session'}),
  /Terminal state unavailable/)
assert.equal(transport.requests.length,0)
""", configure="config.jobsState=true\nconfig.terminalState=true\n")


def test_native_state_projections_are_bounded(plugin_runner):
    plugin_runner("""
const view = {id:'bash-0123456789abcdef', kind:'bash', label:'synthetic',
  owner:'only-session', status:'running', startedAt:1700000000000, output:{total:1,earliest:0}}
ctx.jobs = { list: () => Array.from({length:201}, () => view) }
await assert.rejects(transport.handle('workspace/jobs-state',{sessionId:'only-session'}),
  /Invalid jobs projection/)
ctx.jobs = { list: () => Array.from({length:200}, () => ({...view, label:'x'.repeat(4096)})) }
await assert.rejects(transport.handle('workspace/jobs-state',{sessionId:'only-session'}),
  /Jobs projection exceeds host limit/)
ctx.terminals = { list: () => Array.from({length:201}, () => ({
  sessionId:'pty-1', type:'shell', status:{kind:'running'},
})) }
await assert.rejects(transport.handle('workspace/terminal-state',{sessionId:'only-session'}),
  /Invalid terminal projection/)
assert.equal(transport.requests.length,0)
""", configure="config.jobsState=true\nconfig.terminalState=true\n")


def test_native_state_rpcs_reject_wrong_session_and_extra_params(plugin_runner):
    plugin_runner("""
const calls = {jobs:0, terminals:0}
ctx.jobs = { list(){ calls.jobs += 1; return [] } }
ctx.terminals = { list(){ calls.terminals += 1; return [] } }
for (const params of [null, [], {}, {sessionId:'foreign'}, {sessionId:'only-session',extra:true}, {action:'get'}]) {
  await assert.rejects(transport.handle('workspace/jobs-state',params), /Unauthorized jobs request/)
  await assert.rejects(transport.handle('workspace/terminal-state',params), /Unauthorized terminal request/)
}
assert.deepEqual(calls,{jobs:0,terminals:0})
assert.equal(transport.requests.length,0)
""", configure="config.jobsState=true\nconfig.terminalState=true\n")


def test_optional_cordis_reflect_lookup_avoids_a_hard_inject(plugin_runner):
    plugin_runner("""
const jobs = await transport.handle('workspace/jobs-state',{sessionId:'only-session'})
assert.equal(jobs.available,true)
assert.deepEqual(jobs.jobs,[])
const terminals = await transport.handle('workspace/terminal-state',{sessionId:'only-session'})
assert.equal(terminals.available,true)
assert.deepEqual(terminals.terminals,[])
""", configure="""
ctx.reflect = { get: name => name === 'jobs' ? { list: () => [] }
  : name === 'terminals' ? { list: () => [] } : undefined }
config.jobsState = true
config.terminalState = true
""")


JOBS_VIEW = """
const calls = {list:0, read:0, readAt:0, kill:0, wait:0, remove:0, start:0, attach:0}
const forbid = name => () => assert.fail(name + ' must not be called')
const view = {
  id:'bash-0123456789abcdef', kind:'bash', label:'synthetic label', owner:'only-session',
  status:'running', progress:'2/3', detail:undefined, startedAt:1700000000000,
  output:{total:12, earliest:0, spillPaths:['/private/spill.log']},
  result:'private result', outputLimitBytes:1000, toolCall:{callId:'private-call'},
}
ctx.jobs = {
  list(caller) { calls.list += 1; assert.equal(caller,'only-session'); return [view] },
  start:forbid('start'), read:forbid('read'), readAt:forbid('readAt'), kill:forbid('kill'),
  wait:forbid('wait'), remove:forbid('remove'), attachController:forbid('attach'),
}
"""


def test_jobs_projection_is_session_owned_status_only(plugin_runner):
    plugin_runner("""
const value = await transport.handle('workspace/jobs-state',{sessionId:'only-session'})
assert.equal(value.available,true)
assert.deepEqual(value.jobs,[{
  id:'bash-0123456789abcdef', kind:'bash', label:'synthetic label', status:'running',
  progress:'2/3', startedAt:1700000000000, output:{total:12,earliest:0},
}])
assert.deepEqual(calls,{list:1,read:0,readAt:0,kill:0,wait:0,remove:0,start:0,attach:0})
const encoded = JSON.stringify(value)
for (const absent of ['/private/spill.log','private result','private-call','spillPaths','outputLimitBytes']) {
  assert.equal(encoded.includes(absent),false)
}
assert.equal(transport.requests.length,0)
""", configure=JOBS_VIEW + "\nconfig.jobsState=true\n")


def test_settled_job_keeps_only_terminal_status_and_no_output(plugin_runner):
    plugin_runner("""
const value = await transport.handle('workspace/jobs-state',{sessionId:'only-session'})
assert.deepEqual(value.jobs,[{
  id:'bash-0123456789abcdef', kind:'bash', label:'synthetic label', status:'completed',
  detail:'exit code: 0', startedAt:1700000000000, finishedAt:1700000000500,
  output:{total:99,earliest:16},
}])
""", configure=JOBS_VIEW + """
view.status='completed'
view.progress=undefined
view.detail='exit code: 0'
view.finishedAt=1700000000500
view.output={total:99,earliest:16,spillPaths:['/private/spill.log']}
config.jobsState=true
""")


@pytest.mark.parametrize("mutation", [
    "view.owner='foreign-session'",
    "delete view.owner",
    "delete view.status",
    "view.status='paused'",
    "view.startedAt=-1",
    "view.startedAt=true",
    "view.finishedAt=1699999999999",
    "view.status='completed'",
    "view.finishedAt=1700000000500",
    "view.progress='x'.repeat(1025)",
    "view.label=''",
    "view.id='bad id'",
    "view.output={total:1,earliest:2}",
    "view.output={total:-1,earliest:0}",
    "view.output={total:1.5,earliest:0}",
])
def test_jobs_projection_rejects_foreign_incomplete_or_mixed_evidence(plugin_runner, mutation):
    plugin_runner("""
await assert.rejects(transport.handle('workspace/jobs-state',{sessionId:'only-session'}),
  /Invalid jobs projection/)
""", configure=JOBS_VIEW + "\n" + mutation + "\nconfig.jobsState=true\n")


TERMINALS_VIEW = """
const calls = {list:0, spawn:0, startSend:0, read:0, signal:0, kill:0}
const forbid = name => () => assert.fail(name + ' must not be called')
ctx.terminals = {
  list(owner) { calls.list += 1; assert.equal(owner,agent); return [
    {sessionId:'pty-1', name:'main', type:'shell', pid:1234, status:{kind:'running'}},
    {sessionId:'pty-2', type:'shell', status:{kind:'exited', exitCode:0, signal:null}},
  ]},
  spawn:forbid('spawn'), startSend:forbid('startSend'), read:forbid('read'),
  signal:forbid('signal'), kill:forbid('kill'),
}
"""


def test_terminal_projection_requires_exact_agent_and_status_only(plugin_runner):
    plugin_runner("""
const value = await transport.handle('workspace/terminal-state',{sessionId:'only-session'})
assert.equal(value.available,true)
assert.deepEqual(value.terminals,[
  {sessionId:'pty-1',name:'main',type:'shell',status:{kind:'running'}},
  {sessionId:'pty-2',type:'shell',status:{kind:'exited',exitCode:0,signal:null}},
])
assert.deepEqual(calls,{list:1,spawn:0,startSend:0,read:0,signal:0,kill:0})
for (const item of value.terminals) assert.equal('pid' in item,false)
assert.equal(transport.requests.length,0)
""", configure=TERMINALS_VIEW + "\nconfig.terminalState=true\n")


def test_terminal_projection_requires_the_live_session_agent(plugin_runner):
    plugin_runner("""
agent.session.id = 'foreign'
await assert.rejects(transport.handle('workspace/terminal-state',{sessionId:'only-session'}),
  /Terminal session unavailable/)
ctx.agents.get = () => undefined
await assert.rejects(transport.handle('workspace/terminal-state',{sessionId:'only-session'}),
  /Terminal session unavailable/)
assert.equal(calls.list,0)
""", configure=TERMINALS_VIEW + "\nconfig.terminalState=true\n")


@pytest.mark.parametrize("mutation", [
    "delete view.status",
    "view.status={kind:'paused'}",
    "view.status={kind:'running',pid:7}",
    "view.sessionId='session-1'",
    "view.sessionId='pty-0'",
    "view.type=''",
    "view.name='x'.repeat(257)",
    "view.status={kind:'exited',exitCode:-1,signal:null}",
    "view.status={kind:'exited',exitCode:256,signal:null}",
    "view.status={kind:'exited',exitCode:0,signal:7}",
    "view.status={kind:'exited'}",
])
def test_terminal_projection_rejects_incomplete_or_mixed_evidence(plugin_runner, mutation):
    plugin_runner("""
await assert.rejects(transport.handle('workspace/terminal-state',{sessionId:'only-session'}),
  /Invalid terminal projection/)
""", configure=TERMINALS_VIEW + """
const view = {sessionId:'pty-3', type:'shell', status:{kind:'running'}}
ctx.terminals.list = () => [view]
""" + mutation + "\nconfig.terminalState=true\n")


@pytest.mark.parametrize("flag,value", [
    ("jobsState", "true"), ("jobsState", 1), ("jobsState", None),
    ("terminalState", "yes"), ("terminalState", 0), ("terminalState", None),
])
def test_native_state_switches_are_strict_booleans(plugin_runner, flag, value):
    plugin_runner("await assert.rejects(apply(ctx, config), /Invalid locked workspace profile/)",
                  configure=f"config.{flag}={json.dumps(value)}\n", start=False)


# ---------------------------------------------------------------------------
# Receipt contract: no Node, no pinned source, no model.
# ---------------------------------------------------------------------------

def _jobs_receipt(**overrides) -> dict:
    value = {
        "schema": "workspace-jobs-state/v1",
        "sourceCommit": "fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159",
        "sessionId": "only-session", "liveOnly": True, "observedAt": 1_700_000_000_000,
        "available": True, "jobs": [],
    }
    value.update(overrides)
    return value


def _terminals_receipt(**overrides) -> dict:
    value = {
        "schema": "workspace-terminal-state/v1",
        "sourceCommit": "fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159",
        "sessionId": "only-session", "liveOnly": True, "observedAt": 1_700_000_000_000,
        "available": True, "terminals": [],
    }
    value.update(overrides)
    return value


def _validated(jobs: dict | None = None, terminals: dict | None = None, *, now_ms: int = 1_700_000_000_000):
    return state_from_receipts(
        JobsStateReceipt.model_validate(jobs or _jobs_receipt()),
        TerminalStateReceipt.model_validate(terminals or _terminals_receipt()),
        session_id="only-session", now_ms=now_ms)


def test_receipt_contract_accepts_one_owned_live_snapshot():
    job = {
        "id": "bash-0123456789abcdef", "kind": "bash", "label": "synthetic",
        "status": "running", "progress": "2/3", "startedAt": 1_699_999_999_000,
        "output": {"total": 12, "earliest": 0},
    }
    terminal = {"sessionId": "pty-1", "name": "main", "type": "shell",
                "status": {"kind": "running"}}
    state = _validated(_jobs_receipt(jobs=[job]),
                       _terminals_receipt(terminals=[terminal]))
    assert state.session_id == "only-session"
    assert state.live_jobs == 1 and state.live_terminals == 1
    assert state.jobs[0].owner == state.terminals[0].owner == "only-session"
    assert state.observed_at == 1_700_000_000_000


def test_receipt_contract_rejects_foreign_stale_and_unavailable_states():
    with pytest.raises(LeaseStateError, match="another session"):
        _validated(_jobs_receipt(sessionId="foreign-session"))
    with pytest.raises(LeaseStateError, match="stale"):
        _validated(now_ms=1_700_000_000_000 + 30_001)
    with pytest.raises(LeaseStateError, match="unavailable"):
        _validated(_jobs_receipt(available=False))
    with pytest.raises(LeaseStateError, match="unavailable"):
        _validated(terminals=_terminals_receipt(available=False))


@pytest.mark.parametrize("mutate", [
    lambda value: value.update(available=False, jobs=[{
        "id": "bash-0123456789abcdef", "kind": "bash", "label": "synthetic",
        "status": "running", "startedAt": 1_700_000_000_000,
        "output": {"total": 1, "earliest": 0},
    }]),
    lambda value: value.update(sourceCommit="0" * 40),
    lambda value: value.update(liveOnly=False),
    lambda value: value.update(extra="not allowed"),
])
def test_jobs_receipt_contract_rejects_unproven_shapes(mutate):
    value = _jobs_receipt()
    mutate(value)
    with pytest.raises(ValueError):
        JobsStateReceipt.model_validate(value)


# ---------------------------------------------------------------------------
# Product profile -> actual plugin -> Pydantic receipt.  No model, job or PTY.
# ---------------------------------------------------------------------------

def _fake_upstream(source: Path) -> None:
    modules = {
        "packages/sdk/protocol/src/index.ts": """
export class JsonRpcLineTransport {
  constructor() { globalThis.transport = this; this.notifications = []; this.requests = [] }
  onRequest(callback) { this.handle = callback }
  start() {}
  close() {}
  async flush() {}
  notify(method, params) { this.notifications.push({method, params}) }
  request(method, params, signal) {
    this.requests.push({method, params, signal})
    if (!globalThis.blockHost) return Promise.resolve(globalThis.hostResult)
    return new Promise((resolve, reject) => {
      signal.addEventListener('abort', () => reject(signal.reason), {once:true})
    })
  }
}
""",
        "packages/sdk/server/src/server.ts": """
export class HarnessSdkJsonRpcServer {
  async handleRequest(method, params) { return {method} }
  async shutdown() { return {} }
}
""",
        "packages/llm/llm/src/message.ts": """
export function createUserMessage(input) { return {id:'fixture-message', ...input} }
""",
        "packages/core/tools/src/json-schema.ts": """
export function assertObjectJsonSchema(schema) {
  if (schema.type !== 'object') throw new Error('invalid schema')
}
export function validateJsonSchemaValue() { return [] }
""",
    }
    for name, contents in modules.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
    (source / "package.json").write_text('{"type":"module"}')


def _product_profile(tmp_path):
    """Write the product profile and return its exact workspace-host config."""
    source = tmp_path / "source"
    _fake_upstream(source)
    for _, package in KERNEL_MODULES:
        path = source / "packages" / package / "src" / "index.ts"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("// module path fixture; never executed\n")
    for package in ("jobs/jobs-local", "terminal/terminal"):
        path = source / "packages" / package / "src" / "index.ts"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("// module path fixture; never executed\n")
    work = tmp_path / "work"
    work.mkdir()
    session = "harness-session-1"
    result = write_profile(
        profile_root=tmp_path / "private", source_dir=source, cwd=work,
        session_id=session, system_prompt="literal fixture",
        provider={"baseURL": "http://127.0.0.1:9/v1", "model": "fixture",
                  "reasoningEffort": "off"},
        tools=[], max_steps=1, jobs_state=True, terminal_state=True)
    entries = json.loads((Path(result["profile_dir"]) / "cordis.patch.yml").read_text())[0]["insert"]
    host = next(entry for entry in entries if entry["id"] == "workspace-host")["config"]
    # The integration is fixed to the product profile path, not a hand-built config.
    assert host["jobsState"] is True and host["terminalState"] is True
    assert host["sessionId"] == session
    assert str(host["sourceDir"]) == str(source)
    config_file = tmp_path / "host-config.json"
    config_file.write_text(json.dumps(host))
    return source, host, config_file, session


@pytest.fixture
def product_plugin_runner(tmp_path):
    """The actual plugin, driven by the workspace-host config a real profile wrote."""
    node = Path(os.getenv("HARNESS_TEST_NODE", str(
        REPOSITORY / ".runtime/harness-toolchain/node-v24.9.0-linux-x64/bin/node")))
    if not node.is_file():
        pytest.skip("Product plugin checks require the isolated Node 24 executable")
    _source, _host, config_file, session = _product_profile(tmp_path)
    output_file = tmp_path / "native-state.json"

    def run(body, *, configure="", start=True):
        script = tmp_path / "product-plugin-check.mjs"
        setup = """
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { pathToFileURL } from 'node:url'
const { apply } = await import(pathToFileURL(process.argv[2]).href)
const config = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'))
const events = new Map(), handlers = new Map(), tools = [], guards = []
const agent = {session:{id:config.sessionId},status:'idle'}
const ctx = {
  tools: { register: tool => tools.push(tool), definitions: () => tools, guard: guard => guards.push(guard) },
  on: (name, handler) => {
    if (!events.has(name)) events.set(name, handler)
    const list = handlers.get(name) ?? []
    list.push(handler)
    handlers.set(name, list)
  },
  agents: new Map([[config.sessionId, agent]]),
  goals: { get: () => globalThis.goalView, pause: () => undefined, resume: () => undefined },
  effect: callback => callback(), loader: { await: async () => {} },
  root: { fiber: { dispose: async () => {} } },
}
// Cordis exposes optional services through ctx.reflect.get without an inject.
ctx.reflect = { get: name => ctx[name] }
globalThis.hostResult = {content:[{type:'text',text:'authorized result'}]}
globalThis.handlers = handlers
globalThis.output_file = process.argv[4]
"""
        initialize = """
await apply(ctx, config)
await transport.handle('initialize', {
  cwd:config.cwd, provider:'deepseek-official', model:config.model, approvalRequests:true,
})
""" if start else ""
        script.write_text(setup + configure + initialize + body + "\nprocess.stdout.write('PASS\\n')\n")
        completed = subprocess.run(
            [str(node), str(script), str(REPOSITORY / "server/harness/workspace_plugin.ts"),
             str(config_file), str(output_file)],
            cwd=tmp_path, capture_output=True, text=True, timeout=20,
            env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "TMPDIR": str(tmp_path)},
        )
        assert completed.returncode == 0, completed.stdout + completed.stderr
        assert completed.stdout == "PASS\n"
        return completed

    run.session = session
    run.output_file = output_file
    return run


def test_product_profile_plugin_state_is_accepted_by_the_pydantic_contract(product_plugin_runner):
    """Real profile config + real plugin output + real receipt models, no model."""
    product_plugin_runner("""
const now = Date.now()
const job = {
  id:'bash-0123456789abcdef', kind:'bash', label:'synthetic label', owner:config.sessionId,
  status:'running', progress:'2/3', startedAt:now-1000,
  output:{total:12,earliest:0,spillPaths:['/private/spill.log']},
  result:'private result', outputLimitBytes:1000, toolCall:{callId:'private-call'},
}
const terminal = {sessionId:'pty-1', name:'main', type:'shell', pid:1234, status:{kind:'running'}}
const calls = {jobs:0, terminals:0}
ctx.jobs = { list(caller) { calls.jobs += 1; assert.equal(caller, config.sessionId); return [job] } }
ctx.terminals = { list(owner) { calls.terminals += 1; assert.equal(owner, agent); return [terminal] } }
const jobs = await transport.handle('workspace/jobs-state',{sessionId:config.sessionId})
const terminals = await transport.handle('workspace/terminal-state',{sessionId:config.sessionId})
assert.deepEqual(calls,{jobs:1,terminals:1})
assert.deepEqual(jobs.jobs,[{
  id:'bash-0123456789abcdef', kind:'bash', label:'synthetic label', status:'running',
  progress:'2/3', startedAt:now-1000, output:{total:12,earliest:0},
}])
assert.deepEqual(terminals.terminals,[
  {sessionId:'pty-1',name:'main',type:'shell',status:{kind:'running'}},
])
for (const absent of ['/private/spill.log','private result','private-call','spillPaths','pid']) {
  assert.equal(JSON.stringify({jobs,terminals}).includes(absent),false)
}
assert.equal(transport.requests.length,0)
fs.writeFileSync(globalThis.output_file, JSON.stringify({jobs,terminals}))
""")
    receipts = json.loads(product_plugin_runner.output_file.read_text())
    jobs = JobsStateReceipt.model_validate(receipts["jobs"])
    terminals = TerminalStateReceipt.model_validate(receipts["terminals"])
    state = state_from_receipts(
        jobs, terminals, session_id=product_plugin_runner.session,
        now_ms=int(time.time() * 1000))
    assert state.live_jobs == 1
    assert state.live_terminals == 1
    assert all(item.owner == product_plugin_runner.session
               for item in (*state.jobs, *state.terminals))


def test_product_profile_plugin_refuses_disabled_wrong_session_and_foreign_owner(product_plugin_runner):
    product_plugin_runner("""
const now = Date.now()
const base = {id:'bash-0123456789abcdef', kind:'bash', label:'synthetic',
  owner:config.sessionId, status:'running', startedAt:now, output:{total:1,earliest:0}}
let calls = 0
ctx.jobs = { list() { calls += 1; return [base] } }
ctx.terminals = { list() { calls += 1; return [] } }
// Disabled after a service is mounted (default-off is checked separately).
config.jobsState = false
config.terminalState = false
for (const method of ['workspace/jobs-state','workspace/terminal-state']) {
  await assert.rejects(transport.handle(method,{sessionId:config.sessionId}),
    /Unauthorized (jobs|terminal) request/)
}
config.jobsState = true
config.terminalState = true
for (const params of [{sessionId:'foreign'}, {sessionId:config.sessionId,extra:true}, {}, null]) {
  await assert.rejects(transport.handle('workspace/jobs-state',params), /Unauthorized jobs request/)
  await assert.rejects(transport.handle('workspace/terminal-state',params), /Unauthorized terminal request/)
}
// The official list also returns ownerless jobs to every caller; reject the batch.
ctx.jobs = { list() { calls += 1; return [base, {...base, id:'bash-ffffffffffffffff', owner:undefined}] } }
await assert.rejects(transport.handle('workspace/jobs-state',{sessionId:config.sessionId}),
  /Invalid jobs projection/)
// A leaked foreign-owned job is rejected too, never filtered into a false empty.
ctx.jobs = { list() { calls += 1; return [{...base, owner:'foreign-session'}] } }
await assert.rejects(transport.handle('workspace/jobs-state',{sessionId:config.sessionId}),
  /Invalid jobs projection/)
// Terminal reads require the exact live Agent, not just the session id.
const terminalCalls = calls
agent.session.id = 'foreign'
await assert.rejects(transport.handle('workspace/terminal-state',{sessionId:config.sessionId}),
  /Terminal session unavailable/)
assert.equal(calls, terminalCalls)
assert.equal(transport.requests.length,0)
""")


def _native_runtime() -> tuple[Path, Path, Path]:
    """Resolve the pinned source, Node and tsx without turning a broken pin into a skip.

    The controller supplies ``HARNESS_TEST_SOURCE`` and ``HARNESS_TEST_NODE``.
    An explicitly configured missing path is a failure, not a skip, and once a
    pinned checkout is present a missing tsx/tsconfig is a real failure: the
    native registry test is required, not an optional probe.
    """
    configured_source = os.getenv("HARNESS_TEST_SOURCE")
    source = PINNED_SOURCE.resolve()
    if not source.is_dir():
        if configured_source:
            pytest.fail(f"HARNESS_TEST_SOURCE is not a directory: {source}")
        pytest.skip("pinned Harness source is not present in this checkout")
    configured_node = os.getenv("HARNESS_TEST_NODE")
    if configured_node:
        # An explicit controller path must be the one actually used; a silent
        # sibling fallback could hide a missing or stale toolchain.
        node = Path(configured_node)
    else:
        node = REPOSITORY / ".runtime/harness-toolchain/node-v24.9.0-linux-x64/bin/node"
        if not node.is_file():
            # A source checkout supplied by the controller normally sits beside
            # the same isolated toolchain used by scripts/setup_harness_runtime.py.
            sibling = source.parents[1] / "harness-toolchain/node-v24.9.0-linux-x64/bin/node"
            if sibling.is_file():
                node = sibling
    tsx = source / "node_modules/tsx/dist/esm/index.mjs"
    missing = [str(path) for path in (node, tsx, source / "tsconfig.json") if not path.exists()]
    if missing:
        pytest.fail("Pinned Harness toolchain is incomplete; missing: " + ", ".join(missing))
    return source, node.resolve(), tsx.resolve()


def test_actual_pinned_registries_are_empty_and_bound_by_service_id(tmp_path):
    """Mount the pinned jobs-local and terminal services, then read them via the plugin.

    This is the native no-model seam: real Cordis, real official service ids and
    list methods, the real product plugin and its generated profile config.  It
    starts no job, allocates no PTY and sends no model request, so both
    registries are legitimately empty.

    The modules are imported by absolute source URL (the controller's verified
    setup) rather than through package-root aliases; a broken import fails the
    test instead of turning into ``NATIVE_UNAVAILABLE``.
    """
    source, node, tsx = _native_runtime()
    _source, _host, config_file, _session = _product_profile(tmp_path)
    script = tmp_path / "native-registry-check.mts"
    script.write_text("""
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
const source = process.argv[2], pluginPath = process.argv[3], configPath = process.argv[4]
const load = path => import(pathToFileURL(resolve(source, path)).href)
const { Context } = await load('vendor/cordis/src/index.ts')
const { default: LocalJobRegistry } = await load('packages/jobs/jobs-local/src/index.ts')
const { default: TerminalSessionService } = await load('packages/terminal/terminal/src/index.ts')
const { apply, readJobsState, readTerminalState } = await import(pathToFileURL(pluginPath).href)
const config = JSON.parse(fs.readFileSync(configPath, 'utf8'))

// 1. Real Cordis mounts both official services under their exact ids.
const native = new Context()
await native.plugin(LocalJobRegistry, {})
await native.plugin(TerminalSessionService)
const jobsService = native.reflect.get('jobs')
const terminalService = native.reflect.get('terminals')
assert.ok(jobsService && typeof jobsService.list === 'function')
assert.ok(terminalService && typeof terminalService.list === 'function')
assert.deepEqual(jobsService.list(config.sessionId), [])
assert.deepEqual(terminalService.list({session:{id:config.sessionId}}), [])

// 2. The actual projection functions bind to the real registry services and an
//    exact fixture Agent, and reject foreign/disabled/pre-initialize reads.
const fixture = 'fixture-session'
const fixtureConfig = {...config, sessionId:fixture}
const fixtureAgent = {session:{id:fixture}}
const directCtx = {agents:new Map([[fixture, fixtureAgent]]), reflect:native.reflect}
const params = {sessionId:fixture}
const directJobs = readJobsState(directCtx, fixtureConfig, params, true)
const directTerminals = readTerminalState(directCtx, fixtureConfig, params, true)
assert.equal(directJobs.available, true)
assert.equal(directTerminals.available, true)
assert.deepEqual(directJobs.jobs, [])
assert.deepEqual(directTerminals.terminals, [])
assert.throws(() => readJobsState(directCtx, fixtureConfig, {sessionId:'other'}, true))
assert.throws(() => readTerminalState(directCtx, fixtureConfig, params, false))
assert.throws(() => readJobsState(directCtx, {...fixtureConfig, jobsState:false}, params, true))

// 3. The actual plugin RPC path returns the same empty verified state.
const events = new Map(), handlers = new Map(), tools = [], guards = []
const agent = {session:{id:config.sessionId},status:'idle'}
const ctx = {
  tools: { register: tool => tools.push(tool), definitions: () => tools, guard: guard => guards.push(guard) },
  on: (name, handler) => {
    if (!events.has(name)) events.set(name, handler)
    const list = handlers.get(name) ?? []
    list.push(handler)
    handlers.set(name, list)
  },
  agents: new Map([[config.sessionId, agent]]),
  goals: { get: () => globalThis.goalView, pause: () => undefined, resume: () => undefined },
  effect: callback => callback(), loader: { await: async () => {} },
  root: { fiber: { dispose: async () => {} } },
  reflect: { get: name => name === 'jobs' ? jobsService
    : name === 'terminals' ? terminalService : undefined },
}
await apply(ctx, config)
await transport.handle('initialize', {
  cwd:config.cwd, provider:'deepseek-official', model:config.model, approvalRequests:true,
})
const jobs = await transport.handle('workspace/jobs-state',{sessionId:config.sessionId})
const terminals = await transport.handle('workspace/terminal-state',{sessionId:config.sessionId})
assert.equal(jobs.available,true)
assert.equal(terminals.available,true)
assert.deepEqual(jobs.jobs,[])
assert.deepEqual(terminals.terminals,[])
assert.equal(transport.requests.length,0)
process.stdout.write('PASS\\n', () => process.exit(0))
""")
    completed = subprocess.run(
        [str(node), "--import", str(tsx), str(script), str(source),
         str(REPOSITORY / "server/harness/workspace_plugin.ts"), str(config_file)],
        cwd=tmp_path, capture_output=True, text=True, timeout=60,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "TMPDIR": str(tmp_path),
             "TSX_TSCONFIG_PATH": str(source / "tsconfig.json")},
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert completed.stdout == "PASS\n"


def test_projection_fields_match_the_pinned_official_types():
    jobs_view = PINNED_SOURCE / "packages/jobs/jobs/src/view.ts"
    terminal_types = PINNED_SOURCE / "packages/terminal/terminal/src/types.ts"
    jobs_index = PINNED_SOURCE / "packages/jobs/jobs/src/index.ts"
    terminal_index = PINNED_SOURCE / "packages/terminal/terminal/src/index.ts"
    if not all(path.is_file() for path in (jobs_view, terminal_types, jobs_index, terminal_index)):
        pytest.skip("requires the pinned Harness source tree")
    jobs = jobs_view.read_text(encoding="utf-8")
    assert "export type JobStatus = 'running' | 'stopping' | 'completed' | 'killed' | 'failed'" in jobs
    assert "readonly status: JobStatus" in jobs
    assert "readonly startedAt: number" in jobs
    assert "readonly finishedAt?: number" in jobs
    assert "readonly output: { readonly total: number; readonly earliest: number; readonly spillPaths?: readonly string[] }" in jobs
    terminals = terminal_types.read_text(encoding="utf-8")
    assert "export interface TerminalSessionSnapshot" in terminals
    for field in ("sessionId: TerminalSessionIdValue", "name?: string", "type: string",
                  "pid?: number", "status: TerminalSessionStatus"):
        assert field in terminals
    # The service ids and read method shapes this plugin binds to.
    assert "super(ctx, 'jobs')" in jobs_index.read_text(encoding="utf-8")
    assert "super(ctx, 'terminals')" in terminal_index.read_text(encoding="utf-8")
    assert "list(caller?: SessionId): JobView[]" in jobs_index.read_text(encoding="utf-8")
    assert "list(owner: Agent): TerminalSessionSnapshot[]" in terminal_index.read_text(encoding="utf-8")


@pytest.mark.parametrize("receipt_name, schema, items", [
    ("JobsStateReceipt", "workspace-jobs-state/v1", "jobs"),
    ("TerminalStateReceipt", "workspace-terminal-state/v1", "terminals"),
])
def test_host_receipt_requires_explicit_array_and_literal_boolean(receipt_name, schema, items):
    from app import harness_native_state as native
    from pydantic import ValidationError
    receipt = getattr(native, receipt_name)
    value = {"schema": schema, "sourceCommit": native.PINNED_COMMIT,
             "sessionId": "fixture", "liveOnly": True, "observedAt": 123,
             "available": True}
    with pytest.raises(ValidationError):
        receipt.model_validate(value)
    with pytest.raises(ValidationError):
        receipt.model_validate({**value, items: [], "liveOnly": 1})
    assert receipt.model_validate({**value, items: []}).available is True
