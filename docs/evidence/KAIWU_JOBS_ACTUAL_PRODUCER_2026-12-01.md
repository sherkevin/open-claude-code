# 真实官方 Jobs producer 在隔离产品宿主上的端到端证据（P2-003af）

**结论：** 在基线 `ba1af70` 上，首次把**官方 `jobs-local` 真实 owner-scoped 注册表**接到**实际产品 Harness 宿主**：产品 `create_app`、`SessionActor.ensure_runtime`、`HarnessRuntime.connect()`、固定上游 Node/tsx 进程和真实 `workspace/jobs-state` RPC 全部原样运行；唯一的测试接缝是一个显式、隔离、默认不可用的 Cordis producer fixture。它只启动一个带 32 位所有权 token、忽略终止信号、生命周期有界的原生子进程。测试证明：产品 RPC 能看到本人非空 job；外部会话既不能读产品状态也不能用官方注册表 `get`；job 完成/取消会产生真实 `completed`/`killed` 记录；同时产品视图始终 `completion_evidence="none"`，精确 `/proc` 身份另行证明子进程确实退出。反例同样成立：宿主 Popen 已回收、空 job 列表出现时，原 job 子进程仍 ALIVE，因此**空列表/宿主退出/注册表状态都不能冒充子进程退出证据**。持久模式下 job 状态变化不释放 writer claim，claim 只在同一宿主进程退出证明通过后释放。未上线，未启用生产 producer，未访问生产/客户/模型/网络。

## 1. 范围与结论

| 项目 | 内容 |
|---|---|
| 基线 | `ba1af70`（P2-003ad/ae 生命周期已合入） |
| 目标 | 通过实际产品 Harness 宿主和官方 `jobs-local` 注册表做可运行的端到端集成测试 |
| 新增测试 | `server/tests/test_harness_native_jobs_producer.py` |
| 测试专用 fixture | `server/tests/fixtures/p2_003af_jobs_producer_fixture.mts`（Node/Cordis）、`server/tests/fixtures/native_jobs_child_fixture.py`（有界原生子进程） |
| 复用证据 | `server/tests/supervisor_exit_evidence.py`（P2-003r 候选 6fd1d885 的精确 `/proc` 身份、`StopProof`、`terminate_owned`、`child_subreaper`） |
| 官方组件 | 固定提交 `fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159` 的 `jobs-local`、`terminal`、`HarnessClient`、`workspace_plugin.ts` |
| 产品行为 | 默认不变；生产 `write_profile` **不**挂载 producer；无新 RPC/工具/端点 |
| 明确不做 | 生产 producer、任意命令、通用 shell/PTY、客户数据、网络/模型调用、新依赖、跨宿主自动恢复、job 状态释放 claim |

### 1.1 上游缺什么，为什么交付测试 fixture 而不是另一种 mock

固定上游确实有**真实的** owner-scoped `LocalJobRegistry`，但产品 profile 只挂载只读注册表服务：

- `write_profile` 只在 `jobs_state`/`terminal_state` 为真时插入 `("jobs-local", "jobs/jobs-local")` 与 `("terminal", "terminal/terminal")`；
- 它明确不挂 `tool-jobs`、`tool-terminal`、`terminal-bash`、`subprocess`、`sandbox` 或任何 producer；
- `jobs-local.start()` 要求已有 controller（`attachController`），没有 controller 时直接拒绝：
  `background jobs unavailable: no job controller serves this agent`。

因此固定上游**缺少安全的生产 producer 接线**：没有经过审批/幂等/租户隔离的 job 启动端点，也没有一个生产路径会调用 `ctx.jobs.start`。本切片没有新增另一个调度器或 mock 抽象；它把缺口的精确钩子记录在此，并交付**最小的可执行证据**：测试显式注入一个仅测试用的 Cordis producer，直接使用官方注册表和官方 RPC。生产代码路径不变。

## 2. 接线

```mermaid
flowchart LR
    T["pytest<br/>TestClient + conflict-free tmp"] --> W["write_profile wrapper<br/>test-only append"]
    W --> P["generated profile<br/>jobs-local + terminal + workspace-host + fixture"]
    P --> H["real pinned Node host<br/>HarnessClient stdio JSON-RPC"]
    H --> R["official jobs-local<br/>LocalJobRegistry"]
    R --> J["fixture producer<br/>ctx.jobs.start"]
    J --> C["one bounded native child<br/>token in argv / signal-immune"]
    H --> S["workspace/jobs-state RPC"]
    S --> V["workspace_plugin projection<br/>owner == exact session"]
    V --> A["HarnessRuntime.native_state<br/>Pydantic receipt"]
    A --> U["product view<br/>completion_evidence=none"]
```

关键约束：

- **显式**：fixture 配置必须精确匹配 9 个键，token 为 32 位小写十六进制，session id 严格；child 脚本名固定为 `native_jobs_child_fixture.py`，解释器 basename 以 `python` 开头。
- **隔离**：控制文件写到测试 `tmp_path/producer`（本验收入口固定在 data3 下），child 使用 `detached:true`、`stdio:'ignore'`、最小环境变量，不继承产品凭据。
- **默认不可用**：生产 `harness/profile.py` 完全未引用该 fixture；只有测试 monkeypatch 包装 `harness.profile.write_profile` 后，才向生成 profile 追加该 entry。没有生产 RPC、工具或端点可执行它。
- **不是任意命令**：`spawn` 的 argv 是固定解释器 + `-I` + 固定 fixture 脚本 + token + 有界数字生命周期；`shell:false`；不接受用户输入、模型输出或路径参数。
- **不是生产 producer**：fixture 只调用 `ctx.jobs.attachController`、`ctx.jobs.start`、`ctx.jobs.get`/`list`/`kill`；不 import writer lifecycle、不释放 claim、不调用模型/网络/工具。

## 3. 证据矩阵

| 断言 | 观测方式 | 结果 |
|---|---|---|
| 产品 RPC 返回非空本人 job | 真实 HTTP `GET /api/v1/conversations/{cid}/native-state`，真实 `workspace/jobs-state` RPC | `available=true`、`live_only=true`、`live_jobs=1`、1 条 `running` job；id/kind/label/startedAt/output 与 fixture 发布一致 |
| owner 作用域 | 官方 `ctx.jobs.get(jobId, foreignSession)` / `list(foreignSession)` | 抛 `belongs to another session`；foreign list 长度 0；owner list 长度 1 |
| 外部会话拒绝 | 真实 HTTP 以第二个用户读同一 conversation | `404 NOT_FOUND`；产品不返回他人 job |
| 无自动模型唤醒 | `model_server` 记录 | 每个用例 `len(requests)==0` |
| 实际完成 | 官方 job 状态轮询 | `completed`、`finishedAt>=startedAt`、`detail` 含 `fixture exit 0` |
| 实际取消 | 控制文件触发官方 `ctx.jobs.kill` | `stopping`（无 `finishedAt`/`detail`）→ `killed`，`detail` 含 `p2-003af-test-cancel` |
| 精确退出证据 | `capture_identity` + `observe` + `evaluate_stop_proof` | 完成/取消后同一 incarnation `EXITED`；最终 `proof.proven=true`，scope=`sampled-owned-fixture-processes`，`covers_all_writers=false` |
| 宿主回收 ≠ 子进程退出 | 关闭后 `runtime.require_process_reaped() is None`，同时 child `observe=ALIVE` | 两个证明同时成立；`StopProof` 明确 `STILL_LIVE:<pid>` 且 false |
| 空列表 ≠ 进程退出 | 第二个不挂 producer 的产品宿主返回空 jobs，原 child 仍 ALIVE | `jobs=[]`、`live_jobs=0`、`completion_evidence="none"`，但 exact child 未退出 |
| job 状态 ≠ claim 释放 | durable 模式查 `native_jobs_writer_admission` | job `completed` 后行仍 `active`；仅在 `_close_runtime(require_reaped=True)` 后变 `released` |
| 默认/静态边界 | 生产源码 + fixture 源码扫描 | 生产无 producer 引用、无 `tool-jobs`/`terminal-bash`；fixture 无 RPC/工具/HTTP/net/exec/claim release |

### 3.1 “不是被回收进程、也不是空列表”的负证明

测试先让真实 HTTP 读取一个 `running` job，然后产品路径关闭宿主：

1. `created[0].require_process_reaped()` 返回 `None`：宿主 Popen 已被产品精确回收。
2. 同一时刻 `observe(child_identity).state == ALIVE`：job 子进程仍存活。
3. `evaluate_stop_proof([child_identity])` 为 `False`，理由是 `STILL_LIVE:<pid>`。
4. 再启动一个不挂 producer 的产品宿主，RPC 返回 `jobs=[]`；原 child 仍是 `ALIVE`。因此空注册表不能推出进程退出。
5. 测试最后只对捕获的精确 identity 调 `terminate_owned`，再得到 `proven=True` 的 scoped proof；`covers_all_writers=False` 提醒它不是全部署静默证明。

fixture 在**宿主 teardown** 路径有意不杀 detached 子进程，只让注册表记录结算为 `killed`。这是测试专用、受控的合同反例，不是生产 producer 语义：它专门用来证明“job 状态 / 宿主退出 ≠ 子进程退出”。Python 测试持有精确 identity，负责最终终止并证明退出；child 自身也有 60 秒硬上限。

## 4. 精确测试入口

```bash
mkdir -p /media/data3/dengkw/acceptance/kaiwu-parity-jobs-actual-producer-20261201/pytest
cd /media/data3/dengkw/projects/kaiwu-parity-jobs-actual-producer-20261201/server
TMPDIR=/media/data3/dengkw/acceptance/kaiwu-parity-jobs-actual-producer-20261201/pytest \
HARNESS_TEST_NODE=/media/data3/dengkw/projects/open-claude-code/.runtime/harness-toolchain/node-v24.9.0-linux-x64/bin/node \
HARNESS_TEST_SOURCE=/media/data3/dengkw/projects/open-claude-code/.runtime/third_party/deepseek-harness \
python -m pytest tests/test_harness_native_jobs_producer.py -q
```

失败关闭：设置了 `HARNESS_TEST_NODE`/`HARNESS_TEST_SOURCE` 但路径、tsx、tsconfig、CLI 或 Python SDK 缺失/被改动时，测试直接失败，不静默降级。没有这两个变量时按仓库既有约定 skip。

测试文件内的静态边界与 `test_test_only_producer_is_explicit_isolated_and_unavailable_by_default` 一起运行，覆盖生产 profile 不引用 fixture、fixture 不暴露 RPC/工具、child 不 import 网络/子进程/文件 API、严格 receipt 接受真实运行中投影。

## 5. 证据边界

1. **进程范围**：`StopProof` 只覆盖本测试捕获的 owned fixture incarnation，`covers_all_writers=False`；不是主机/部署级静默证明，不覆盖其他会话、其他宿主或产品 writer。
2. **Linux 限定**：精确身份依赖 `/proc/<pid>/stat`、`/proc/<pid>/cmdline` 和 boot id；非 Linux 直接 skip。没有 cgroup、PID namespace、systemd、ptrace、eBPF 或内核审计。
3. **PID 复用**：`PID_REUSED` 只证明旧 incarnation 消失，不证明新 PID 属主；测试从不向未验证 token 的 PID 发信号。
4. **宿主重启**：内存中的 runtime/process 身份和 proof 随进程消失；本切片不做跨宿主恢复或自动 claim 释放。P2-003aa/ad 的 active 行仍以冲突阻断后续 claim。
5. **跨宿主释放**：明确保持 blocked；job 状态、空注册表、时间、PID、开关变化都不释放 durable claim。只有同一 runtime 的 `owned_process` 精确退出证明才释放。
6. **fixture 的 teardown 反例**：如上所述，宿主 teardown 故意留下 detached child，以证明“结算状态不是资源释放”；这不是可上线的 producer 合同。生产 producer 仍需实现同步取消、释放资源、等待终止和审批/幂等/租户接线，本切片不提供该端点。
7. **真实模型路径**：没有发送 prompt、没有读取模型输出；loopback recorder 只用来证明 0 次模型请求。真实 Harness 的 `initialize`/`resume_session` 和无 prompt 的空闲状态读取是原生产路径。
8. **同宿主并发**：测试直接调用 `SessionActor.ensure_runtime`/`runtime.native_state` 预热点以消除 job 启动与 RPC 的时序竞态；HTTP 用例仍走产品 `native_state_command` 的授权、回执校验和关闭。多步状态轮询刻意绕过 `native_state_command` 的“一次读取后关闭”包装，但每次读取仍是真实官方 RPC。
9. **测试基础设施**：测试进程启用 `PR_SET_CHILD_SUBREAPER` 仅为了确定性回收被 reparent 的 fixture child；它不 reaping `-1`，只对已捕获 identity 的 PID 调 `waitpid(pid, WNOHANG)`。
10. **未上线**：没有生产配置、部署、迁移、模式切换、客户数据或生产服务访问；worker 未运行测试（本环境只有 Edit/Glob/Grep/Read/Write，无 Bash），总控须用上面的固定入口独立执行。

## 6. 复现与判定

- 通过：4 个端到端用例 + 1 个静态/默认边界用例全部通过；每个用例 `len(requests)==0`；fixture child 最终 `evaluate_stop_proof` proven；无残留进程。
- 失败关闭：任何宿主/Python SDK/Node/tsx 缺失、profile 注入形状异常、外部 job 被读取、空列表被当成退出证据、job 状态释放 claim、或 child 未精确退出，都应使对应断言失败，而不是 skip 或返回空成功。
- 未验证：真实生产 producer 接线本身。若要上线，下一步必须先实现显式的、受审批和幂等约束的 job 启动入口，并让 owner 作用域、取消和精确退出证明复用本测试验证过的官方注册表语义；在此之前保持生产禁用。
