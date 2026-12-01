/**
 * P2-003af explicit, test-only background jobs producer.
 *
 * Production ``write_profile`` never mounts this entry.  The Python test wraps
 * ``harness.profile.write_profile`` and appends this plugin to the generated
 * ``cordis.patch.yml`` for exactly one known session, so it is unavailable by
 * default and cannot be reached from a product endpoint.
 *
 * It is not a scheduler: it uses the pinned official ``jobs-local`` registry
 * (``ctx.jobs``) and its real owner-scoped registry.  It starts exactly one
 * bounded native child (the fixed fixture script, with a 32-hex ownership
 * token in argv), never a shell, PTY, tool, model request, HTTP client or
 * arbitrary command.  The child ignores SIGHUP/SIGINT/SIGTERM/SIGPIPE and has
 * a bounded lifetime; the Python test captures its exact ``/proc`` identity and
 * is responsible for the final stop proof.
 *
 * Teardown cancels deliberately settle the registry record without killing the
 * detached OS child.  That is not a producer contract for production: it is
 * the test's controlled falsification of "host exit is child stop" and "an
 * empty live registry proves prior work exited".  The Python test records the
 * still-live incarnation, checks it cannot be confused with the reaped host or
 * an empty list, and then terminates that exact identity.
 */
import { spawn } from 'node:child_process'
import {
  chmodSync, existsSync, mkdirSync, renameSync, statSync, writeFileSync,
} from 'node:fs'
import { basename, isAbsolute, join } from 'node:path'

export const name = 'p2-003af-test-only-jobs-producer'
export const inject = ['jobs', 'agents']

const SESSION = /^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/u
const TOKEN = /^[0-9a-f]{32}$/u
const CHILD_NAME = 'native_jobs_child_fixture.py'
const CONFIG_KEYS = [
  'cancelDelayMs', 'childScript', 'controlDir', 'label', 'lifetimeSeconds',
  'mode', 'python', 'sessionId', 'token',
] as const

interface ProducerConfig {
  readonly cancelDelayMs: number
  readonly childScript: string
  readonly controlDir: string
  readonly label: string
  readonly lifetimeSeconds: number
  readonly mode: 'complete' | 'live'
  readonly python: string
  readonly sessionId: string
  readonly token: string
}

function validate(config: any): ProducerConfig {
  if (config === null || typeof config !== 'object' || Array.isArray(config)
      || Object.keys(config).sort().join(',') !== [...CONFIG_KEYS].sort().join(',')) {
    throw new Error('P2-003af fixture config shape is invalid')
  }
  if (typeof config.sessionId !== 'string' || !SESSION.test(config.sessionId)) {
    throw new Error('P2-003af fixture session is invalid')
  }
  if (typeof config.token !== 'string' || !TOKEN.test(config.token)) {
    throw new Error('P2-003af fixture token is invalid')
  }
  if (config.mode !== 'complete' && config.mode !== 'live') {
    throw new Error('P2-003af fixture mode is invalid')
  }
  if (typeof config.lifetimeSeconds !== 'number'
      || !Number.isFinite(config.lifetimeSeconds)
      || config.lifetimeSeconds < 0.2 || config.lifetimeSeconds > 120) {
    throw new Error('P2-003af fixture lifetime is outside its bound')
  }
  if (!Number.isSafeInteger(config.cancelDelayMs)
      || config.cancelDelayMs < 50 || config.cancelDelayMs > 2000) {
    throw new Error('P2-003af fixture cancel delay is outside its bound')
  }
  if (typeof config.label !== 'string' || config.label.length === 0
      || Buffer.byteLength(config.label, 'utf8') > 4096) {
    throw new Error('P2-003af fixture label is invalid')
  }
  for (const field of ['controlDir', 'python', 'childScript'] as const) {
    if (typeof config[field] !== 'string' || !isAbsolute(config[field])) {
      throw new Error(`P2-003af fixture ${field} must be absolute`)
    }
  }
  if (basename(config.childScript) !== CHILD_NAME) {
    throw new Error('P2-003af fixture child script name is invalid')
  }
  if (!basename(config.python).startsWith('python')) {
    throw new Error('P2-003af fixture interpreter is invalid')
  }
  if (!statSync(config.python).isFile() || !statSync(config.childScript).isFile()) {
    throw new Error('P2-003af fixture executable files are missing')
  }
  mkdirSync(config.controlDir, { recursive: true, mode: 0o700 })
  chmodSync(config.controlDir, 0o700)
  return config as ProducerConfig
}

function writeJson(path: string, value: unknown): void {
  const temporary = `${path}.${process.pid}.tmp`
  writeFileSync(temporary, `${JSON.stringify(value)}\n`, { encoding: 'utf8', mode: 0o600 })
  chmodSync(temporary, 0o600)
  renameSync(temporary, path)
}

export async function apply(ctx: any, rawConfig: any): Promise<void> {
  const config = validate(rawConfig)
  writeJson(join(config.controlDir, 'plugin-loaded.json'), { at: Date.now(), agentService: Boolean(ctx.agents), jobsService: Boolean(ctx.jobs) })
  const files = {
    child: join(config.controlDir, 'child.json'),
    started: join(config.controlDir, 'started.json'),
    settled: join(config.controlDir, 'settled.json'),
    failed: join(config.controlDir, 'failed.json'),
    authorization: join(config.controlDir, 'authorization.json'),
    cancellation: join(config.controlDir, 'cancellation.json'),
    teardown: join(config.controlDir, 'teardown.json'),
  }
  let started = false
  let cancelRequested = false
  let doneResolved = false
  let child: any
  let jobId: any
  let poll: any
  let control: any
  let resolveDone: (outcome: any) => void = () => {}
  const done = new Promise<any>(resolve => { resolveDone = resolve })
  const settleDone = (outcome: any): void => {
    if (doneResolved) return
    doneResolved = true
    resolveDone(outcome)
  }

  ctx.effect(() => {
    const detach = ctx.jobs.attachController('p2-003af-test-only-producer')
    return () => {
      if (poll !== undefined) clearInterval(poll)
      if (control !== undefined) clearInterval(control)
      // Record that a still-running job is being torn down with the host.  The
      // jobs service cancel below resolves the registry record without killing
      // the detached child; this marker makes the survivor state observable
      // even if the host shutdown path is later forced by the SDK timeout.
      if (started && !cancelRequested && !doneResolved) {
        try {
          writeJson(files.teardown, {
            jobId, reason: 'host disposal', teardown: true, at: Date.now(),
          })
        } catch {
          // The control directory may already be gone during abnormal teardown.
        }
      }
      // Deliberately leave a detached job child alive.  The Python test owns
      // the exact process identity and proves its later exit.
      try {
        detach()
      } catch {
        // The jobs service may already be disposing its scoped layers.
      }
    }
  }, 'p2-003af.test-only-producer')

  const authorization = (): Record<string, unknown> => {
    const foreignCaller = `foreign-${config.sessionId}`
    let foreignError: string | null = null
    try {
      ctx.jobs.get(jobId, foreignCaller)
    } catch (error) {
      foreignError = String((error as any)?.message ?? error)
    }
    return {
      jobId,
      foreignError,
      foreignListLength: ctx.jobs.list(foreignCaller).length,
      ownedListLength: ctx.jobs.list(config.sessionId).length,
      at: Date.now(),
    }
  }

  const start = (): void => {
    if (started) return
    const agent = ctx.agents?.get(config.sessionId)
    if (!agent || agent.session?.id !== config.sessionId) return
    started = true
    try {
      jobId = ctx.jobs.start({
        // The official JobKindMap has no product kind; the registry only
        // requires a non-empty opaque string.  The cast keeps this test-only
        // fixture type-checkable without extending a production type map.
        kind: 'p2-003af',
        label: config.label,
        owner: config.sessionId,
        run(handle: any) {
          // The only process this fixture starts.  It is not a shell: argv is
          // the validated interpreter, isolated mode, the fixed fixture script,
          // the ownership token and a bounded numeric lifetime.
          child = spawn(config.python, [
            '-I', config.childScript, config.token, String(config.lifetimeSeconds),
          ], {
            cwd: config.controlDir,
            env: {
              PATH: '/usr/bin:/bin', LANG: 'C.UTF-8', LC_ALL: 'C.UTF-8',
              PYTHONDONTWRITEBYTECODE: '1',
            },
            stdio: 'ignore',
            detached: true,
            shell: false,
          })
          // Publish the exact child even if registration or a later test
          // assertion fails before ``started.json`` exists, so the Python
          // cleanup can always prove this incarnation stopped.
          writeJson(files.child, {
            childPid: typeof child?.pid === 'number' ? child.pid : null,
            token: config.token, hostPid: process.pid, at: Date.now(),
          })
          child.once('error', (error: any) => {
            writeJson(files.failed, { jobId: handle.id, error: String(error), at: Date.now() })
            settleDone({ status: 'failed', detail: 'fixture spawn failed' })
          })
          child.once('close', (code: number | null, signal: string | null) => {
            writeJson(files.settled, {
              jobId: handle.id, code, signal, cancelRequested, at: Date.now(),
            })
            settleDone({
              status: cancelRequested ? 'killed' : 'completed',
              detail: code !== null
                ? `fixture exit ${code}`
                : `fixture signal ${signal ?? 'unknown'}`,
            })
          })
          const cancel = (reason?: string): void => {
            if (cancelRequested) return
            cancelRequested = true
            const description = reason ?? ''
            const teardown = description === 'jobs service disposed'
              || description === 'owner disposed'
            writeJson(files.teardown, {
              jobId: handle.id, reason: description, teardown, at: Date.now(),
            })
            if (teardown) {
              // Host teardown is not child-stop evidence.  Settle the record so
              // the host can exit; the detached child intentionally survives for
              // the Python test's exact identity proof.
              settleDone({
                status: 'killed',
                detail: 'fixture host teardown left the detached child alive',
              })
              return
            }
            setTimeout(() => {
              try {
                child?.kill('SIGKILL')
              } catch {
                // The bounded child may already have exited.
              }
            }, config.cancelDelayMs)
          }
          return { cancel, done }
        },
      } as any)
    } catch (error) {
      writeJson(files.failed, { error: String(error), at: Date.now() })
      settleDone({ status: 'failed', detail: 'fixture start failed' })
      return
    }
    if (jobId === undefined) {
      writeJson(files.failed, { error: 'no job id issued', at: Date.now() })
      settleDone({ status: 'failed', detail: 'fixture issued no job id' })
      return
    }
    if (typeof child?.pid !== 'number') {
      writeJson(files.failed, { jobId, error: 'child did not publish a pid', at: Date.now() })
      settleDone({ status: 'failed', detail: 'fixture child published no pid' })
      return
    }
    // Exercise the official owner-scoped registry directly.  The foreign
    // caller must not see or fetch this job; the test reads this evidence.
    writeJson(files.authorization, authorization())
    writeJson(files.started, {
      jobId, childPid: child.pid,
      token: config.token, hostPid: process.pid, mode: config.mode, at: Date.now(),
    })
    // A test-only control file asks the official registry to cancel the job.
    // It is not an RPC surface and is reachable only from the test data dir.
    control = setInterval(() => {
      if (cancelRequested || jobId === undefined) return
      if (!existsSync(join(config.controlDir, 'cancel'))) return
      try {
        const result = ctx.jobs.kill(jobId, config.sessionId, 'p2-003af-test-cancel')
        writeJson(files.cancellation, { jobId, result, at: Date.now() })
      } catch (error) {
        writeJson(files.cancellation, { jobId, error: String(error), at: Date.now() })
      }
    }, 20)
  }

  poll = setInterval(() => {
    try {
      start()
    } catch (error) {
      writeJson(files.failed, { error: String(error), at: Date.now() })
      settleDone({ status: 'failed', detail: 'fixture poll failed' })
      if (poll !== undefined) clearInterval(poll)
    }
  }, 20)
}
