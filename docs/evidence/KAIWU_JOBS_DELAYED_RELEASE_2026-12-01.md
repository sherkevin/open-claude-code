# 同宿主延迟退出证明与精确 claim 释放（P2-003ae）

**结论：** 在 P2-003ad 合并基线上，补上“未证明退出后 claim 永久 active”的缺口。`NativeRuntimeFence` 现在同时保留精确 runtime、`owned_process` 和绑定到该 runtime 的精确 `WriterClaim`；actor 退役后管理器仍持有这份关系。下一次尝试只在同一 runtime 的 `require_process_reaped` 明确通过后释放那笔精确 claim；释放异常或 `stale`/`foreign`/`absent` 结果保留栅栏并以 `NATIVE_JOBS_WRITER_UNRESOLVED` 拒绝创建。仅当管理器释放的是栅栏内同一 claim 且绑定同一 runtime 时，actor 才清理自己的内存状态；旧 claim 不会重绑到 SDK 或新 runtime。未新增表、依赖、supervisor、调度器、job/PTY/shell producer，未做跨宿主自动恢复，未访问生产/客户/模型/网络。测试已编写；本执行环境只有 Edit/Glob/Grep/Read/Write，没有 Bash，工人未运行，总控必须独立执行。未上线。

## 1. 本次范围

| 项目 | 内容 |
|---|---|
| 基线 | 已接受的 P2-003ad 合并主线 |
| 改动代码 | `server/app/runtime.py`：`NativeRuntimeFence.claim`、`SessionActor.ensure_runtime`/`_reconcile_fenced_claim`/`_fence_native_runtime`、`RunManager.fence_native_runtime`/`require_native_runtime_clear`/新增 `release_native_runtime_fence` |
| 新增测试 | `server/tests/test_native_jobs_delayed_release.py` |
| 复用 | P2-003y 的 `NativeRuntimeFence` 精确进程身份、P2-003z 的关闭证明、P2-003aa 的 `WriterClaim`/`release`、P2-003ad 的 claim 获取顺序 |
| 持久表 | 不新增表、不新增列；继续使用 `native_jobs_writer_admission` |
| 产品行为 | 默认/legacy 与 SDK 不变；仅 durable 父 runtime 的未证明关闭路径增加延迟精确释放 |
| 明确不做 | 跨宿主/重启自动恢复、PID/时间/空注册表/开关证明、未知进程或未接管 claim 释放、recover/expire/takeover/force_release、job/PTY/shell producer、新依赖、模型/网络/生产访问 |

## 2. 状态关系

```mermaid
flowchart TD
    A["SessionActor<br/>durable_claim + durable_runtime"] -->|close 无法证明退出| F["RunManager fence<br/>runtime + owned_process + exact claim"]
    A -->|actor 退役| G["actor 内存消失"]
    F -->|同一 runtime 的 owned_process 证明通过| R["release_native_runtime_fence<br/>仅释放栅栏内 exact claim"]
    R -->|released| P["移除栅栏<br/>下一次 ensure_runtime 重新 claim 下一代"]
    R -->|异常 / stale / foreign / absent| K["保留栅栏 + 行 active<br/>NATIVE_JOBS_WRITER_UNRESOLVED，拒绝创建"]
    F -->|证明 false / async / 身份替换 / process 为空| K2["保留栅栏 + 行 active<br/>EXECUTION_RUNTIME_UNCLEAN，拒绝创建"]
    F -->|宿主重启/新管理器| N["无内存栅栏和 proof<br/>active 行以 CONFLICT 阻断"]
```

关键点：

- **关系随 actor 退役存活。** claim 只在 `durable_runtime is runtime` 时进入栅栏；未知进程、未接管 claim（取消后未 adopted）和 legacy/SDK runtime 的 `claim` 恒为 `None`。
- **证明与释放同一身份。** `release_native_runtime_fence` 在写库前重新调用 `fence.proven_exited()`，它要求 `runtime.owned_process is fence.process` 且该 runtime 自己的 `require_process_reaped()` 同步返回 `None`/`True`。
- **失败即保留。** 任何异常或非 `released` 结果都不移除栅栏，后续尝试继续在 factory/connect 之前失败；同一证明仍成立时允许精确重试。
- **只对同一 claim 对账。** `_reconcile_fenced_claim` 要求 `released is fence.claim`、`actor.durable_claim is fence.claim` 且 `actor.durable_runtime is fence.runtime`，否则不改内存状态，避免旧 claim 授权新 runtime。

## 3. 释放条件与反例

| 场景 | 结果 |
|---|---|
| 同一 runtime 的同一 `owned_process` 证明通过，claim 与行完全一致 | 释放精确 claim，移除栅栏，下一次可 claim 下一代 |
| 证明返回 false / 0 / 异步 / 抛错 / 缺失 | 不释放，保留栅栏，`EXECUTION_RUNTIME_UNCLEAN` |
| 证明期间 `owned_process` 被替换或清空 | 不释放，保留栅栏，`EXECUTION_RUNTIME_UNCLEAN` |
| `owned_process is None`（未知进程） | 不可证明，永不释放 |
| 释放抛错 | 保留栅栏，`NATIVE_JOBS_WRITER_UNRESOLVED`，零 factory |
| 释放返回 `stale` / `foreign` / `absent` | 保留栅栏，`NATIVE_JOBS_WRITER_UNRESOLVED`，零 factory |
| actor 退役后同一 runtime 才证明退出 | 管理器释放其保留的精确 claim，新 actor claim 下一代 |
| 同一 actor 重试 | 证明通过并释放后，仅清空同一 claim/runtime，再 claim 下一代 |
| 宿主重启/新管理器 | 无内存栅栏和进程身份；active 行以 `NATIVE_JOBS_WRITER_CONFLICT` 阻断 |
| 仅切换配置开关、时间流逝、空注册表 | 不作为证明，不释放 |
| SDK/新 runtime | 旧 claim 不重绑；只有证明释放后的下一代 claim 属于实际取得它的 runtime |

## 4. 兼容性

| 场景 | 行为 |
|---|---|
| 无 claim 的普通栅栏 | `require_native_runtime_clear` 证明通过即移除，行为与 P2-003y/z 一致 |
| 正常证明关闭（未失败） | 仍由 `_close_runtime` 的 `_release_durable_claim` 释放，无栅栏 |
| legacy / 未迁移 / SDK | 无 claim，栅栏 `claim=None`，路径不变 |
| durable 父 runtime 未证明关闭 | 新增延迟精确释放；失败仍 fail closed |
| HarnessChild / 真实 producer | 本切片未触碰，仍按 P2-003ad 拒绝 durable 子进程且无 producer |

## 5. 测试矩阵（已编写，未执行）

| 组 | 覆盖 |
|---|---|
| actor 退役后延迟证明 | 栅栏跨退役保留 exact claim；证明通过后释放并 claim 第 2 代 |
| 同 actor 重试 | 释放后仅清理同一 claim/runtime，重新 claim 并构造 |
| 释放失败后精确重试 | 首次释放异常 → 栅栏/行保留、零 factory；同一证明重试 → 第 2 代 |
| 提交成功但回执丢失 | 行已 released 但调用方见异常 → 栅栏保留；精确重试幂等确认 released 后再 claim 第 2 代 |
| 模糊释放 | `absent` 结果 → `UNRESOLVED`、栅栏保留、零 factory |
| stale/foreign/异宿主 | 篡改 generation/token/host → 拒绝、行仍 active、不误清 actor 状态 |
| false/async/身份变化 | 三种证明均不调用 release、行 active、栅栏保留 |
| 未知进程 | `owned_process=None` 的栅栏永不释放已接管 claim |
| 跨宿主重启 | 新管理器无栅栏，active 行 `CONFLICT`，零 factory |
| 并发重试 | 两个管理器同时重试只产生一个下一代和一个新 factory |
| 正常关闭 | 证明后释放、无栅栏、重开下一代 |
| SDK 切换 | 旧 claim 仅在证明后精确释放，不重绑 SDK；SDK 关闭不推进代次 |

测试使用真实 `Database`（WAL、`BEGIN IMMEDIATE`、独立连接）和注入 runtime；`owned_process` 是进程内不透明对象，不读 PID、不启动真实进程、不调用模型或网络。

## 6. 明确缺口与反例

- **仅同宿主进程内。** 宿主重启后栅栏、runtime 和进程身份一起消失，active 行仍阻断；本切片不提供跨宿主恢复。
- **成功关闭但释放失败仍无栅栏。** 若 `_close_runtime` 已证明退出、随后 `_release_durable_claim` 失败，仍沿用 P2-003ad 的永久 active 行为；本切片只覆盖“关闭当时未证明退出”的栅栏路径。
- **未接管 claim 不进入栅栏。** 取消发生在 claim 提交后、actor 接管前时不释放，栅栏中也没有可释放的 claim。
- **无自动恢复 API。** 没有 `recover`/`expire`/`reset`/`takeover`/`force_release`；stale/foreign 等身份不一致会持续阻断，需另行授权处理。
- **不声称父进程回收子进程。** `require_process_reaped` 的语义由既有 runtime 提供，本切片不扩大。
- **测试未执行。** 工人没有 Bash，以上仅为静态检查；总控必须运行第 7 节命令并独立复验。

## 7. 待总控执行的测试命令

```bash
cd /media/data3/dengkw/projects/kaiwu-parity-jobs-delayed-release-20261201/server
mkdir -p /media/data3/dengkw/tmp-p2-003ae
TMPDIR=/media/data3/dengkw/tmp-p2-003ae \
  /media/data3/dengkw/projects/open-claude-code/.venv/bin/python \
  -m pytest -q tests/test_native_jobs_delayed_release.py
```

联合既有合同、门、生命周期与精确回收回归：

```bash
cd /media/data3/dengkw/projects/kaiwu-parity-jobs-delayed-release-20261201/server
TMPDIR=/media/data3/dengkw/tmp-p2-003ae \
  /media/data3/dengkw/projects/open-claude-code/.venv/bin/python \
  -m pytest -q tests/test_native_jobs_admission.py \
  tests/test_native_jobs_deployment_mode.py \
  tests/test_native_jobs_runtime_gate.py \
  tests/test_native_jobs_writer_lifecycle.py \
  tests/test_native_jobs_delayed_release.py \
  tests/test_harness_jobs_terminal_runtime.py \
  tests/test_harness_jobs_terminal_readonly.py
```

若 venv 路径不同，使用总控已核实的解释器；不要用缺少 pytest 的系统 `python3` 作为结论依据。本次没有执行上述命令，不能据此声称测试通过。

## 总控独立复验（2026-12-01）
原工人09:09:05退出0，实际 deepseek-v4.1-flash-1017 142条assistant；原始六份源码SHA通过。独立专项35/35（18.58秒）exit0。追加真实SQLite反例：将另一个会话的有效claim误绑到已证明退出的本会话围栏，原实现错误释放另一会话active行（exit1）。修订在写入前校验WriterClaim类型及conversation_id一致性，原反例复验1/1（1.13秒）exit0。该反例是合成内存错绑，不代表已发现外部攻击路径。固定官方Harness fcc0ad46、Node24.9.0扩大联合回归已实际启动，待最终退出码；未经完整验收不得合并或上线。
