# 绑定 owner 的 Jobs 启动准入（P2-003ag）

**结论：** 在基线 `61fb7bc` 上交付一个默认关闭、绑定 owner 的“启动准入”产品切片：它复用既有 `conversations`/`users`/`runs`/`approvals` 和 P2-003ab 的权威 `durable` 标记，在单个 SQLite `BEGIN IMMEDIATE` 事务内记录一条**已准入但不可执行**的启动意图。给定 P2-003af 的真实反例（宿主 Popen 已回收后 job 子进程仍存活），本切片**不创建第二个调度器或生产 producer、不执行任何后台进程、不允许实际 dispatch、不制造 running/success**：`require_dispatch_authorized()` 当前恒以 `producer_unproven` 拒绝，响应明确 `execution_enabled=false`、`dispatch="not_performed"`、`producer="unavailable"`、`containment="unproven"`、`completion_evidence="none"`。测试已编写，但本执行环境只有 Edit/Glob/Grep/Read/Write，没有 Bash，工人未运行；总控必须独立执行。未改生产、未上线。

## 1. 本次范围

| 项目 | 内容 |
|---|---|
| 基线 | `61fb7bc` |
| 新增合同 | `server/app/native_jobs_start_admission.py` |
| 新增产品路由 | `server/app/conversation_native_jobs_start.py` |
| 新增测试 | `server/tests/test_native_jobs_start_admission.py`、`server/tests/test_native_jobs_start_product.py` |
| 复用改动 | `config.py` 新增默认关闭开关并在开启时强制 `durable`；`main.py` 非 trial 且开关开启时挂载路由 |
| 持久表 | 新增隔离表 `native_jobs_start_admission`，主键 `(conversation_id, client_request_id)`，`approval_id` 唯一索引；**不在** `app.db.SCHEMA`，只由显式 `initialize_schema` 创建 |
| 复用来源 | `conversations`（owner + 已绑定 Harness 会话）、`users`（启用状态）、`runs`（请求账本）、`approvals`（已授予 `native_jobs_start` 审批）、`native_jobs_deployment_mode`（权威 `durable` 标记） |
| 产品行为 | 默认关闭；开启后仅记录非执行准入，异 owner 404、冲突 409、模式不符 409、缺表/持久化失败 503 |
| 明确不做 | 第二个调度器/生产 producer、任意 shell/PTY、外部请求、模型请求、新依赖、自动释放、跨宿主/重启恢复、生产或客户数据 |

## 2. 准入时序与事务边界

```mermaid
sequenceDiagram
    participant U as 用户
    participant R as POST /native-jobs/start
    participant G as owner_gate
    participant S as StartAdmission
    participant D as deployment_mode
    participant DB as SQLite (BEGIN IMMEDIATE)

    U->>R: {session, request_id, approval_id, run_id, kind, label, confirm}
    R->>G: feature + owner + archived + exact session
    G-->>R: ok 或 404/409
    R->>S: admit(authorize=guard)
    S->>DB: BEGIN IMMEDIATE
    S->>D: require_current_mode(durable) (只读, 同一事务)
    D-->>S: 匹配 / ModeError
    S->>DB: SELECT conversation/user/run/approval
    S->>S: 精确 owner/run/approval 绑定
    S->>S: 已有记录 → 校验相同意图 → replay
    S->>S: 审批状态/过期/参数摘要校验
    S->>DB: approval_id 未被复用 → INSERT + 事务内回读
    DB-->>R: COMMIT (state=admitted, execution_enabled=0)
    R-->>U: 200 非执行回执 + dispatch=not_performed
```

关键点：

- **一个事务。** 身份、审批有效性、摘要、replay/insert 与模式校验全部在一个 `Database.transaction()`（`BEGIN IMMEDIATE`）内完成；任何失败都回滚，不留准入行。
- **模式校验在同一事务内。** `authorize` 调用的 `require_current_mode(db, "durable")` 只做 `sqlite_master`/`PRAGMA`/`SELECT`，不开事务、不 await。模式转换与准入写因此被 SQLite 写锁串行化。
- **规范化摘要。** 请求 `{"kind","label"}` 与审批 `arguments` 都用 `json.dumps(..., ensure_ascii=False, sort_keys=True, separators=(",",":"), allow_nan=False)` 再取 SHA-256，审批必须授权这**同一**意图。

## 3. 准入结果矩阵

| 输入 / 状态 | 结果 | 是否留行 |
|---|---|---|
| 功能关闭 | 404 `NATIVE_JOBS_START_DISABLED`（未挂载时直接 404） | 否 |
| 相同 `(conversation, request, digest, approval, run, owner, session)` | 200 `replayed=true` | 否（返回原行） |
| 同 request、内容/审批/绑定变化 | 409 `NATIVE_JOBS_START_CONFLICT` | 否 |
| 同一审批被另一请求复用 | 409 `NATIVE_JOBS_START_CONFLICT` (`approval_reused`) | 否 |
| 审批 `pending` | 409 冲突 | 否 |
| 审批 `denied/expired/cancelled/revoked` 或 run 取消 | 409 `..._APPROVAL_REVOKED` | 否 |
| 审批 `allowed` 但已过期 | 409 `..._APPROVAL_EXPIRED` | 否 |
| 未知审批状态 | 503 `..._UNAVAILABLE` | 否 |
| 异 owner / 异 run / 异 approval | 404 `NATIVE_JOBS_START_NOT_FOUND` | 否 |
| 会话未绑定 / 已归档 | 409 `..._SESSION_NOT_READY` / `..._SESSION_BUSY` | 否 |
| 权威标记非 `durable` | 409 `..._MODE_REFUSED` | 否 |
| 准入表缺失 / 残表 / 持久化失败 | 503 `..._UNAVAILABLE` | 否 |

成功行固定为 `state='admitted'`、`execution_enabled=0`、`dispatch='not_performed'`、`producer='unavailable'`、`containment='unproven'`、`completion_evidence='none'`，由 CHECK 约束保证。**任何成功路径都不会启动 job、PTY、shell 或子进程，也不产生 running/success。**

## 4. 证据矩阵（独立测试）

| 场景 | 用例 |
|---|---|
| 默认关闭零数据库访问 | `test_disabled_instance_performs_no_database_access` |
| 显式迁移、幂等、残表/视图 fail closed | `test_schema_is_created_only_by_explicit_migration`、`test_partial_table_fails_closed_without_repair`、`test_non_table_object_with_admission_name_fails_closed` |
| 非执行准入 + `require_dispatch_authorized` 恒拒绝 | `test_admits_one_owner_bound_non_executing_intent` |
| 幂等 replay / 撤销后 replay / 内容与审批冲突 | `test_replay_returns_the_same_record_without_a_second_row`、`test_replay_survives_a_later_revocation_without_new_side_effects`、`test_changed_payload_for_the_same_request_conflicts`、`test_changed_approval_for_the_same_request_conflicts` |
| 同一审批只授权一个意图 + 唯一索引 | `test_one_approval_authorizes_only_one_start_intent`、`test_the_unique_approval_index_enforces_the_invariant` |
| pending / revoked / expired / 未知状态 / 异工具 / 参数不符 | `test_pending_approval_is_refused`、`test_revoked_approval_is_never_reused`、`test_allowed_but_expired_approval_is_refused`、`test_unknown_approval_status_fails_closed`、`test_wrong_tool_is_refused`、`test_approval_arguments_must_match_the_canonical_intent`、`test_non_canonical_approval_arguments_fail_closed` |
| run 取消 / 双人审批策略绑定 | `test_cancelled_run_is_refused`、`test_dual_approval_requires_a_current_policy_binding` |
| 异 owner / 异 run / 异 approval / 缺行 / 未绑定 / 归档 | `test_foreign_conversation_owner_is_refused`、`test_foreign_run_is_refused`、`test_foreign_approval_owner_is_refused`、`test_missing_rows_are_foreign_not_server_errors`、`test_conversation_without_a_bound_session_conflicts`、`test_archived_conversation_conflicts` |
| 模式守卫 / 权威 durable 放行 | `test_mode_guard_refusal_leaves_no_admission_row`、`test_authoritative_durable_marker_admits` |
| 双连接并发 | `test_concurrent_same_request_admits_exactly_once`、`test_concurrent_different_requests_reusing_one_approval_admit_once` |
| 静态执行面 + 非记录输入 + 只读快照 | `test_start_admission_module_has_no_execution_surface`、`test_dispatch_refuses_any_non_record_input`、`test_snapshot_and_count_are_read_only` |
| 产品路由：默认关闭 / 开启需 durable / 非执行回执 / replay / 冲突 / 撤销 / 过期 / pending / 异 owner / 会话变化 / 归档 / legacy 标记 / 422 校验 / 无副作用 / 无模型请求 / 静态面 | `server/tests/test_native_jobs_start_product.py` |

## 5. 精确缺口：生产 producer 与全写者退出/围栏

本切片的“准入但不可执行”不是临时降级，而是对 P2-003af 反例的严格结论：

- 宿主 `Popen` 回收 **不** 证明 job 子进程退出（反例中 child 仍 `ALIVE`）；
- 空 Jobs 注册表 / 已结算 job 状态 **不** 证明任何进程退出；
- 因此 `require_dispatch_authorized()` 是未来 producer 必须调用的唯一放行点，当前恒拒绝。

替换该拒绝必须同时具备：(1) 每个 writer 的精确退出/围栏证明（同进程 `require_process_reaped` 之外的全写者覆盖）；(2) 一个权威生产 producer；(3) P2-003ad/ae 的精确 claim 释放语义。三者缺一，dispatch 保持不可用。

## 6. 边界

- 不新增依赖；不写任意 shell/PTY；不做外部请求、模型请求、生产/客户数据访问；不保存密钥。
- 不提供 `recover`/`expire`/`reset`/`takeover`/`force_release`；不自动释放 claim；不做跨宿主或重启恢复。
- 表不在 `app.db.SCHEMA`，默认关闭的 host 不会因导入本模块而改 schema；缺表 fail closed，`initialize_schema` 不修复残表。
- 路由仅在 `not policy.is_trial` 且 `AGENT_HARNESS_NATIVE_JOBS_START_ADMISSION_ENABLED=true` 时挂载；开启该开关在配置阶段强制 `AGENT_NATIVE_JOBS_DEPLOYMENT_MODE=durable`。

## 7. 测试执行状态

两个测试文件已编写，使用真实隔离 SQLite（WAL、`BEGIN IMMEDIATE`、外键、双连接）与注入 runtime；未启动 Harness、进程、PTY、shell 或模型。**本执行环境无 Bash，工人未运行；总控须独立执行** `server/tests/test_native_jobs_start_admission.py` 与 `server/tests/test_native_jobs_start_product.py`。未提交、未推送、未上线。

## 8. 总控独立复核（2026-12-01）

原始独立专项 56/56，71.27 秒，exit 0。新增两个独立反例均失败：外部 owner gate 后、事务开始前切换 Harness session，旧请求错误绑定新 session；等待 SQLite 写锁期间审批过期，旧时钟值仍允许准入。修订后请求 session 必须与事务内 session 一致，审批校验时间在取得写锁后采样。复验记录另见 controller/20261201-1546。现有产品测试以隔离数据库直接构造审批行，不证明真实审批申请入口或实际后台执行；生产 producer、全写者退出证明仍缺失。
