# 华微（HW-027a）能力重评分 — 2026-12-01

**核心判断：18 行全表重评后，覆盖状态变化 0 行、证据等级变化 0 行、“完整等价 + 已验收”仍是 0/18；11-28 之后两天的工作全部落在“把已有的部分实现做扎实”，没有产生任何一行新的等价能力。同时查出基线记录本身的三处缺陷，其中一处使基线提交号无法解析。**

本文件是 [`capability-map.md`](capability-map.md)（2026-11-28 基线）的重评记录，不替代它。基线按原样保留，以便跨期比较。

## 1. 方法与边界

| 项 | 值 |
|---|---|
| 分母 | 冻结 18 行，CAP-001..018，与基线一致 |
| 基线 | 2026-11-28 `capability-map.md`，base `2c330bfd9a05bce9ca16b01fa46ba31af2c8da7a` |
| 核对 ref | `68988c6`（`main`，2026-12-01） |
| 覆盖状态口径 | partial / analogue_only / absent / unknown |
| 证据等级口径 | A–E，沿用基线第 2 节定义 |
| 评分方式 | 只读静态对照：读代码、`git log`、`git grep`；**未运行任何测试** |
| 评分人 | 第二席位（`auto` 权限、只读），历史检索类待核项由 lead 补齐 |

**评分纪律：** 代码存在、函数可导入、文档写了合同，都不等于已运行或已生产验收。本次重评只判断“证据是否比 11-28 更充分”，不判断“能力是否可用”。

## 2. 全表 18 行

| ID | 能力 | 基线 状态/等级 | 本次 状态/等级 | 相对 11-28 |
|---|---|---|---|---|
| CAP-001 | tmk-parity | unknown / D | unknown / D | 无变化 |
| CAP-002 | domain-routing | analogue_only / D | analogue_only / D | 无变化 |
| CAP-003 | mcp-query-boundary | partial / B | partial / B | 缺口收窄 |
| CAP-004 | query-completeness | partial / B | partial / B | 缺口收窄（最大） |
| CAP-005 | response-contract | partial / B | partial / B | 缺口收窄 |
| CAP-006 | MCP-direct type skill | analogue_only / D | analogue_only / D | 无变化 |
| CAP-007 | all-service-tool-binding | analogue_only / D | analogue_only / D | 无变化 |
| CAP-008 | mes-tool-binding | analogue_only / D | analogue_only / D | 无变化 |
| CAP-009 | system-manual-qa | analogue_only / D | analogue_only / D | 无变化 |
| CAP-010 | trusted channel/identity resolver | partial / B | partial / B | 无变化 |
| CAP-011 | proxy allowlist/dedup/describe 兼容 | partial / B | partial / B | 无变化 |
| CAP-012 | identity/session metadata cache | analogue_only / C | analogue_only / C | 无变化 |
| CAP-013 | batch metric 完成/停止 | analogue_only / C | analogue_only / C | 无变化 |
| CAP-014 | describe 发现/详情 | partial / B | partial / B | 无变化 |
| CAP-015 | query | partial / B | partial / B | 无变化 |
| CAP-016 | call（仅发现） | partial / B | partial / B | 无变化 |
| CAP-017 | report-export 依赖 | absent / D | absent / D | 无变化 |
| CAP-018 | 写入/提醒/外部消息 | partial / C | partial / C | 无变化 |

## 3. 净结果

| 维度 | 结果 |
|---|---|
| 覆盖状态变化 | **0 行** |
| 证据等级变化 | **0 行** |
| 缺口描述收窄 | **4 行**：CAP-003 / 004 / 005（同一份 D01 代码）+ CAP-009（措辞修正，见 4.1） |
| 完整等价且已验收 | **0 / 18** |

分布与基线逐项一致：partial 9、analogue_only 7、absent 1、unknown 1；证据等级 A/B/C/D/E = 0/8/3/7/0。

## 4. 三条缺口收窄，全部来自同一份代码

CAP-003 / 004 / 005 的收窄不是三件独立进展，而是 D01 一个文件（`server/app/huawi_aggregate_receipt.py`，首提交 `017ce97`，2026-11-28）带来的连带效果。

| ID | 新增证据 | 收窄了什么 | 仍缺什么 |
|---|---|---|---|
| CAP-003 | `_request:34` 逐键校验 dataset/select/filters/group_by/order_by/page/rows/include_total 七键 | 有一条精确的请求形状合同 | 只覆盖计数一条路径；无全 dataset 发布字段合同；无统一 describe/query/call 面 |
| CAP-004 | `project_count_receipt:71` 对无过滤/无分组/无排序/page=1 的 count 与 count_distinct 严格绑定（别名唯一、一行、0..2^53-1 整数、零计数合法） | 无分组计数有了可判定的合同 | 分组聚合仍无合同（`count_receipt_absence:227` 回 `grouped_count_requires_grouped_result_contract`）；分页完整性无枚举证明 |
| CAP-005 | `count_receipt_absence:197` 输出 `huawi-count-receipt-absence/v1` 固定原因码，且不产卡 | 多了一种可判定的响应形状 | 分组聚合响应合同未证 |

### 4.1 CAP-009 的缺口描述修正（状态与等级不变）

第二批次之后又补查到一个直接影响 CAP-009 措辞的模块：`server/app/manual_knowledge.py`（首提交 `d5a808c`，2026-11-30，**基线之后新增**）。

| 项 | 实读 |
|---|---|
| `ApprovedManual` | `:16`，只接受已批准的手册修订（`kb_id`/`document_id`/`version`/`sha256`） |
| `lookup_manual` | `:170`，离线规程查找 |
| `_missing_guidance` | `:92`，无答案时的固定处理分支 |
| 接线情况 | **全仓无运行时引用**：除自身与 `server/tests/test_manual_knowledge.py`、`test_manual_knowledge_boundaries.py` 外，没有任何路由或工具注册它；模块 docstring 明确"not registered as a workspace tool and never creates a public source card" |

因此缺口描述从"平台侧只有 `skills.py:assistant_skills` 那种返回 Skill 说明"改为：

> 平台侧已有离线规程查找的实现与两份测试（`manual_knowledge.py:170 lookup_manual`），但按设计不注册为工作区工具，全仓无运行时接线；CAP-009 仍卡在客户源资产（MI-007：system-manual-qa 的 SKILL.md 与知识来源）未恢复。

**状态与等级不动**：仍是 `analogue_only` / `D`。平台侧更像，不等于更等价——这一条正是本次重评要防的那个误判。

### 4.2 CAP-005 的缺口再精确一层（状态与等级不变）

补读 `server/app/evidence.py` 后，CAP-005 原缺口"纯文本 SDK 回调不解析为原始回执"不准确。

| 事实 | 证据 |
|---|---|
| SDK 展平的文本**会被解析** | `evidence.py:68 mcp_payloads` docstring：`the native SDK may flatten those blocks to {"content": "{...JSON...}"}`；实现里对字符串做 `json.loads`，带深度 6 / 128 节点 / 512KB 上限 |
| 但只用于证据/来源登记 | 产物交给 `evidence.py:255 register_mcp`，没有进入结果卡生成 |
| 结果卡仍只来自结构化 MCP 结果 | `evidence.py` 与 `sdk_business_bridge.py` 都不构造 `business-result/v1` |

修正后的缺口表述：

> SDK 展平的结构化内容会被解析，但只用于证据/来源登记（`evidence.mcp_payloads`），不用于生成 `business-result/v1` 结果卡；结果卡仍只来自结构化 MCP 结果。

同时确认 `sdk_business_bridge.py` **不**解析回调文本，方向相反：docstring 写 `rather than interpreting flattened SDK callback text`，`create_servers` 走真实 MCP 调用 + 执行前重检。CAP-005 仍是 `partial` / `B`。

### 4.3 source_ids 的条数上限：9 处，D02 只覆盖 1 处

条数上限不是一个分界点，而是散在 4 个模块、共 9 处——8 处 30 条、1 处 40 条——且全部静默。下表 8 行，第 7 行含两个位置。判断影响要分两个正交的维度：**这个上限能不能真的触发**，以及**取前 N 条发生在合法性判断与去重之前还是之后**。

| # | 位置 | 被截的是 | 能触发吗 | 截断顺序 | 影响面 | D02 |
|---|---|---|---|---|---|---|
| 1 | `runtime.py:98-101`（D02 前为 `:85`） | 完成事件的 `source_ids` | **能**（首次截断） | 先校验后截 ✅ | **回执缺失**：经 `runtime.py:164` 传给 `project_business_result`，结果卡来源跟着少 | **是，已合入 `83127a6`** |
| 2 | `business_results.py:220` | 结果卡输出前的最后过滤 | 上游已限 30，实际打不到 | 先过滤后截 ✅ | 仅输出层 | 否 |
| 3 | `harness_tools.py:410` | 喂给 count / matrix 回执的来源 | 打不到：`register_mcp` 已返回 ≤30 | 无过滤谓词 | **回执缺失** | 否 |
| 4 | `evidence.py:262` | 哪些来源被**注册成 evidence 行** | **能**（直接读原始 MCP 结果） | **先截后过滤 ❌** | **永久丢失**：没注册就没有 ID，之后连引用都无从谈起 | 否 |
| 5 | `evidence.py:264` | 同一列表再切一次 | 打不到：`:262` 已裁到 ≤30 | — | 冗余切片，无独立影响 | 否 |
| 6 | `evidence.py:349`（经 `:289 _bounded_source_ids(limit=30)`） | 从 `tool.completed` 事件逐条回读的 `source_ids` | 上游已限 30，实际打不到 | 先校验后截 ✅ | 二次闸门，见下 | 否 |
| 7 | `workflows.py:1110` / `:1118` | 工作流层的来源提取与去重 | **能**（直接读原始工具输出） | **先截后过滤 ❌** | 仅分析层（另有 `:1115` 的 `value[:40]`） | 否 |
| 8 | `evidence.py:379` | 从 MCP 结果里按列表逐项找 `source_id` | **能**（阈值 40，不是 30） | **先截后过滤 ❌** | **永久丢失**：结果经 `runtime.py:582` 进 `trusted_sources`，没被找到就没有 ID，之后连引用都无从谈起 | 否 |

**"先取前 N 条、之后才做合法性判断或去重"是比"截断"更严重的一类缺陷，共 4 处**：`evidence.py:262`、`evidence.py:379`、`workflows.py:1110`、`workflows.py:1118`。它们不计入"超过上限才丢"：前 N 条里只要有非法项或重复项，合法且唯一的来源在**总数远低于上限**时也会丢。按缺陷形状而不用编号来陈述，是因为编号会随新发现变动，而形状客户拿代码一核就能对上。

| 位置 | 具体怎么丢名额 |
|---|---|
| `evidence.py:262-266` | 先 `[:30]` 再校验；非法项 `continue` 丢掉，名额不回补 |
| `evidence.py:267-270` | `self.register()` 在去重判断**之前**执行：重复来源已经写库、随后被跳过，名额同样不回补 |
| `workflows.py:1110` | `sources[:30]` 先截，再 `if isinstance(item, dict)` 过滤 |
| `workflows.py:1118` | `found[:30]` 先截，再按 digest 去重 `continue` |
| `evidence.py:379` | 每个列表先 `[:40]` 再逐项遍历；第 41 项起的合法 `source_id` 根本不会被看到 |

**正确的写法在同一文件里就有现成样板**：`evidence.py:289 _bounded_source_ids` 是"校验 → 去重 → 数到上限才 break"，`:262` 的循环照它改即可；`business_results.py:219-220` 与 `runtime.py:94-102` 也是先过滤后截的正确顺序。

**同一个 `evidence.py` 里还有一处反向做法：** `:320` 以 `limit=None` 调用同一个 helper，注释写明"单个工具事件有界，聚合账本不应在后续 web 结果有机会入选前就截断"。即事件回读路径**故意不截**（`:320`），逐事件解析路径**默认截 30**（`:349`）。两套相反的选择并存，客户问起必须一并解释。

关于 #6 的性质：`_bounded_source_ids` 是**逐事件**应用的，跨事件的 `ids` 累加不受限，所以它不是"聚合账本被砍 30"，而是"任何单个事件携带超过 30 条时，第 31 条起在累加前就没了"。当前被 #1 挡住；风险在于**两处上限耦合**——放宽一处而不同步另一处，来源仍会静默丢。

客户问"来源会不会丢"，准确回答是：**不会报错。凡是在"取前 N 条"之后才做合法性判断或去重的写法都会丢，共 4 处**——`evidence.py:262`、`evidence.py:379`、`workflows.py:1110`、`workflows.py:1118`。**其中 `evidence.py:262` 与 `evidence.py:379` 通向永久账本，丢了再也找不回**；另两处至少在同一份输出里还有迹可循。另有不同性质的一处：`evidence.py:267` 的 `register()` 在去重判断之前执行，重复来源已写库又被剔除，库与返回值不一致。其余上限今天打不到，但它们是耦合的备份闸门，不能当成"已经安全"。

D02 已于 2026-12-01 合入 main（`83127a6`）：`tool_result_metadata` 新增 `result_facts["source_ids_truncated"]`，第 1 处从此可判定。其余 8 处仍是静默截断，D02 的 HANDOFF 已逐条登记其 `file:line`、行为、能否触发与影响面；是否统一处理另立项目，不在本次范围。

**D02 之后仍存在的一处同形盲区（评审注记，未修）：** `run.stage` 事件的 `source_count` 取自 `runtime.py:629` 的 `len(sources)`，而 `result_facts` 里的 `source_count` 取自 `:103` 的 `len(source_ids)`。两个量同名、含义不同，且都被 30 条挡住——只看 `run.stage` 的调用方仍然分不清「正好 30」与「31 条丢了一条」。可判定的信号只存在于 `tool.completed` 上，而 `run.stage`（`:627`）先于它（`:630`）发出。修它要改动 `run.stage` 的事件形状，属于独立变更，不在 D02 范围内。

## 5. 基线记录的三处缺陷

重评过程中发现，比“哪一行升级”更值得注意的是基线本身的可核验性。

### 5.1 基线提交号在 3 处记录中有 2 处不可解析

| 文件 | 记录的 base | 是否可解析 |
|---|---|---|
| `capability-map.md:5` | `2c330bfd9a05bce9ca16b01ba46ba31af2c8da7a` | **否**：`git cat-file` 报 `could not get object info` |
| `capability-map.json:7` | `2c330bfd9a05bce9ca16b01ba46ba31af2c8da7a` | **否**：同上 |
| `result-display.md:5` | `2c330bfd9a05bce9ca16b01fa46ba31af2c8da7a` | 是 |

两者只差一个字符（第 24 位 `b` / `f`）。正确提交为 `2c330bfd9a05bce9ca16b01fa46ba31af2c8da7a`（2026-11-28 16:33:52 +0800）。本次已按 `result-display.md` 与 `git rev-parse` 的实际值改正前两处，改动仅此一个字符。

### 5.2 `capability-map.json` 的 64 处行号已失配，且自检抓不到

- `"line":` 字段共 **64** 处，全部是 11-28 的数字，之后未回写。
- 实测位移：`RESULT_FACT_KEYS` 88→90、`enforce_model_result_budget` 135→155、`MCPBusinessTool` 283→514、`build_mcp_tools` 401→658。
- 它自带的 `reference_integrity_command` 只断言“文件存在”和“符号名出现在文件里”，**不比对行号**，所以会一直通过。
- 结论：引用 JSON 的 `line` 一律按“11-28 快照”理解；本文件的行号取自 `68988c6` 实读，两者不要混用。

### 5.3 基线表的穷举性不成立：5 个漏扫，4 个新增

`server/app` 共 **137** 个 `.py` 模块，基线表实际引用 **22** 个（`capability-map.json` 的 64 条 `platform_implementation` 去重后 23 个文件，其中 1 个是 `.md`）。逐一核对未引用模块后，与能力相关的有 9 个：

| 模块 | 首提交 | 基线 `2c330bf` 时 | 性质 |
|---|---|---|---|
| `server/app/message_queue.py` | `a38191c` 2026-11-15 | **存在** | 基线漏扫 |
| `server/app/evidence.py` | `30615ce` 2026-11-06 | **存在** | 基线漏扫 |
| `server/app/capability_receipts.py` | `f3f8807` 2026-11-14 | **存在** | 基线漏扫 |
| `server/app/kaiwu_platform_export.py` | `834a764` 2026-11-22 | **存在** | 基线漏扫 |
| `server/app/conversation_schedules.py` | `834a764` 2026-11-22 | **存在** | 基线漏扫 |
| `server/app/huawi_aggregate_receipt.py` | `017ce97` 2026-11-28 | 不存在（晚于 16:33 快照） | 基线后新增 |
| `server/app/sdk_business_bridge.py` | `017ce97` 2026-11-28 | 不存在 | 基线后新增 |
| `server/app/huawi_matrix_projection.py` | `2b33de5` 2026-11-29 | 不存在 | 基线后新增 |
| `server/app/manual_knowledge.py` | `d5a808c` 2026-11-30 | 不存在 | 基线后新增 |

**基线表引用 22 / 137 个模块，穷举性未经证明；已知漏扫 5 个，是否还有未发现的不作保证。** 这是本次重评对客户侧最有价值的一条：它解释了为什么"18 行 0 升级"不等于"平台没变化"，也解释了为什么现在还不能报进度——分母本身就不是一个可核验的完备集。

漏扫与新增是两种不同性质：漏扫说明基线的扫描方法有缺口，新增说明代码在基线之后继续演进。两者不能合并叙述。

接线情况也不一致，不能一概而论：

| 模块 | 运行时接线 | 证据 |
|---|---|---|
| `evidence.py` | 有 | `main.py:253` 导入、`:255 include_router` |
| `capability_receipts.py` | 有 | `capability_execution.py:29` 导入、`:134 claim_approval_receipt`、`:139 verify_approval_receipt` |
| `sdk_business_bridge.py` | 有 | `runtime.py:681` 导入、`:684 servers.update(create_servers(...))` |
| `manual_knowledge.py` | **无** | 全仓只被两份测试引用，见 4.1 |

## 6. 附录：18 行分母未覆盖的对象

分母冻结才能跨期比较，因此以下对象一律不进分母，只在此登记。

| 对象 | 证据 | 性质 |
|---|---|---|
| `huawi-count-receipt-absence/v1` | `huawi_aggregate_receipt.py:197`；首提交 `017ce97` | 基线后新增 |
| `huawi-matrix-projection/v1` | `huawi_matrix_projection.py:478` 字面量、`:531 matrix_receipt_metadata`、`runtime.py:174` 调用；首提交 `2b33de5` | 基线后新增 |
| `sdk-business-bridge` | `sdk_business_bridge.py`；首提交 `017ce97` | 基线后新增 |
| 离线规程查找 | `manual_knowledge.py:170 lookup_manual`；首提交 `d5a808c` | 基线后新增（CAP-009 邻近，见 4.1） |
| `message_queue`（会话内排队派发） | `message_queue.py:26 MessageQueue`；首提交 `a38191c` | **基线漏扫** |
| `kaiwu_platform_export`（设备→管理员一次性交接） | `kaiwu_platform_export.py:99 create_kaiwu_platform_export_router`；首提交 `834a764` | **基线漏扫** |
| `conversation_schedules`（定时跑会话） | 首提交 `834a764`；不向任何人生成提醒或外部消息 | **基线漏扫**（CAP-018 邻近，结论不变） |
| `evidence` / `capability_receipts` | 首提交 `30615ce` / `f3f8807` | **基线漏扫**；是否构成 CAP-003/005 的新证据待读 |

矩阵投影是继 count receipt 之后第二条 canonical 投影路径，运行时在 count 投影返回空后回落调用它（`runtime.py:169-177`）。它没有对应的 CAP 行，说明 18 行分母本身已经落后于代码——这是方法学问题，必须在下次基线重建时处理，不能塞进某一行的证据里。

## 7. CAP-017 与 CAP-018：三个“名字像、实际不是”的陷阱

### CAP-017 report-export — 仍 absent / D

| 容易被误认的东西 | 实际是什么 | 能否算 CAP-017 |
|---|---|---|
| E05 类型化导出 `businessResultExport.ts:236 businessResultXLSX` | 结果卡导出：输入 `business-result/v1` 载荷，输出单表 xlsx/csv | **不能**，这是把一张结果卡存成表格，不是报表生成 |
| `conversation_export.py:141 create_conversation_export_router` | 会话 Markdown/ZIP 导出 | 不能（基线已标 `not_equivalent`） |
| `kaiwu_platform_export.py:99 create_kaiwu_platform_export_router` | docstring 实为“设备到已登录管理员的一次性接入交接” | 不能，与报表无关 |

原始制品 `services/http-adapter/report-export.cjs`、`portable-runtime.cjs` 仍未恢复，等级维持 D。

### CAP-018 写入/提醒/外部消息 — 仍 partial / C

| 邻近物 | 实读 | 与 CAP-018 的差别 |
|---|---|---|
| `message_queue.py:26 MessageQueue` | 面向助手的持久 FIFO 草稿队列，按 `conversation_id` 派发成下一次 run | 是“人→助手”的排队，不是“平台→人”的提醒或外发 |
| `message_queue.py:68` `schedule-` 前缀 | 定时启动（`SCHEDULE_NOT_DUE`） | 是“定时跑一次会话”，不是“按规则向人发提醒” |

全仓检索 `remind|notif|webhook|smtp|webchat`，`server/app` 命中 96 处，逐一看过后全部属于两类：Harness 的 `notification`（SDK 事件订阅）与审批/诊断类的内部通知，**没有面向人的提醒规则、发送器或投递回执**。缺口不变。

## 8. 对客户侧的含义

| 说法 | 是否成立 |
|---|---|
| “这两天又合了不少代码，复刻进度应该更高了” | **不成立**：18 行里 0 行升级 |
| “平台能力已经在稳步逼近原生” | 只在“把已有部分实现做扎实”这一层成立，不构成等价证明 |
| “复刻进度可以靠内部迭代解释” | **不成立**：只能靠拿到真实 MCP 地址、业务样本与基线后逐行验收 |
| “18 行就是客户能力的完整清单” | **不成立**：基线只引用 137 个模块中的 22 个，已确认漏扫 5 个，穷举性未证明 |

TODO 第 3 项（真实客户 MCP 地址/鉴权/工具清单/样本/基线未取得）仍是唯一的验收阻塞项，本次重评没有改变它。

## 9. 本文件不主张的东西

- 不主张任何一行达到“完整等价 + 已验收”。
- 不主张代码存在等于可运行；本次未执行任何测试。
- 不主张 18 行是客户能力的完整清单——第 5.3、6 节已证明分母本身落后于代码。
- 不把 E05 结果卡导出改记为 CAP-017 的替代交付；若要拿它去和客户谈验收口径，必须单独立项，不能改动 `absent` 状态。
