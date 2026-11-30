# 原生 Jobs 持久写入准入（P2-003aa）

**结论：** 在基线 `ff6ba79` 上新增了一个默认关闭、未接产品的 SQLite 准入组件：每个会话只有一条 owner/generation 记录，两个独立数据库连接在 `BEGIN IMMEDIATE` 内只有一个能写入；活动记录在进程重启后继续阻断，组件没有过期、PID、空注册表、重启或父回收清除路径。测试已编写，但本执行环境没有 Bash，工人未运行；总控独立验收见第9节。未上线。

## 1. 范围

| 项目 | 本次内容 |
|---|---|
| 新增代码 | `server/app/native_jobs_admission.py` |
| 新增测试 | `server/tests/test_native_jobs_admission.py`（27 个确定性用例） |
| 持久表 | `native_jobs_writer_admission`；**不在** `app.db.SCHEMA` 中，只由显式 `initialize_schema(db)` 创建 |
| 产品接线 | 无。`runtime.py`、`config.py`、`db.py` 未修改 |
| 执行能力 | 不创建 job、不启动 PTY/shell/子进程、不调用模型或工具、不访问生产或客户数据 |
| 依赖与网络 | 无新依赖；无外部调用；只用标准库和宿主既有 SQLite 连接 |
| 默认状态 | `NativeJobsWriterAdmission(..., enabled=False)`；禁用时 `admit`/`release` 在访问数据库前拒绝 |

## 2. 状态机

```mermaid
stateDiagram-v2
    [*] --> absent
    absent --> active: admit(expected=None/0)\ngeneration=1
    active --> active: admit refused (conflict)
    active --> released: release(exact claim)\nretain row + released_at
    released --> released: release(exact claim, idempotent)
    released --> active: admit(expected=N)\ngeneration=N+1, CAS
    note right of active
      无过期、PID、心跳、空注册表、
      重启或父回收清除路径
    end note
```

关键边界：

- `active` 行是“未证明退出”的持久证据，不是进程监管结论。
- `released` 行保留，不删除；`count()` 包含已释放行，因此不能当作活动 writer 数。
- `release` 只接受成功 `admit` 返回的精确 `WriterClaim`（精确 `generation` + `owner_token` + `host_instance`）；快照不返回 token。
- `absent` 不视为退出证明；`ReleaseResult.released` 对 `absent` 为 `False`。

## 3. 不变量与实现

| 不变量 | 实现 | 对应测试 |
|---|---|---|
| 每会话单行 | `conversation_id TEXT PRIMARY KEY` | `test_first_admission...`、`test_second_admission...` |
| 两连接原子互斥 | 宿主 `Database.transaction()` 的 `BEGIN IMMEDIATE` + 单行读写 | `test_two_connections_racing...` |
| 无重叠 writer | 活动行无条件 `AdmissionConflict`，不比较时间/主机/PID | `test_second_admission...`、`test_elapsed_time...` |
| 重启后仍阻断 | 只读持久行；新进程没有 token，`admit` 仍冲突 | `test_restart_keeps...` |
| 精确 owner 释放 | 同事务比较 `generation`、`owner_token`、`state`；CAS UPDATE + 回读 | `test_exact_owner_release...`、`test_foreign_token...`、`test_stale_generation...` |
| 代次 CAS | 释放后重入必须 `expected_generation == 当前代次`，UPDATE 带 `generation`/`state` 条件 | `test_expected_generation...` |
| 失败不半写 | 插入/更新异常回滚；只接受提交后回读一致的结果 | `test_admission_failure...`、`test_release_failure...` |
| 缺表/残表 fail closed | `_require_schema` 检查表、全部列、会话主键；不自动补表 | `test_missing_schema...`、`test_partial_schema...`、`test_table_without...` |
| 禁用无写 | `admit`/`release` 先检查 `enabled`，禁用时零数据库访问 | `test_disabled_is_the_default...`、`test_disabled_store...` |
| 无恢复/过期/force 面 | 无 `recover`/`expire`/`reset`/`takeover`/`force_release`；表中无 PID/过期/心跳列；源码无 `DELETE FROM` | `test_no_recovery_pid_or_expiry_surface` |
| token 不复用 | `owner_token UNIQUE`；释放后重入拒绝复用旧 token | `test_owner_token_collision...` |

`initialize_schema(db)` 只做 `CREATE TABLE IF NOT EXISTS` 和索引；重复执行不改变已有行。它在一个 `BEGIN IMMEDIATE` 中执行，失败整体回滚。已有残表会抛 `AdmissionSchemaError`，不会在原地“修复”成看似完整的表。

## 4. 与 59a61f8 / 574781f 的关系

| 早期候选 | 本次复用 | 明确未移植 |
|---|---|---|
| `574781f` writer admission / `RetainedOwnership` | 会话级主键互斥、精确 `owner_token` 释放、`host_instance`、`BEGIN IMMEDIATE` 单事务准入、失败关闭 | 运行时接线、`retained_process_ownership` 表、`launching/live/unconfirmed` 生命周期、部署模式 marker、child/descendant 语义 |
| `59a61f8` 离线迁移台账 | 只借鉴“显式迁移 + 不自动清理 + 证据保留”的边界 | 整个离线迁移/审计台账、操作员会话、`tool_verified_quiescence`、`legacy/durable` 注册、维护栅栏；本切片没有迁移台账 |

本切片没有把两个累计工作树整棵移植，也没有新增第二个调度器、队列、心跳、租约续期或进程监管器。准入是现有 actor 路径上的同步 SQLite 调用。

## 5. 测试矩阵（已编写，未执行）

| 组 | 用例数 | 覆盖 |
|---|---:|---|
| 默认关闭与禁用兼容 | 2 | 默认 `enabled=False` 且禁用零数据库访问；禁用即使持有精确 claim 也不能写 |
| 显式 schema | 5 | 缺表不自动建、只新增准入表、重复初始化幂等且保留记录、残表 fail closed、无会话主键 fail closed |
| 准入与释放 | 10 | 首代写入、重复准入拒绝且行不变、精确释放后代次递增、幂等释放、absent 不算释放证据、foreign token、stale 代次、CAS、空会话 expected、不同会话独立 |
| 两连接竞争 | 2 | 首代竞争恰好一个赢家；释放后下一代竞争恰好一个赢家 |
| 重启/时间 | 2 | 关闭并重开数据库后活动行仍阻断；时间戳老化与空注册表不清除 |
| 故障注入 | 2 | 插入失败回滚且不返回 claim；释放更新失败保持 active |
| 身份/表面 | 4 | `require_current` 精确校验、token 碰撞 fail closed、缺表时全部操作 fail closed、无恢复/PID/过期/删除面 |

覆盖 27 个函数。测试使用真实 `Database`（WAL、`BEGIN IMMEDIATE`、独立连接）；除重启用例使用默认 `FULL` 外，其余使用 `synchronous="NORMAL"` 以缩短测试时间，事务与互斥语义相同。测试不启动 Harness、子进程、PTY、provider 或 shell。

## 6. 运行命令

```bash
cd /media/data3/dengkw/projects/kaiwu-parity-jobs-durable-admission-20261201/server
mkdir -p /media/data3/dengkw/tmp-p2-003aa
TMPDIR=/media/data3/dengkw/tmp-p2-003aa \
  /media/data3/dengkw/projects/open-claude-code/.venv/bin/python \
  -m pytest -q tests/test_native_jobs_admission.py
```

建议同时跑既有回归：

```bash
cd /media/data3/dengkw/projects/kaiwu-parity-jobs-durable-admission-20261201/server
TMPDIR=/media/data3/dengkw/tmp-p2-003aa \
  /media/data3/dengkw/projects/open-claude-code/.venv/bin/python \
  -m pytest -q tests/test_native_jobs_admission.py tests/test_harness_jobs_terminal_runtime.py
```

若该 venv 路径不存在，改用总控已核实的测试解释器；不要使用缺少 pytest 的系统 `python3` 作为结论依据。本次没有执行上述命令，不能据此声称测试通过。

## 7. 产品接入前置（精确）

以下任一条件不满足，都不得把本组件接到真实 Jobs writer：

1. **显式迁移。** 在发布迁移/启动迁移中调用一次 `initialize_schema(service.db)`，且必须在任何 host 打开写入开关之前完成；不要把建表放进请求路径，也不要依赖导入模块时自动建表。若选择把 DDL 加入 `app.db.SCHEMA`，需要单独评审“默认关闭仍改产品 schema”的取舍；本切片没有这样做。未迁移的 host 上 `admit` 会 `AdmissionSchemaError`，这是 fail closed，不是可用状态。
2. **默认关闭配置。** 在 `server/app/config.py` 的既有 Harness 开关区（`harness_native_state_enabled` 附近，约 51–58 行）增加形如 `harness_native_jobs_writer_admission_enabled` 的字段，环境变量默认 `false`；不得从 `harness_native_state_enabled` 或 Jobs 读路径推断开启。若需要与 Team/Goal 开关的依赖校验，照 `config.py:300–304` 的显式 `ValueError` 模式添加。
3. **准入点在 spawn 之前。** 在 `server/app/runtime.py:989` 的 `SessionActor.ensure_runtime()` 中，紧跟 `self.manager.require_native_runtime_clear(...)`（992 行）之后、`runtime_factory`/`connect`（1003–1006 行）之前调用 admission。构造时传入稳定的 `host_instance`（如已审核的 host/boot 标识；它只是诊断字段，不是认证边界）。它是同步 SQLite 调用，应通过既有 `offload`/`offload_write` 移出事件循环。用 `holder={}` 承接提交后的 claim：`offload_write` 会在取消时等待已开始的写；取消路径必须在重新抛出前读取 `holder["claim"]` 并保留，不能假设“协程被取消所以没有写入”。
4. **只在精确退出证明之后释放。** 在 `_close_runtime`（`runtime.py:1011–1058`）成功返回、且 `_require_native_process_exit`（1049 行）对关闭前捕获的同一 `owned_process` 明确通过之后，才对该 claim 调用 `release`。以下任一情况都**不释放**并保持阻断：`runtime is None`、`owned_process is None`、关闭抛错、证明缺失/为 false/为异步、证明对象被替换或清空、连接失败但无法证明未 spawn、父进程回收、进程重启、空注册表、超时、功能开关变化。若首次 `connect` 失败且没有发布 `owned_process`，第一版必须保留活动行，由外部证据处理；不要用“没有看到进程”推断没有子进程。
5. **重启不恢复。** 新进程不得读取行后伪造 claim 或猜测 token；`snapshot` 只用于只读诊断，`admit` 对活动行必须继续冲突。`RunManager.recover()` 不得清除该行；不要新增 `recover`/`reset`/`takeover` 路由。只有精确的旧 owner 在仍有 claim 的同一进程内、且已有退出证明时才能释放；重启后 token 不在内存中，因此默认无法释放，这是预期行为。
6. **混合模式先解决。** 任何能启动原生 writer 的 host 必须共享同一数据库并启用同一协议。仅“关闭开关的 host 做一次只读检查”不能消除检查与 spawn 之间的竞争，也不能阻止关闭开关的 host 写入；本组件不声称混合模式安全。若必须支持混合模式，先落地一个部署级 `legacy/durable` 标记（P2-003m 类语义）并让不一致 host fail closed，然后再接 writer。
7. **回滚只停新准入，不清行。** 关闭开关后不得删除表、删除行或批量标记 released；活动行继续阻断，直到精确 owner 有证明地释放，或外部操作员提供证据。`DROP TABLE` 不是安全回滚。
8. **不要加第二个调度器。** 不新增队列、后台 worker、心跳、租约续期、PID watcher 或超时清理；准入仍是现有 actor 生命周期内的一次同步事务。
9. **测试边界。** 产品接线时必须增加“spawn 前准入失败不构造 runtime”“关闭证明成功才释放”“证明失败保留行”“重启后只读诊断且拒绝写入”的集成测试；测试 runtime 用合成对象与精确进程证明，不启动真实 Jobs/PTY。现有 `tests/test_harness_jobs_terminal_runtime.py` 的普通关闭证明用例是前置回归。

## 8. 限制与反例

- **不是退出证明。** `release` 是精确 owner 的生命周期关闭动作，不证明旧进程或其任何后代已退出；组件不读取 PID，也不做 `wait`/`reap`。真正的退出证明仍由 P2-003y/z 的同一 runtime/同一进程对象 `require_process_reaped` 提供，且只覆盖该精确子进程，不覆盖后代。
- **不是安全边界。** 任何能直接写 SQLite 文件的进程都可以删除或改写行；精确 token 防止的是陈旧/外来身份的误释放，不是恶意数据库写入者。数据库文件权限和宿主边界仍由部署负责。
- **单库语义。** 互斥依赖同一 SQLite 文件的 `BEGIN IMMEDIATE`；不要把 WAL 放在不保证锁语义的网络文件系统上，也不要声称跨独立数据库的互斥。
- **无租约续期。** 长运行 writer 的活动行不会因时间续期或过期；这是有意的 fail closed，代价是崩溃后会话可能长期不可用，直到精确释放或外部证据。
- **迁移校验有限。** `_require_schema` 校验表、列和会话主键；不逐条验证 CHECK 约束或索引定义。迁移脚本本身必须受发布评审和文件完整性保护。
- **快照不是锁。** `snapshot` 与 `admit` 之间可发生竞争；唯一权威是 `admit` 的事务结果。
- **本环境未执行测试。** 代码和测试只经过静态检查；总控必须运行第 6 节命令并独立复验结果。未上线、未接产品、未产生真实 job/PTY。


## 9. 总控独立验收（2026-12-01）

原始27/27通过（11.65秒），但独立反例发现相同token/代次而host_instance错误的claim仍可释放。总控修复release、require_current和CAS/回读中的身份一致性，新增1项回归；修订82通过、1项因未指定固定Node而跳过（42.37秒），随后固定官方fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159及Node v24.9.0补跑该项，1/1通过（8.48秒），实际Harness测试无模型请求。两个独立OS进程的重启探针亦通过，活动行不自动解除。以上只验证隔离组件及已有只读产品回归，不证明旧进程或后代实际退出。未启用产品writer或部署。原始与修订证据保存在专属验收目录 controller/20261201-0550。
