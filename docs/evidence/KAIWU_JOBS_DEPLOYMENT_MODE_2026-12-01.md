# 原生 Jobs 部署模式标记与显式迁移（P2-003ab）

**结论：** 在基线 `805d2d0`（P2-003aa 已合入）上新增默认关闭、未接产品的隔离合同 `server/app/native_jobs_deployment_mode.py`：SQLite 中只有一条权威记录，显式迁移 `initialize_schema` 在一个事务内创建标记表并复用既有 admission 表；`bootstrap_legacy` / `migrate_to_durable` / `rollback_to_legacy` 都要求操作员批准、revision CAS 和单调 fence，并在存在任何 `active` admission 行时拒绝转换。组件不释放、不重置、不删除任何 admission 行，也没有 PID、过期、心跳、重启、空注册表或父回收清除路径。测试已编写，但本执行环境没有 Bash，工人未运行；总控需独立执行。未启用真实 writer、未改生产、未接产品、未上线。

## 1. 范围

| 项目 | 本次内容 |
|---|---|
| 新增代码 | `server/app/native_jobs_deployment_mode.py` |
| 新增测试 | `server/tests/test_native_jobs_deployment_mode.py`（27 个确定性测试函数） |
| 复用改动 | `server/app/native_jobs_admission.py` 只新增公有别名 `SCHEMA_STATEMENTS` / `require_schema`，不改变既有行为 |
| 持久表 | `native_jobs_deployment_mode`（单行，`id=1`）；**不在** `app.db.SCHEMA` 中，只由显式 `initialize_schema(db)` 创建 |
| admission 表 | 同一迁移事务内按 `native_jobs_admission.SCHEMA_STATEMENTS` 幂等创建/校验，不复制 DDL |
| 产品接线 | 无。`runtime.py`、`config.py`、`db.py`、`main.py` 未修改 |
| 执行能力 | 不创建 job、不启动 PTY/shell/子进程、不调用模型或工具、不访问生产或客户数据、无网络 |
| 默认状态 | `NativeJobsDeploymentMode(..., enabled=False)`；禁用时三个转换在访问数据库前拒绝；只读诊断仍可用 |

## 2. 单一权威记录

```mermaid
stateDiagram-v2
    [*] --> absent
    absent --> legacy: bootstrap\noperator + evidence\nrevision=1, fence=1
    legacy --> legacy: bootstrap/rollback\n(expected=current)\nunchanged, no fence change
    legacy --> durable: migrate\n(attest legacy fenced,\nno active admission, CAS)
    durable --> durable: migrate\n(expected=current)\nunchanged, no fence change
    durable --> legacy: rollback\n(attest durable fenced,\nno active admission, CAS)
    note right of legacy
      active admission 行会阻断
      bootstrap / migrate / rollback
      该模块不释放任何行
    end note
```

表只有一行，字段与约束：

| 字段 | 作用 |
|---|---|
| `id INTEGER PRIMARY KEY CHECK(id=1)` | 强制单一权威记录 |
| `mode TEXT CHECK(mode IN ('legacy','durable'))` | 当前部署模式 |
| `revision INTEGER CHECK(revision>=1)` | 操作员 CAS 版本；每次真实转换 +1 |
| `fence INTEGER CHECK(fence>=1)` | 单调 fence；每次真实转换 +1，回滚也不重置 |
| `transition CHECK(...)` | `bootstrap` / `legacy_to_durable` / `durable_to_legacy`，并与 `mode` 配对校验 |
| `updated_at` / `updated_by` / `evidence` | 操作员批准与证据引用，仅作审计，不是进程退出证明 |

`_read_row` 还逐条校验：恰好一行、`id=1`、模式/版本/fence/transition 合法、transition 与 mode 配对、操作员与证据非空。缺表、残表、复合主键、未知值、多行或空操作员都 fail closed。

## 3. 转换与操作员前置条件

| 转换 | 方法 | 必须满足 | 拒绝码/原因 |
|---|---|---|---|
| 首次建立 legacy | `bootstrap_legacy(approval)` | 标记不存在或已是 legacy；`expected_revision` 为 `None/0`（缺失）或当前 revision（幂等）；admission 表若存在则无 `active` 行 | `MODE_MISSING`、`MODE_STALE`、`MODE_CONFLICT`、`MODE_BLOCKED/unresolved_admissions` |
| legacy → durable | `migrate_to_durable(approval)` | 标记已 bootstrap 为 legacy；`expected_revision == revision`；`legacy_runtime_creation_fenced=true`；admission schema 存在且无 `active` 行 | `MODE_STALE`、`MODE_BLOCKED/legacy_runtime_creation_not_fenced`、`MODE_BLOCKED/admission_schema_missing`、`MODE_BLOCKED/unresolved_admissions` |
| durable → legacy | `rollback_to_legacy(approval)` | 标记为 durable；`expected_revision == revision`；`durable_writer_creation_fenced=true`；admission schema 存在且无 `active` 行 | 同上的对应 `MODE_BLOCKED` 原因 |

所有转换在同一 `Database.transaction()`（`BEGIN IMMEDIATE`）内完成：读标记、检查 revision、检查 admission、CAS UPDATE、事务内回读。提交后才返回 `MigrationResult`。两个独立连接只有一个转换能成功；另一个得到 `MODE_STALE`。

`MigrationApproval` 的 `operator` 与 `evidence` 是操作员批准记录；布尔字段是操作员对“创建路径已隔离”的显式声明。代码记录声明，但不验证其真实性。

## 4. 混合模式拒绝与 fence

`require_mode(expected_mode, fence=None)` 是产品侧读栅栏：

| 条件 | 结果 |
|---|---|
| 标记缺失 | `MODE_MISSING` |
| `expected_mode` 与权威 `mode` 不同 | `MODE_MISMATCH`，带 `expected_mode/actual_mode` |
| 传入 `fence` 且与权威 `fence` 不同 | `MODE_MISMATCH`，带 `expected_fence/actual_fence` |
| 完全一致 | 返回只读记录 |

产品必须让每个 host 的本地配置模式与权威标记一致；不一致的 host 在启动或关键边界拒绝服务。标记变化后，旧 host 缓存的 `(mode, fence)` 会因 fence 不匹配而被拒绝。该检查是只读的，`enabled=false` 时仍可用。

## 5. 激活前如何隔离旧 runtime 创建

本切片**不修改** runtime，因此产品接线必须按以下顺序完成，缺一不可：

1. **先发布带栅栏的版本。** 在所有能创建旧 runtime 的 host 上，于 legacy runtime 的 `ensure_runtime`/`runtime_factory`/`connect` **之前**调用
   `NativeJobsDeploymentMode.require_mode("legacy", fence=<observed>)`；`ModeMissing`、`ModeMismatch`、`ModeSchemaError` 都按拒绝处理，不得降级为空注册表或继续创建。
2. **停止或禁用旧创建路径。** 只有确认所有旧 host 已停止或该路径已禁用后，操作员才能把 `legacy_runtime_creation_fenced` 置为 `true`。这一步是人工批准，不是本代码的自动证明。
3. **显式迁移。** 发布流程先运行 `initialize_schema(service.db)`（建标记表 + 复用 admission 表），再 `bootstrap_legacy` 建立初始 legacy 记录；不得把 DDL 放进请求路径，也不得在导入模块时自动建表。
4. **确认无未决 admission。** `unresolved_count()` 必须为 0；任何 `active` 行都阻断激活，且不会被超时、重启、空内存注册表或父进程回收清除。
5. **执行激活。** `migrate_to_durable` 要求 `expected_revision == revision`、legacy fence 声明为 true，并在事务内再次确认无 `active` 行。
6. **切换 host 配置并启动 durable 路径。** 仍配置为 legacy 的 host 必须因 `require_mode` 不匹配而 fail closed。durable 准入仍由 P2-003aa 的 `NativeJobsWriterAdmission` 负责，且必须在 `ensure_runtime` 的 runtime 构造之前调用；释放只能在 P2-003y/z 的同一精确进程退出证明之后。

**明确的非保证：**

- 该 fence 不能杀死已经 spawn 的旧 runtime，也不能关闭“legacy host 最后一次检查之后、spawn 之前恰好发生激活”的窗口；这要求所有旧 host 已停止或旧创建路径已禁用。
- 不声称旧二进制会读取或遵守该标记。未包含本读取逻辑的旧版本仍可创建 legacy runtime；激活前必须替换或停止它们。
- 操作员 evidence 只是审计引用，不证明旧进程或任何后代退出；本模块不读 PID、不 wait/reap、不检查进程树。
- 即使 `unresolved_count()==0`，也只说明当前没有 `active` admission 行，不说明某个 host 不会再创建 writer。

## 6. 回滚顺序

1. 停止或禁用所有能创建 durable writer 的 host，并由操作员将 `durable_writer_creation_fenced` 置为 `true`。
2. 确认 `unresolved_count()==0`；存在 `active` 行时拒绝回滚。
3. 以当前 revision 执行 `rollback_to_legacy`；成功后 revision/fence 各 +1，`mode=legacy`。
4. 将 host 配置切回 legacy；仍配置 durable 的 host 必须 fail closed。
5. **不得** `DROP TABLE native_jobs_writer_admission`、删除行或批量标记 released。回滚只停止新的 durable 准入，保留的活动/已释放行继续作为证据；未决行仍由精确 owner 或外部操作员处理。

## 7. 与 59a61f8 / 574781f 的关系

| 早期候选 | 本次复用 | 明确未移植 |
|---|---|---|
| `574781f` writer admission / `RetainedOwnership` | 会话级互斥、精确 owner、`BEGIN IMMEDIATE`、失败关闭的思路 | 运行时接线、retained process ownership 生命周期、child/descendant 语义 |
| `59a61f8` 离线迁移台账 | 只借鉴“显式操作员迁移 + 不自动清理 + 证据保留” | 整个离线迁移/审计台账、操作员会话、`tool_verified_quiescence`、维护栅栏、进程监管器、第二个调度器 |

本切片只新增一个单行标记、三个同步 SQLite 转换和一个只读 `require_mode` 栅栏；没有队列、后台 worker、心跳、租约续期、PID watcher、超时清理或网络调用。

## 8. 测试矩阵（已编写，未执行）

| 组 | 用例数 | 覆盖 |
|---|---:|---|
| 默认关闭 / 显式 schema | 6 | 默认 `enabled=False` 零数据库访问；启用不自动建表；迁移只新增两表且幂等；保留既有标记/admission 行；残表/复合主键 fail closed 且不修复 |
| 缺失/非法标记 | 3 | 缺行 → `ModeMissing`；非法模式、版本、fence、transition 配对、空操作员/证据、多行、`id!=1` → `ModeInvalid`，转换也拒绝 |
| bootstrap | 4 | 操作员/证据落库；同 revision 幂等不改变 fence；错误 revision stale；激活后拒绝；已有未决 admission 行时拒绝 |
| 激活 | 6 | 必须显式 revision、legacy fence 声明；真实转换 revision/fence +1；已释放行保留；活动行（含时间老化 + 重启 + 空内存注册表）阻断；admission schema 缺失阻断；stale 拒绝；两连接竞争恰好一个转换 |
| 回滚 | 3 | durable→legacy 转换并保留 admission 表/行；活动 durable writer 阻断；legacy 幂等结果遇到未决行也拒绝 |
| 混合/故障/边界 | 6 | `require_mode` 模式与 fence 不匹配；UPDATE 失败回滚且可重试；禁用时只读诊断可用；重启后标记保留；批准参数校验；无 recover/expire/PID/心跳/DELETE 面 |

测试使用真实 `Database`（WAL、`BEGIN IMMEDIATE`、独立连接）；使用 `synchronous="NORMAL"` 以缩短测试时间，事务与互斥语义相同。测试不启动 Harness、子进程、PTY、provider 或 shell。

## 9. 运行命令（待总控执行）

```bash
cd /media/data3/dengkw/projects/kaiwu-parity-jobs-durable-mode-20261201/server
mkdir -p /media/data3/dengkw/tmp-p2-003ab
TMPDIR=/media/data3/dengkw/tmp-p2-003ab \
  /media/data3/dengkw/projects/open-claude-code/.venv/bin/python \
  -m pytest -q tests/test_native_jobs_deployment_mode.py
```

联合既有准入回归：

```bash
cd /media/data3/dengkw/projects/kaiwu-parity-jobs-durable-mode-20261201/server
TMPDIR=/media/data3/dengkw/tmp-p2-003ab \
  /media/data3/dengkw/projects/open-claude-code/.venv/bin/python \
  -m pytest -q tests/test_native_jobs_admission.py \
  tests/test_native_jobs_deployment_mode.py \
  tests/test_harness_jobs_terminal_runtime.py
```

若该 venv 路径不存在，改用总控已核实的测试解释器；不要使用缺少 pytest 的系统 `python3` 作为结论依据。本次没有执行上述命令，不能据此声称测试通过。

## 10. 限制与反例

- **不是退出证明。** 标记的 `fence` 只表示发生过一次权威模式转换；它不证明任何旧进程或其后代已退出。精确退出证明仍只来自 P2-003y/z 的同一 runtime/同一进程对象，且不覆盖后代。
- **不是安全边界。** 任何能直接写 SQLite 文件的进程都能改写或删除标记；本模块防的是陈旧/外来操作员误转换和混合模式，不是恶意数据库写入者。
- **单库语义。** 互斥依赖同一 SQLite 文件的 `BEGIN IMMEDIATE`；不能声称跨独立数据库的互斥。
- **不自动治理未决行。** 没有租约续期、过期、PID 检查或超时清理；活动行可能长期阻断迁移，直到精确 owner 释放或外部操作员提供证据，这是有意的 fail closed。
- **不使 admission 本身感知模式。** P2-003aa 的 `admit` 仍不知道本标记；产品必须在构造准入前调用 `require_mode("durable")`，否则标记不能阻止未检查的调用者。
- **迁移校验有限。** `_require_marker_schema` 只校验表、列和主键，不逐条核验 CHECK/索引定义；数据库文件完整性和发布评审仍由部署负责。
- **测试未执行。** 代码与测试只经过静态检查；总控必须运行第 9 节命令并独立复验，未上线、未接产品、未产生真实 job/PTY。

## 11. 总控独立复验（2026-12-01）

原始工人 06:00:20 exit0；实际 deepseek-v4.1-flash-1017/max 136 条响应，6份源码SHA通过。初始联合118通过48跳过（未配置固定 Node/源码）。独立反例在合法 bootstrap 后将 fence 改为2、revision仍1，原实现错误接受；修订校验 revision=fence 且转换历史计数合法，新增4个非法标记变体，原反例复验通过。修订后使用固定官方 Harness fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159 与 Node 24.9.0，联合166/166通过、零跳过、85.63秒，exit0。独立双OS进程竞争结果 activated/stale，重启后 durable fence=2 且拒绝 legacy，exit0。幂等 durable 重读不改标记，可有正在运行的 admission；实际模式转换才要求无未决行。仍未接产品 writer/生产，人工隔离声明非退出证明。证据目录：acceptance/kaiwu-parity-jobs-durable-mode-20261201/controller/20261201-0650。
