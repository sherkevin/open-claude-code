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
| 缺口描述收窄 | 3 行（CAP-003 / CAP-004 / CAP-005） |
| 完整等价且已验收 | **0 / 18** |

分布与基线逐项一致：partial 9、analogue_only 7、absent 1、unknown 1；证据等级 A/B/C/D/E = 0/8/3/7/0。

## 4. 三条缺口收窄，全部来自同一份代码

CAP-003 / 004 / 005 的收窄不是三件独立进展，而是 D01 一个文件（`server/app/huawi_aggregate_receipt.py`，首提交 `017ce97`，2026-11-28）带来的连带效果。

| ID | 新增证据 | 收窄了什么 | 仍缺什么 |
|---|---|---|---|
| CAP-003 | `_request:34` 逐键校验 dataset/select/filters/group_by/order_by/page/rows/include_total 七键 | 有一条精确的请求形状合同 | 只覆盖计数一条路径；无全 dataset 发布字段合同；无统一 describe/query/call 面 |
| CAP-004 | `project_count_receipt:71` 对无过滤/无分组/无排序/page=1 的 count 与 count_distinct 严格绑定（别名唯一、一行、0..2^53-1 整数、零计数合法） | 无分组计数有了可判定的合同 | 分组聚合仍无合同（`count_receipt_absence:227` 回 `grouped_count_requires_grouped_result_contract`）；分页完整性无枚举证明 |
| CAP-005 | `count_receipt_absence:197` 输出 `huawi-count-receipt-absence/v1` 固定原因码，且不产卡 | 多了一种可判定的响应形状 | 分组聚合响应合同未证 |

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

### 5.3 基线漏登了两个当时已存在的模块

| 模块 | 首提交 | 基线 `2c330bf` 时是否存在 | 基线是否登记 |
|---|---|---|---|
| `server/app/message_queue.py` | `a38191c` 2026-11-15 | **存在** | 未登记 |
| `server/app/kaiwu_platform_export.py` | `834a764` 2026-11-22 | **存在** | 未登记 |
| `server/app/huawi_aggregate_receipt.py` | `017ce97` 2026-11-28 | 不存在（晚于 16:33 快照） | 不适用 |
| `server/app/huawi_matrix_projection.py` | `2b33de5` 2026-11-29 | 不存在 | 不适用 |

这四个模块在 `capability-map.md` 与 `capability-map.json` 中命中数均为 0。前两个是**基线漏扫**，后两个是**基线之后新增**——两种性质不同，不能一并说成“新增能力”。

## 6. 附录：18 行分母未覆盖的对象

分母冻结才能跨期比较，因此以下对象一律不进分母，只在此登记。

| 对象 | 证据 | 性质 |
|---|---|---|
| `huawi-matrix-projection/v1` | `huawi_matrix_projection.py:478` 字面量、`:531 matrix_receipt_metadata`、`runtime.py:155` 调用；首提交 `2b33de5`（2026-11-29） | **基线之后新增**，18 行未覆盖 |
| `huawi-count-receipt-absence/v1` | `huawi_aggregate_receipt.py:197` | 基线之后新增，同上 |
| `message_queue`（会话内排队派发） | `message_queue.py:26 MessageQueue`；首提交 2026-11-15 | **基线漏登**，非新增 |
| `kaiwu_platform_export`（设备→管理员一次性交接） | `kaiwu_platform_export.py:99 create_kaiwu_platform_export_router`；首提交 2026-11-22 | **基线漏登**，非新增 |

矩阵投影是继 count receipt 之后第二条 canonical 投影路径，运行时在 count 投影返回空后回落调用它（`runtime.py:150-158`）。它没有对应的 CAP 行，说明 18 行分母本身已经落后于代码——这是方法学问题，必须在下次基线重建时处理，不能塞进某一行的证据里。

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

TODO 第 3 项（真实客户 MCP 地址/鉴权/工具清单/样本/基线未取得）仍是唯一的验收阻塞项，本次重评没有改变它。

## 9. 本文件不主张的东西

- 不主张任何一行达到“完整等价 + 已验收”。
- 不主张代码存在等于可运行；本次未执行任何测试。
- 不主张 18 行是客户能力的完整清单——第 5.3、6 节已证明分母本身落后于代码。
- 不把 E05 结果卡导出改记为 CAP-017 的替代交付；若要拿它去和客户谈验收口径，必须单独立项，不能改动 `absent` 状态。
