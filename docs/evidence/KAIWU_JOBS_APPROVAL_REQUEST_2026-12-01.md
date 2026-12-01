# Jobs 实际审批申请与授权来源（P2-003ah / P2-CLAUDE-01）

**结论：** 基于 `61fb7bc` 之后的 P2-003ag 启动准入，新增默认关闭、绑定 owner 的**实际审批申请入口**，只复用既有 `HighRiskApprovalService.request_snapshot` / `record_vote` 双人策略、`approvals`/`approval_votes` 表和 `POST /api/v1/approvals/{id}/decision` 决策 API；**没有第二个审批引擎**。入口只创建一条 `native_jobs_start` 双人审批，并把审批与精确的 conversation / Harness session / run / owner / 规范化参数 / 策略版本 / 参数摘要写入隔离的 `native_jobs_approval_request` 绑定表。开启新开关后，启动准入还要求审批由该入口产生且绑定完全一致，因此旧版单人审批或任何旁路审批不能替代。生产者仍不可用，`execution_enabled=false`、`dispatch="not_performed"`、`producer="unavailable"`、`containment="unproven"`；本切片**不执行任何任务、进程、PTY、shell、模型或外部请求**。测试已编写，但本执行环境只有 Edit/Glob/Grep/Read/Write，没有 Bash，工人未运行；总控必须独立执行。未改生产、未上线。

## 1. 本次范围

| 项目 | 内容 |
|---|---|
| 基线 | P2-003ag（`61fb7bc` 后的工作树） |
| 新增合同 | `server/app/native_jobs_approval_request.py` |
| 新增路由 | `server/app/conversation_native_jobs_start.py` 的 `POST/GET .../approval-request` |
| 新增测试 | `server/tests/test_native_jobs_approval_request.py`、`server/tests/test_native_jobs_approval_product.py` |
| 复用改动 | `server/app/security.py` 增加 `native_jobs_start` 风险画像（high / dual_admin）；`server/app/config.py` 增加默认关闭的 `AGENT_HARNESS_NATIVE_JOBS_APPROVAL_REQUEST_ENABLED`；`native_jobs_start_admission.py` 导出规范化函数、增加双人投票来源校验和绑定校验 |
| 持久表 | 新增隔离表 `native_jobs_approval_request`，主键 `(conversation_id, client_request_id)`，`approval_id` 与 `(run_id, request_digest)` 唯一索引；**不在** `app.db.SCHEMA`，只由显式 `initialize_schema` 创建 |
| 复用来源 | `conversations`/`users`/`runs`/`approvals`/`approval_votes`、`HighRiskApprovalService.request_snapshot`/`record_vote`、既有决策 API、`native_jobs_deployment_mode` 权威 `durable` 标记 |
| 产品行为 | 默认关闭；开启需同时开启启动准入且 `AGENT_NATIVE_JOBS_DEPLOYMENT_MODE=durable`；trial 不挂载路由；异 owner 404、策略/会话/冲突 409、缺表/持久化失败 503 |
| 明确不做 | 第二个审批引擎、调度器/生产 producer、任意 shell/PTY、外部请求、模型请求、新依赖、自动批准、自动重试、生产或客户数据 |

## 2. 端到端时序

```mermaid
sequenceDiagram
    participant U as 任务发起人
    participant R as POST /native-jobs/approval-request
    participant P as HighRiskApprovalService
    participant DB as SQLite (BEGIN IMMEDIATE)
    participant A1 as 管理员一
    participant A2 as 管理员二
    participant D as POST /approvals/{id}/decision
    participant S as POST /native-jobs/start

    U->>R: {session, request_id, run_id, kind, label, confirm}
    R->>DB: owner/session/run 精确校验
    R->>P: request_snapshot(run, native_jobs_start, {kind,label})
    P-->>R: policy_id/revision/digest, allowlist, required=2
    R->>DB: INSERT approvals(pending, dual) + INSERT request binding
    DB-->>U: approval_id, status=pending, non-executing
    A1->>D: allow
    D->>P: record_vote（校验策略版本/白名单/本人非发起人）
    P->>DB: INSERT approval_votes(admin1)
    D-->>A1: status=pending, votes=1
    A2->>D: allow
    P->>DB: INSERT approval_votes(admin2) + UPDATE status=allowed
    U->>S: {approval_id, intent, session, run}
    S->>DB: BEGIN IMMEDIATE
    S->>DB: 审批 allowed/未过期/策略仍当前
    S->>DB: 两条不同 allow 票 + 白名单来源
    S->>DB: 绑定表逐字段匹配 approval
    S->>DB: INSERT native_jobs_start_admission
    DB-->>U: state=admitted, execution_enabled=false, dispatch=not_performed
```

## 3. 结果矩阵

| 输入 / 状态 | 审批申请入口 | 启动准入 |
|---|---|---|
| 新开关关闭 | 404 `NATIVE_JOBS_APPROVAL_REQUEST_DISABLED`；trial 下路由未挂载，返回 403 `FEATURE_DISABLED` | 旧 P2-003ag 行为，不要求绑定 |
| 相同 `(conversation, request, digest, run, owner, session)` | 200 `replayed=true`，返回同一 `approval_id` | 200 `replayed=true` |
| 同 request、参数/run/session 变化 | 409 `..._CONFLICT` / `..._SESSION_CHANGED` | 409 `..._CONFLICT` |
| 同一 run 的同一规范意图再次申请 | 409 `..._CONFLICT` (`intent_already_requested`) | — |
| 已有同 run/tool/args 的旧审批 | 409 `..._CONFLICT` (`approval_exists`)，不收养旧审批 | — |
| 策略未启用 / 未列 `native_jobs_start` / 非双人 | 409 `..._POLICY_REQUIRED`，不写审批 | — |
| 审批 `pending` | 200 pending | 409 冲突或过期 |
| 审批 `denied` / `expired` / `cancelled` / `revoked` | 投影为终态，不新建 | 409 `NATIVE_JOBS_START_APPROVAL_REVOKED` |
| 审批 `allowed` 但已过期 | 投影 `expired=true` | 409 `..._EXPIRED` |
| 策略在投票前变更 | 决策 API 409 `APPROVAL_POLICY_CHANGED`，审批仍 pending | 409 `..._CONFLICT` (`approval_pending`)，不写准入 |
| 策略在投票后变更 | 投影 `policy_current=false` | 409 `..._REVOKED` (`policy_changed`) |
| 同一管理员重复投票 | 409 `APPROVAL_DUPLICATE_VOTE` | — |
| 发起人尝试 allow | 403 `REQUESTER_CANNOT_APPROVE` | — |
| 非白名单管理员投票 | 403 `ADMIN_APPROVAL_NOT_ALLOWED` | — |
| 直接构造的双人 `allowed` 审批但无绑定 | — | 409 `..._REVOKED` (`approval_request_missing`) |
| 旧版单人 `allowed` 审批（新开关开启） | 409 `..._CONFLICT`，不收养 | 409 `..._REVOKED` |
| 异 owner / 异 run / 缺行 | 404 `..._NOT_FOUND` | 404 或既有 404 |
| 权威标记非 `durable` | 409 `..._MODE_REFUSED`，不写审批 | 409 `..._MODE_REFUSED` |
| 表缺失 / 残表 / 持久化失败 | 503 `..._UNAVAILABLE` | 503 `..._UNAVAILABLE` |

成功审批行固定为 `approval_mode='dual'`、`required_approvals=2`、`status='pending'`；成功准入行固定为 `state='admitted'`、`execution_enabled=0`、`dispatch='not_performed'`、`producer='unavailable'`、`containment='unproven'`、`completion_evidence='none'`，由 CHECK 约束保证。**任何成功路径都不会启动 job、PTY、shell 或子进程，也不产生 running/success。**

## 4. 关键实现点

- **调用方不能伪造审批。** 请求体只接受 session、request id、run id、`kind`、`label` 和 `confirm=true`；`InputModel` 的 `extra="forbid"` 使 `approval_id`、`arguments`、`status`、`approver_ids`、`required_approvals`、策略版本等字段直接 422。`approval_id`、规范化参数、策略快照、白名单、票数和过期时间全部由服务端在一个 `BEGIN IMMEDIATE` 事务内生成。
- **规范参数唯一。** 审批参数与启动意图共用 `normalize_intent(kind,label)`：`json.dumps(..., sort_keys=True, separators=(",",":"), allow_nan=False)` 后取 SHA-256。审批行的不可变 `arguments` 必须与该摘要一致。
- **真实投票来源。** `dual_provenance_ok` 在准入时要求：`approval_mode='dual'`、`required_approvals=2`、`decision_source='dual_admin'`、`approver_ids` 为两个不同 ID、每个都在 `approver_allowlist` 中、发起人不在其中、`approval_votes` 中存在恰好两张来自这两个人的 `allow` 票且角色为 `admin`、`approval_request_digest` 与 `{tool,arguments}` 摘要一致。没有票、重复 ID、非白名单票、发起人票或策略摘要变化都不通过。
- **旁路关闭（新开关开启时）。** 启动准入要求 `native_jobs_approval_request` 中存在 `approval_id` 对应行，并逐字段比对 conversation / request digest / run / owner / session / `approval_mode=dual` / `required_approvals=2` / policy id+revision+digest / request digest。旧版单人审批、手工构造的双人审批、其他入口的审批都不能替代。新开关关闭时保留 P2-003ag 的旧合同，便于兼容已有部署。就既有决策入口而言，工作台决策路由只对非 `dual` 审批走旧的单人 `decision_source='user'` 分支，`dual` 一律转交 `record_vote`；飞书桥对 `dual` 审批直接 409 `FEISHU_DUAL_APPROVAL_REQUIRED`。因此本入口创建的审批只能由两位不同管理员经 `record_vote` 变为 `allowed`，`dual_provenance_ok` 再校验持久化的两张票和策略摘要作为纵深防御。
- **过期与撤销。** 申请入口使用宿主既有 `approval_seconds` 窗口；重放时在事务内把已到期且仍 `pending` 的审批条件更新为 `expired`（`decision_source='approval_expiry'`），不删行。决策 API 继续拒绝过期和策略变更后的投票；启动准入在事务内重新检查状态、过期和策略版本。策略变更不自动批准、不自动重提。
- **幂等。** 相同请求返回同一审批；`(run_id, request_digest)` 唯一索引阻止同一规范意图在一个 run 内产生第二份审批；`approval_id` 唯一索引阻止一个审批被重新绑定。已拒绝/过期/撤销的申请重放返回终态而不会静默新建；需要重新申请时必须使用新的 run/意图标识。
- **非执行。** 新模块与路由没有 `subprocess`、PTY、shell、socket、HTTP 客户端、模型调用或 job producer；`require_dispatch_authorized()` 仍然恒以 `producer_unproven` 拒绝。

## 5. 证据矩阵（独立测试）

| 场景 | 用例 |
|---|---|
| 默认关闭零访问、显式迁移、残表 fail closed | `test_disabled_instance_performs_no_database_access`、`test_schema_is_created_only_by_explicit_migration`、`test_partial_table_fails_closed_without_repair` |
| 服务端生成 pending 双人审批 + 无票 + 无执行 | `test_creates_one_pending_dual_approval_bound_to_the_intent` |
| 幂等 replay、参数/session 冲突、同意图重复 | `test_replay_returns_the_same_approval_without_a_second_row`、`test_changed_payload_for_the_same_request_conflicts`、`test_a_second_request_for_the_same_intent_conflicts` |
| 唯一索引防重绑 | `test_unique_indexes_prevent_rebinding` |
| 未启用策略 / 未列工具 / 不收养旧审批 | `test_no_current_dual_policy_refuses_without_writing`、`test_a_legacy_approval_for_the_same_intent_is_never_adopted` |
| owner/session/run/归档/取消 | `test_identity_mismatches_fail_without_writing` |
| 事务内过期 | `test_replay_expires_a_due_pending_approval_transactionally` |
| 策略变化投影 | `test_projection_reports_policy_change_and_no_provenance` |
| 双人来源校验（无票/单票/重复/非白名单/两票） | `test_dual_provenance_requires_two_distinct_allowlisted_admins` |
| 双连接同请求只建一份审批 | `test_concurrent_same_request_creates_one_approval` |
| 静态执行面 | `test_request_module_has_no_execution_surface` |
| 产品端到端：默认关闭 / trial / 配置约束 | `server/tests/test_native_jobs_approval_product.py` |
| 产品端到端：申请 → 两位管理员决策 → 非执行准入 | `test_request_creates_one_pending_dual_approval`、`test_two_distinct_admins_allow_then_non_executing_admission` |
| 调用方伪造字段 / 重复 / 异 owner | `test_caller_cannot_supply_approval_or_policy_fields`、`test_request_replay_conflict_and_duplicate_intent`、`test_owner_cannot_request_for_another_users_conversation` |
| 拒绝 / 非白名单 / 发起人 | `test_denial_blocks_admission`、`test_non_allowlisted_admin_cannot_vote`、`test_requester_can_deny_but_not_allow` |
| 过期 / 策略过期前后 / 会话变化 | `test_expired_approval_blocks_vote_and_admission`、`test_stale_policy_blocks_vote_and_admission`、`test_allowed_approval_is_refused_after_policy_change`、`test_stale_session_blocks_request_and_admission` |
| 意图不匹配 / 审批复用 / 旧路径旁路 | `test_mismatched_intent_and_approval_reuse_are_refused`、`test_legacy_single_approval_cannot_bypass_the_actual_entry`、`test_dual_approval_without_the_request_binding_is_refused` |
| 无执行/无模型请求与静态面 | `test_two_distinct_admins_allow_then_non_executing_admission`、`test_no_execution_surface_in_the_new_modules` |

## 6. 精确缺口与边界

- **生产者仍不可用。** P2-003af 已证明宿主 Popen 回收、空 Jobs 注册表和已结算 job 状态都不能证明 job 子进程或后代退出；本切片不新增 producer、不实际 dispatch、不制造 running/success。`require_dispatch_authorized()` 仍是未来 producer 的唯一放行点，当前恒拒绝。
- **单宿主、无恢复。** 不提供跨宿主/重启恢复、自动释放、`recover`/`expire`/`reset`/`takeover`/`force_release`；不把 PID、时间、空注册表或开关变化当退出证明。
- **兼容边界。** 新开关关闭时保留 P2-003ag 的旧单人审批合同；只有同时开启启动准入和新审批申请开关时，启动准入才强制绑定到本入口。开启新开关但不初始化 `native_jobs_approval_request` 表会使申请入口 503、启动准入在绑定检查处 fail closed。
- **审批本身不是执行授权。** 成功审批只表示两位管理员同意该规范意图；启动准入仍是非执行记录。实际 dispatch 需要独立的生产 producer、全写者精确退出/围栏证明和 P2-003ad/ae 的 claim 释放语义，三者缺一不可。
- 不新增依赖；不写任意 shell/PTY；不做外部请求、模型请求、生产/客户数据访问；不保存密钥；未改生产、未上线。

## 7. 测试执行状态

两个测试文件已编写，使用真实隔离 SQLite（WAL、`BEGIN IMMEDIATE`、外键、双连接）、真实产品 `create_app`/路由/决策 API 和注入 `FakeRuntime`；未启动 Harness、进程、PTY、shell 或模型。**本执行环境无 Bash，工人未运行；总控须独立执行**：

```bash
cd server
python -m pytest tests/test_native_jobs_approval_request.py tests/test_native_jobs_approval_product.py -q
```

同时应复跑既有 `tests/test_native_jobs_start_admission.py`、`tests/test_native_jobs_start_product.py`、`tests/test_high_risk_approval.py`，确认旧审批行为未改变。

未提交、未推送、未上线。
