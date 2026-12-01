# 父会话原生 Jobs 持久写入产品生命周期（P2-003ad）

**结论：** 在合并基线 `2eaf1d2` 上，把 P2-003aa 的耐久准入、P2-003ab 的权威模式标记和 P2-003ac 的产品门接到父 `SessionActor` 的原生 Harness runtime：仅当主机显式配置 `durable` 且数据库标记为 `durable` 时，先在同一 SQLite `BEGIN IMMEDIATE` 事务内原子地校验模式/fence 并写入会话 claim，之后才调用 `runtime_factory` 和 `connect`；只有 P2-003y/z 的同一精确进程退出证明通过后，才释放这笔精确 claim。取消、重启、时间、PID、空注册表、开关切换、未知进程的 factory/connect 异常和释放失败都不会释放行；活动行会阻断后续 claim。默认/legacy 和 SDK 路径未变，durable 子进程创建和 job/PTY producer 仍被拒绝。测试已编写，但本执行环境只有 Edit/Glob/Grep/Read/Write，没有 Bash，工人未运行；总控必须独立执行。未改生产、未上线。

## 1. 本次范围

| 项目 | 内容 |
|---|---|
| 基线 | 合并提交 `2eaf1d2` |
| 新增代码 | `server/app/native_jobs_writer_lifecycle.py` |
| 新增测试 | `server/tests/test_native_jobs_writer_lifecycle.py` |
| 复用改动 | `native_jobs_admission.py` 新增可选同步 `authorize` 回调与 `AdmissionModeRefused`；`native_jobs_deployment_mode.py` 新增 `require_current_mode()`；`native_jobs_runtime_gate.py` 新增仅父路径使用的 `allow_durable`；`runtime.py` 接线 claim/释放；既有 gate 测试改为验证父路径先 claim |
| 持久表 | 不新增表、不新增列；继续使用 `native_jobs_deployment_mode` 与 `native_jobs_writer_admission` |
| 产品行为 | 默认/legacy 与 SDK 不变；显式 durable + durable 标记时父 runtime 先 claim 后创建 |
| 明确不做 | durable 子进程（HarnessChild）、真实 job/PTY/shell producer、自动建表、自动模式迁移、新依赖、模型/网络调用、生产或客户数据访问 |

`574781f` 仅作参考，没有移植其 runtime/retained ownership 的大改动；本切片只加一个薄产品接线模块和两个最小合同扩展。

## 2. 时序与事务边界

```mermaid
sequenceDiagram
    participant A as SessionActor
    participant G as runtime_gate
    participant M as deployment_mode
    participant W as writer_admission
    participant F as runtime_factory
    participant R as native runtime
    participant C as _close_runtime

    A->>G: 只读门（harness + allow_durable）
    G-->>A: ModeRecord(mode=durable, fence=F)
    A->>W: admit(expected_generation, authorize=guard)
    W->>W: BEGIN IMMEDIATE
    W->>M: require_current_mode(db, durable, fence=F)  (同一事务, 只读)
    M-->>W: 匹配 / 拒绝
    W->>W: INSERT 或 generation CAS + 事务内回读
    W-->>A: COMMIT + WriterClaim
    A->>F: 构造 runtime
    F-->>A: runtime 对象
    A->>R: connect()
    Note over R: 运行、维护或取消后
    A->>C: close + require_process_reaped（P2-003y/z）
    C->>W: 仅同一 runtime 且证明通过时 release(claim)
```

关键点：

- **一个事务。** `NativeJobsWriterAdmission.admit()` 的 `authorize` 回调在 `Database.transaction()`（`BEGIN IMMEDIATE`）内、读写该会话行之前同步执行；`require_current_mode()` 只做 `sqlite_master`/`PRAGMA`/`SELECT`，不开启、提交或回滚事务，也不 await。迁移与 claim 因此被 SQLite 写锁严格串行化：迁移先提交则 guard 看到新模式而拒绝；claim 先提交则迁移看到 `active` 行而拒绝。
- **不以两次独立读取作决定。** 门的读取只用于判断“是否走 durable 路径”和提供期望 fence；真正的模式/fence 判定在 claim 事务内重做。门后发生任何转换，claim 会以 `NATIVE_JOBS_WRITER_MODE` 拒绝，绝不会继续构造或连接。
- **claim 在 factory/connect 之前。** `SessionActor.ensure_runtime` 的顺序是：已有进程栅栏 → 配置 → 只读门 → durable claim → `runtime_factory` → `connect`。claim 失败时 factory 和 connect 都不会被调用。

## 3. 释放条件（只有一种）

`SessionActor._close_runtime` 在关闭返回后，必须同时满足以下全部条件才调用 `release`：

| 条件 | 说明 |
|---|---|
| 捕获到 `owned_process` | 关闭前捕获，或关闭时由同一 runtime 首次发布；全程为 `None` 表示没有可证明的进程，绝不当作退出证明 |
| 关闭后身份未被替换/清空 | `runtime.owned_process is process`；替换或清空即 `EXECUTION_RUNTIME_UNCLEAN` |
| `require_process_reaped()` 同步返回 `None`/`True` | 异步返回、`False`、抛错或缺失都视为未证明 |
| 仍持有该 runtime 对应的 claim | `self.durable_runtime is runtime`，替换 runtime 不能继承释放权 |
| claim 的 generation/token/host_instance 与行完全一致 | 由 `admit` 返回的精确 `WriterClaim` 和 `release` 的 SQL 条件共同保证 |

以下情况**不会**释放：关闭抛错、证明缺失/假/异步、进程身份被替换、cancellation 发生在 claim 提交后但未被 actor 接管、factory/connect 异常且没有已知进程、宿主重启（内存 claim 丢失但行仍 active）、经过时间、PID/空注册表、仅切换配置开关。释放失败（异常或非 `released` 结果）只记录告警，行保持 `active`，后续 claim 在 factory 前被拒绝。

## 4. 取消与重试

claim 使用 `offload_write` 提交，并带 `holder` 回执：

- 事务尚未提交即取消：事务回滚，没有行，重试可以正常重新 claim。
- 事务已提交、actor 尚未接管即取消：`holder` 证明 claim 已落库；actor **不释放**，行保持 active，actor 内存中也没有可接管的 `WriterClaim`。此后同一 actor 或新 actor/重启后的重试都无法按 generation/token 重 claim，admission 看到 active 行即以 `NATIVE_JOBS_WRITER_CONFLICT` 拒绝；`NATIVE_JOBS_WRITER_UNRESOLVED` 只用于已接管 claim 后关闭/释放失败而 `durable_claim` 仍在内存的情形。两条路径都在 factory/connect 之前失败，不会产生第二个进程。
- 运行中取消：由既有 actor finally 走 `_close_runtime`；只有关闭并证明同一进程退出后才释放。取消本身不是释放理由。

## 5. 兼容性

| 场景 | 行为 |
|---|---|
| 未迁移数据库、配置未设置 | 既有 legacy 原生路径；不建 marker/admission 表 |
| legacy 标记 + 默认/显式 legacy | 既有路径；不写 admission 行 |
| durable 标记 + 默认/legacy 配置 | 门以 `NATIVE_JOBS_DEPLOYMENT_GATE_MISMATCH` 拒绝，零 factory/connect |
| `claude`/SDK 或其他执行器 | 门直接返回，不 claim、不受标记影响 |
| 显式 durable + 标记 durable | 父 SessionActor 先 claim 再 factory/connect |
| HarnessChild / 未显式授权的创建路径 | 门默认 `allow_durable=False`，durable 标记下拒绝；不构造子 worker |
| 真实 job/PTY producer | 本切片不新增；仓库中仍只有只读状态回执，无 producer/PTY/shell |

## 6. 测试矩阵（已编写，未执行）

| 组 | 覆盖 |
|---|---|
| 正常生命周期 | claim 行在 factory 时已 active；验证证明后 release；再次 claim 下一代并重新构造 |
| 无退出证明 | `require_process_reaped` 失败 → 行 active + 同宿主栅栏 → 后续 factory 前拒绝 |
| factory 失败 | 行 active；同 actor 后续为 `UNRESOLVED`；新 actor 为 `CONFLICT`；零第二次 factory |
| connect 失败 | 无进程 → close 后仍 active；有已知进程且证明通过 → release |
| 取消 | 提交后抛 `CancelledError` → 行 active、actor 未接管；重试在 factory 前 `CONFLICT` |
| 事务内校验 | `authorize` 在 `conn.in_transaction=True` 时运行；guard 拒绝时无行；非 callable 拒绝 |
| 陈旧 fence | 标记 fence=4 时用 fence=2 claim → `NATIVE_JOBS_WRITER_MODE`，无行 |
| 模式转换原子性 | active claim 阻断 rollback；release 后 rollback 成功；双连接 barrier 竞争只出现“claim 赢 + rollback blocked”或“rollback 赢 + claim refused” |
| 双连接/双宿主 | 第二连接在 claim active 时零 factory；显式 `host-left`/`host-right` 两个宿主身份下，异宿主 claim 为 `CONFLICT`、伪造 claim 释放为 `foreign` 且行不变；精确 owner 释放后第二宿主以新 `host_instance` 领取下一代 |
| 释放精确性 | 替换 runtime 对象不能释放；同一 runtime 才能释放 |
| 释放失败 | 行保持 active；同 actor `UNRESOLVED`、新 actor `CONFLICT` |
| 默认/SDK/legacy | 三条路径不 claim；未迁移路径不建表 |
| 缺 schema | durable 标记但无 admission 表 → `NATIVE_JOBS_WRITER_SCHEMA`，不重建表 |
| durable 子进程拒绝 | HarnessChild 在 durable 标记下 `DURABLE_UNWIRED`，零 worker factory |

测试使用真实 `Database`（WAL、`BEGIN IMMEDIATE`、独立连接）和注入 runtime；注入 runtime 用进程内不透明对象作为 `owned_process`，不启动真实进程、不读 PID、不调用模型或网络。

## 7. 明确缺口与反例

- **不是可自动恢复的生命周期。** 未证明退出、释放失败或取消后未接管都会让行永久 `active`。本切片没有 `recover`/`expire`/`reset`/`takeover`/`force_release`，也没有由操作员证据清除行的 API；恢复必须另行授权和设计。
- **跨宿主/重启不释放。** 宿主重启后内存 claim 和 runtime 身份都消失，行仍 active；这是有意的 fail closed，不是退出证明。
- **同宿主栅栏后置证明不释放 claim。** 若 `_close_runtime` 当时未证明、后来由 `require_native_runtime_clear` 证明旧进程退出，claim 不会被补释放（actor 可能已退出，claim 对象不在管理器里）。这会继续阻断该会话，需人工处理；本切片不扩大管理器状态。
- **模式回滚会受阻。** 任何遗留 active 行都会让 durable→legacy 迁移 `MIGRATION_BLOCKED(unresolved_admissions)`；这是预期的安全阻塞，不是自动清理。
- **模式读取不是离线静默证明。** 门和 claim 都不能杀死已在运行的旧 binary，也不能覆盖 legacy host 在“最后一次读取后、spawn 前”发生 durable 激活的窗口；上线前仍须保证所有旧创建路径离线。
- **单库语义。** 原子性依赖同一 SQLite 文件的 `BEGIN IMMEDIATE`；不声称跨独立数据库互斥。
- **durable 下子任务不可用。** HarnessChild 被拒绝是本次要求；若产品需要 durable 子进程，必须另行授权并补独立生命周期。
- **测试未执行。** 工人没有 Bash，以上测试只经过静态检查；总控必须运行第 8 节命令并独立复验，未上线、未产生真实 job/PTY。

## 8. 待总控执行的测试命令

```bash
cd /media/data3/dengkw/projects/kaiwu-parity-jobs-writer-runtime-20261201/server
mkdir -p /media/data3/dengkw/tmp-p2-003ad
TMPDIR=/media/data3/dengkw/tmp-p2-003ad \
  /media/data3/dengkw/projects/open-claude-code/.venv/bin/python \
  -m pytest -q tests/test_native_jobs_writer_lifecycle.py
```

联合既有合同与门回归：

```bash
cd /media/data3/dengkw/projects/kaiwu-parity-jobs-writer-runtime-20261201/server
TMPDIR=/media/data3/dengkw/tmp-p2-003ad \
  /media/data3/dengkw/projects/open-claude-code/.venv/bin/python \
  -m pytest -q tests/test_native_jobs_admission.py \
  tests/test_native_jobs_deployment_mode.py \
  tests/test_native_jobs_runtime_gate.py \
  tests/test_native_jobs_writer_lifecycle.py
```

联合既有 Harness 精确回收/只读状态回归（不配置固定 Node 时相关用例会跳过，需按总控环境补固定上游）：

```bash
cd /media/data3/dengkw/projects/kaiwu-parity-jobs-writer-runtime-20261201/server
TMPDIR=/media/data3/dengkw/tmp-p2-003ad \
  /media/data3/dengkw/projects/open-claude-code/.venv/bin/python \
  -m pytest -q tests/test_harness_jobs_terminal_runtime.py \
  tests/test_harness_jobs_terminal_readonly.py
```

若 venv 路径不同，使用总控已核实的解释器；不要用缺少 pytest 的系统 `python3` 作为结论依据。本次没有执行上述命令，不能据此声称测试通过。

## 9. 总控独立追加验收（2026-12-01）

- 独立反例：未证明退出的原生 claim 在切换为 SDK runtime 后被错误重新绑定，SDK 对象的退出回执可释放前一笔 claim。修复为只在本次实际取得 durable claim 时绑定 runtime；新增回归，独立反例由失败变为通过。
- 原始四组合同及门回归 99/99 通过。新增真实固定官方 Harness 产品只读生命周期探针：显式隔离迁移、实际会话恢复、进程精确退出后 claim generation 1 released，重启后二次恢复 generation 2 released，零模型请求，无 job/PTY producer。独立探针 1/1 通过。
- 以上仍不证明跨宿主退出、自动恢复或真实后台执行，不启用生产。
- 既有两项直接使用 `object.__new__(SessionActor)` 的夹具缺少新增默认字段，已补齐夹具，未修改生产行为；3 项专项复验通过。最终固定上游联合回归 236/236（133.00 秒），零失败零跳过，exit0；含仓库化真实 durable 只读生命周期回归。
