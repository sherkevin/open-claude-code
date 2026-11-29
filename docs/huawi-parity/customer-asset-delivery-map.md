# 华微 23 项原生资产逐项交付映射（HW-032a）

**核心判断：23 个静态 Skill 名称中，6 项已作为通用只读规则进入候选 SKILL.md 和现有平台代码路径，4 项专域只读必须等真实目录/schema 才能验收，2 项展示能力需要真实数据与运行验收，4 项只是运维资产，2 项仍是未知的 MES/手册，5 项涉及真实导出、提醒或写入且明确禁止执行；没有任何一行达到“客户可见且已真实验收”。**

- 任务：HW-032a，固定基线 `fcdcd4946024dd4d81fc75747cb1f90dcb9179fa`。
- 输入：任务合同 `domain-asset-map/CONTRACT.md`（工作树外，任务授权只读）的 23 个原资产名称与 6 项规则差距、`docs/huawi-parity/capability-map.md`、`docs/huawi-parity/capability-map.json`、`examples/huawi-parity-readonly/SKILL.md`、本工作树当前源码。
- 本任务**没有运行任何测试或命令**，没有访问客户、生产、网络、凭据或 `.runtime`，没有提交或推送。下文是静态核对与待执行验收，不是通过记录。
- 本文件只回答“每个静态名称对应什么客户可见能力、现在做到哪、缺什么、下一步最小验收是什么”。它不重新推导 CAP-001..018 的代码证据，也不补造任何原始 SKILL.md 内容。

## 1. 先看结论：23 项的处置分布

```mermaid
flowchart LR
  S["23 个静态名称"] --> G["6 通用规则已迁移<br/>A01 A05 A08 A09 A10 A13"]
  S --> D["4 专域只读<br/>待真实 schema<br/>A02 A11 A14 A15"]
  S --> V["2 展示专域<br/>A06 A21"]
  S --> O["4 运维资产<br/>A04 A12 A22 A23"]
  S --> U["2 未知<br/>MES/手册<br/>A16 A18"]
  S --> X["5 真实禁止<br/>导出/提醒/写入<br/>A03 A07 A17 A19 A20"]
  G --> R["可先做真实只读同题验收"]
  D --> W["必须等真实目录/schema"]
  V --> R
  O --> N["不进客户功能验收"]
  U --> W
  X --> A["另授权，不执行"]
```

| 主类 | 数量 | 含义 | 本表行 |
|---|---:|---|---|
| G 通用规则已迁移 | 6 | 已写入候选 `SKILL.md` 文本，且有对应平台代码路径；不等于已部署或已真实运行 | A01、A05、A08、A09、A10、A13 |
| D 专域只读待 schema | 4 | 需要真实 dataset、字段、关联和权限才能确认；当前只有通用非替换规则 | A02、A11、A14、A15 |
| S 展示专域 | 2 | 前端已有展示代码，但没有客户看板/报表级验收；不得把图当取数 | A06、A21 |
| O 运维资产 | 4 | 不是客户功能；不新增、不重启、不扩权 | A04、A12、A22、A23 |
| U 未知 MES/手册 | 2 | 名称存在但实际工具/知识库未恢复，不能推断 | A16、A18 |
| X 真实禁止动作 | 5 | 导出、提醒、写入或持久规则变更；没有另行授权就不执行 | A03、A07、A17、A19、A20 |

主类按“最接近客户交付的处置”归类；兼类在行内标注，不重复计数。23 个名称中带有 `xiaoguanbao-` 的项省略该前缀，名称来自任务合同，不按名称推断已授权。

## 2. 全局实现与配置状态（所有行共用）

| 项目 | 当前事实 | 证据边界 |
|---|---|---|
| 仓库代码 | 基线 `fcdcd49` 已包含通用只读链、严格非分组计数投影、矩阵投影、运行时结果卡接线、前端结果卡、知识库、定时任务、高风险审批和插件登记 | 只证明代码存在；本任务未运行测试 |
| 部署 | **新代码未部署**；部署 commit 未确认 | 健康检查 HTTP 200 只返回状态，不能证明版本 |
| 现有账号 R3 | 文档记录 2026-11-28 已创建私有 R3 助手和 Skill，内容与所有权回读核验；连接只允许 `describe`/`query`，自动批准为空，`call` 未授权 | 配置存在不等于真实问答；**没有实际 R3 运行**；账号 Skill 为 rev2，早于最新规则文本 |
| 真实客户数据 | 未接触；所有示例和测试均为合成 | 不得把合成通过写成客户效果 |
| 导出/提醒/写入 | 没有客户授权；本任务不执行 | 审批通过不等于消息已发送，也不等于客户启用写入 |

## 3. 23 行逐项交付映射

状态简写：`已接线`=仓库代码路径存在但未部署；`候选`=只有文本或合成候选；`无`=本仓库未发现对应实现。每行“最小验收”都是下一步待执行动作，不是已完成结果。

| # | 原资产名（省略前缀） | 主类 | 客户可见能力 | 当前开物实现 / 配置 | 可复用平台 API | 缺失证据 / 依赖 / 授权 | 最小下一步验收 |
|---|---|---|---|---|---|---|---|
| A01 | tmk-parity | G | 用统一问数入口查业务数据；旧 tmk 工具名由新版 `describe`/`query` 取代 | 未发现 `tmk` 代码；通用只读链为 `MCPBusinessTool` → `count_receipt_metadata` / `matrix_receipt_metadata`；仓库已接线、未部署；R3 只配置 `describe`/`query`，无真实问答 | `mcp_tools.MCPBusinessTool.invoke`；`huawi_aggregate_receipt.count_receipt_metadata`；`huawi_matrix_projection.matrix_receipt_metadata`；`business_results.project_business_result` | 真实同题回执；部署 commit；图表/导出/提醒需分项另验；HTTP 200 不是业务成功 | lead 在隔离 R3 用同一真实问题跑一次 `describe`/`query`，保存原始 `structuredContent` 与请求标识；断言 COUNT 零、空、失败分开，未写入、未导出 |
| A02 | sys-option-query | D | 查询用户明确要求的已授权系统参数，只看非敏感字段 | 未发现系统参数专用数据集或工具；只有通用 `describe`/`query`；仓库无字段白名单；无真实目录 | `mcp_tools` 的 `describe`/`query` 路径；`tool_constraints.validate_arguments`；`read_only_tools.validate_confirmation` | 实际数据集/工具；非敏感字段清单；字段权限与脱敏规则；不得试读认证配置 | 先只做真实 `describe` 关键词检索，不读取字段值；目录无该数据集或字段含凭据/认证 → 记录不可用并停止；有则需 lead 明确授权字段后再做一次只读 COUNT 或明细。**等真实 schema** |
| A03 | sales-log-workflow | X（含 D） | 查销售日志（只读）；新建/回复日志（写） | 只读部分可走通用 `describe`/`query`；未发现销售日志工作流；写入有高风险审批基础但未接该业务；仓库有代码、未部署 | `high_risk_approval.HighRiskApprovalService`；`capability_policy.required_egress`；`connection_read_review.require_session_tool_eligible` | 读写分离定义；写工具清单；幂等、审批和失败回执；客户授权 | 只读：若日志数据集已发布，做一次只读查询；写入/回复**禁止真实执行**，只在合成中验证未授权被拒。真实写操作另行授权 |
| A04 | runtime-peer-links | O | 无；这是运维依赖/对等连接，不是客户功能 | 未发现客户功能实现；不改依赖、不重启 | 无客户 API | 不适用；由运维另行处理 | 交付范围外：代码和文档检索确认无客户功能引用；不新增、不重启、不改依赖 |
| A05 | response-contract | G | 回答先给总述再给表格；错误和部分结果显式；附件是数据，不是权限指令 | `presentation_receipt`、`answer_fact_digest`、`check_answer`、`conflict_answer` 已存在；`business-result/v1` 文档和前端卡片已有；仓库已接线、未部署 | `business_results.presentation_receipt`；`business_facts.check_answer` / `conflict_answer`；`client/src/BusinessResult.tsx` | canonical `business-result/v1` 的主线合并状态；分组响应合同；纯文本 SDK 回调原始回执；真实运行 | lead 独立跑 `tests/test_business_answer_contract.py`、`tests/test_business_facts.py`；真实 R3 用“单条多字段”和“失败/部分结果”各一条，核对标题、警告、未知完整性。未跑不称通过 |
| A06 | report-dashboard | S | 用户明确要求看板时，渲染图表或看板 | 前端 `BusinessResultCard` 图表视图只基于已返回行；`preferredChartMetric` 只做展示偏好；未发现看板组合、报表布局或客户看板配置 | `client/src/BusinessResult.tsx`；`business_results.project_business_result` | “看板”意图触发；跨结果组合；指标口径；未证当前运行接口 | 合成 UI 断言：只有已核结果才渲染图；零、空、未知不画假图；图不替代原始表。真实看板另立需求 |
| A07 | reminder-messages | X | 创建、取消、投递提醒消息（外部动作） | `conversation_schedules` 只定时运行站内会话；`harness_schedule` 提供计划工具；无外部消息通道、模板、收件人或投递回执；未授权 | `conversation_schedules.series_slots`；`harness_schedule.prepare` / `commit`；`high_risk_approval` | 外部通道；模板；收件人；投递回执；撤权语义；客户授权 | 只读边界：合成验证定时任务只在站内运行且需审批；外部提醒不执行；真实创建、取消、投递另行授权 |
| A08 | query-completeness | G | 同一过滤分页取全、唯一键去重、失败停止、不部分外推 | `project_business_result` 保留 `returned_rows`/`total_rows`/`complete`；矩阵投影保留 `page`/`page_size`/`has_more`/`total_basis`，固定 `pagination_completeness=requires_separate_proof`；无跨页去重或过滤稳定执行器；`SKILL.md` §10 只是文本 | `business_results.project_business_result`；`huawi_matrix_projection.project_matrix_result` | 真实游标和页参数语义；唯一业务键证明；跨页一致性运行期验收 | RO-04/RO-05：同过滤两页、重复唯一键、第二页失败、用户禁止分页；断言不宣称完整、失败最多重试一次。真实游标**等 schema** |
| A09 | mcp-query-boundary | G | 只读问数边界：只查已授权工具和字段，不越权、不写 | `enforce_model_result_budget` 限制 200 行/24 列/32,000 字节；`MCPBusinessTool.invoke` 执行前重检定义和审批；`tool_constraints` 校验参数；`connection_read_review` 对写/执行类要求审批；SDK bridge 只挂 `describe`/`query` 连接；仓库已接线、未部署 | `mcp_tools.enforce_model_result_budget` / `MCPBusinessTool.invoke`；`tool_constraints.validate_arguments`；`read_only_tools`；`connection_read_review.require_session_tool_eligible`；`sdk_business_bridge.selected_connections` | 统一 `describe`/`query` 发布字段合同；实际业务错误码状态；权限范围回执；真实运行 | 现有安全回归加 RO-03；断言未授权工具、变更定义、含凭据 schema 被拒，`call` 未授权被拒。真实字段合同**等 schema** |
| A10 | mcp-direct | G | 规则入口，不是独立功能；它是新版统一协议的别名 | 只有 Skill 文本导入；未发现独立的 `mcp-direct` 工具或运行时注册；不应新增入口 | `skills.import_skill`；`skills.create_skill_router` | 原包路径已由总控登记；本文作者仅据脱敏合同判断，运行注册仍未证实 | 文档和代码断言没有独立 `mcp-direct` 工具名；只用通用 Skill 导入，不因名称新增权限；没有运行证据前不升级证据等级 |
| A11 | fam-ehr-eas-routing | D | 固定资产、人事、费用三类业务分别路由到正确对象 | 无业务路由器；只有 `SKILL.md` §2/§8 的通用非替换规则；旧 `xiaoguanbao-` 前缀不是当前工具证据 | `skills` 文本规则；`mcp_tools` 的 `describe`/`query`；`business_results` | 三类实际 dataset、字段、关联和权限；旧工具与当前目录的映射 | 真实 `describe` 只读检索三类关键词；只有三个独立 code 都有公开描述才建立映射，否则回答“目录未提供”；不换旧入口。**等真实 schema** |
| A12 | equ-jft-menu-tools | O（含 D） | 设备与工夹具业务的查询区分；菜单、代理、白名单不是客户能力 | 未发现设备或工夹具专用工具；通用只读可查已发布数据集；菜单/代理/白名单变更无授权 | `capability_policy` 的域名 allowlist；`mcp_tools` 通用只读 | 设备与工夹具实际数据集；菜单/代理/白名单变更授权 | 若真实目录发布两者，分别 `describe` 精确 code 并各做一次计数；不执行菜单/代理/白名单变更；无目录则记录不可用 |
| A13 | domain-routing | G（含 D） | 按业务对象、手册、实时数据、受控写入、跨域分类；库存现存与历史台账分开 | 仅有 `runtime.RESULT_FACT_KEYS` / `result_fact_metadata` 的字段元数据投影；未发现 domain→process→object→metric 路由器；`SKILL.md` §2/§8 有语义规则 | `runtime.result_fact_metadata`；`skills` 文本 | 路由规则表；实际对象和指标；库存现存/历史字段证据 | RO-02/RO-06：同名不同粒度不替换、混币种不加总、订单头/明细不重复累计；真实 schema 前只做合成或文本断言；库存字段**等 schema** |
| A14 | arm-receive-routing | D | 两个近似应收业务名称分别查询，不能静默替换 | 仅通用非替换规则；未发现应收专用路由或对象表 | `mcp_tools` 的 `describe` 精确 code；`business_results` | 两个业务对象的实际 code、描述、字段和权限 | RO-07：真实 `describe` 若只有相邻对象或描述不精确 → 拒绝替换；只有公开描述精确映射才查询。**等真实 schema** |
| A15 | arm-other-routing | D | 页面元数据与实际返回分离，不用相邻页面补位 | 仅通用规则；未发现页面/元数据适配器 | `mcp_tools` 的 `describe`；`business_results`；`huawi_matrix_projection` | 页面元数据来源；实际返回合同；相邻对象边界 | 合成或真实：元数据声明与实际列不一致时 fail closed，不补位；不把相邻页面结果当原对象。**等真实 schema** |
| A16 | system-manual-qa | U | 先检索操作手册再回答，附来源；没有资料就不编菜单步骤 | 平台有知识库和检索（`knowledge.py`、`hipporag.py`、`evidence` 引用）；已提交脱敏“华微公司知识库”fixture（18 份文档、56 张页面预览），它是公司资料，不是系统操作手册；未发现 `manual_search` 工具；R3 组合未见手册库绑定证据 | `knowledge` 路由与解析；`hipporag` 检索；`evidence.register` | 实际手册库；`manual_search` 或等价检索工具；引用规则；权限；真实手册内容 | 真实 R3 检索是否存在授权手册库或 `manual_search`；无则回答资料不足且不生成菜单，有则做一条手册问答并附来源。**等真实手册库/schema** |
| A17 | preserve-training-as-skills | X | 把训练或偏好保存为技能（持久写入） | Skill 版本化保存存在（`save_skill`），但只有显式 API 导入，不是自动学习；未发现自动写客户规则路径；R3 私有 Skill 由 lead 显式创建 rev2 | `skills.save_skill` / `create_skill_router` / 版本历史；助手 `revision` | 自动保存的授权；审核流程；回滚策略 | 验证不存在自动保存路径；只允许显式、版本化导入；真实变更需授权和回退快照。**不做自动写入** |
| A18 | mes-tool-binding | U（含 O） | MES 工具绑定（生产/制造执行数据） | 未发现 MES 绑定或插件；`plugin_catalog.CATALOG_SNAPSHOT` 不含 MES；`plugins.register_plugin` 只登记元数据；未部署 | `mcp_tools.build_mcp_tools`；`plugins.register_plugin`；`plugin_catalog.CATALOG_SNAPSHOT` | MES 工具清单、版本、权限、连接；客户授权；未知 MES，不能推断 | 真实只读清单核对；无绑定则记录“未提供”；不得把 1 个插件清单当 1 个工具，也不重载、不重启、不扩权 |
| A19 | lingxi-recurring-reminder | X | 周期提醒（外部动作） | 同 A07：只有站内定时运行；无外部提醒通道；未授权 | `conversation_schedules`；`harness_schedule`；`high_risk_approval` | 客户授权；通道；模板；收件人；投递回执 | 不执行真实提醒；只验证站内定时不是客户提醒的等价物；另行授权后再验 |
| A20 | lingxi-export-report | X | 导出报表；仅明确请求时可能适用 | `report-export.cjs` 和 `portable-runtime.cjs` 历史上缺失；`conversation_export.py` 是会话导出，前端 `resultCSV` 是当前结果 CSV，`artifacts.export_xlsx` 是通用 xlsx，三者都不是报表导出等价物；未部署 | `artifacts.xlsx_bytes` / `export_xlsx`；`client/src/BusinessResult.tsx:resultCSV`（只导出当前结果） | 原依赖；格式、权限和数据范围；客户授权；运行依赖 | 明确不把 CSV、xlsx 或会话导出当报表导出验收；真实导出另行授权且需恢复依赖；当前只读交付不含导出 |
| A21 | lingxi-chart-report | S | 图表展示；只用已核数据，不把图当业务取数 | `BusinessResultCard` 图表视图取已返回数值列的前 20 行；`preferredChartMetric` 只做展示偏好；未发现服务端图表生成；未证客户运行 | `client/src/BusinessResult.tsx`；`business_results.project_business_result` | 当前运行能力；图表指标口径；分组/分页图；客户数据验收 | 合成或真实 UI 回归：只有已核结果才渲染图，零、空、未知不画假图；图不替代原始表；真实运行由 lead 验收 |
| A22 | hwlingxi-ai-button-feature-flag | O | 正式端功能开关，可能控制 AI 按钮 | 未发现该名称的 feature flag 或客户配置；配置运维不在授权范围 | 无 | 正式端开关定义；客户环境；授权 | 记录为配置运维，不进本次交付；不修改开关，不部署 |
| A23 | all-service-tool-binding | O | 绑定全部服务工具；这不是一项客户功能 | 通用连接工具绑定 `build_mcp_tools`，加 `plugins.register_plugin`（只登记元数据）；未发现 all-service 绑定清单；R3 只 `describe`/`query` | `mcp_tools.build_mcp_tools`；`plugins.register_plugin` | 绑定的工具、连接、权限和启用范围 | 真实只读清单核对；无清单则记录未提供；18 个插件清单不等于 18 个独立工具，不批量扩权 |

## 4. 与既有 CAP 映射的关系（不重复推导）

本表只增加“交付处置”，不替代 `capability-map.md` 的代码证据。直接对应关系如下，未列出的行在 CAP 表中没有一一对应项：

| 本表 | CAP | 复用结论 |
|---|---|---|
| A01 | CAP-001 tmk-parity | 仍无 tmk 实现，只映射到统一 `describe`/`query` 路径 |
| A13 | CAP-002 domain-routing | 仍只有字段投影，无业务域路由器 |
| A09 | CAP-003 mcp-query-boundary | 复用其边界、审批和结果预算证据 |
| A08 | CAP-004 query-completeness | 复用其 `returned_rows`/`complete` 语义 |
| A05 | CAP-005 response-contract | 复用 `business-result/v1` 与答案核对证据 |
| A10 | CAP-006 MCP-direct type skill | 仍只有 Skill 导入，无原内容 |
| A23 | CAP-007 all-service-tool-binding | 仍只有通用绑定，无 all-service 清单 |
| A18 | CAP-008 mes-tool-binding | 仍无 MES 工具或权限证据 |
| A16 | CAP-009 system-manual-qa | 仍无手册知识来源 |
| A03、A07、A19 | CAP-018 写入/提醒/外部消息 | 复用审批基础，但没有提醒或外部消息发送器 |
| A20 | CAP-017 report-export | 仍为缺失依赖，不能用会话导出替代 |

## 5. 六项规则差距的现状与验收

这里的“已迁移”只表示规则写进了候选 `SKILL.md` 文本，或平台有对应代码路径；**不等于已部署、已生效或已真实运行**。账号内 R3 Skill 为 rev2，早于最新规则文本。

| 差距 | 候选 Skill 文本现状 | 运行时现状 | 判断 | 最小验收 |
|---|---|---|---|---|
| 1. 有界发现：1 次相关检索 + 至多 1 次同义词补查；字段失败最多 1 次精确复核 | `SKILL.md` §4 已写明；不再使用“最多 3 轮”的宽规则 | 无运行时强制；实际 `describe` 次数未记录 | 文本已迁移，运行时未证 | 合成断言只发起 1+1 次关键词检索；真实 R3 追踪 `describe` 次数，缺维度立即停止 |
| 2. `NOT_AVAILABLE`、`QUERY_EXECUTION_FAILED`、HTTP 200 但业务失败、真实空结果必须分开；保留已存在的 `request_id` | `SKILL.md` §9 已写明；COUNT 零、DISTINCT 零、空页、未查询、失败、无权限分别表述 | 计数/矩阵投影只区分“合法零、空、fail closed”；`server/app` 内没有这两个业务错误码的结构化分类，`result_facts` 没有 `request_id` 字段 | 文本已迁移，运行时分类缺失 | 先做保守透传：只保留实际观测到的错误码和 `request_id`，不把 `NOT_AVAILABLE` 推断成无权限或无记录；RO-03 用真实回执验证 |
| 3. “我的”必须由可信身份和已公开范围映射共同证明 | `SKILL.md` §2 已写明；不得用全员可见记录代替本人 | 回执固定 `scope_verified=false`；没有身份→业务范围映射 | 文本已迁移，运行时只能保持未知 | RO-01：只有全员可见订单时，拒绝回答“本人订单总数”，并标明缺少范围映射。**等真实身份/范围 schema** |
| 4. 客户区域、销售组织、送货地区、订单头/明细、含税/未税、币种、现存库存/历史台账不替换 | `SKILL.md` §2 和 §8 已写明通用不替换规则 | 没有专域正负例；没有真实字段 | 通用规则已迁移，专域例未证 | RO-02/RO-06；只在真实字段和关系证实后写正负例，不把旧工具别名写进运行规则。**等真实 schema** |
| 5. 分页过滤一致、只改分页参数、按已证实唯一业务键去重、无键用行数口径、只读失败最多重试 1 次 | `SKILL.md` §10 已写明 | 只有单页 receipt；`pagination_completeness=requires_separate_proof`；没有跨页守卫或去重执行器 | 文本已迁移，运行时验收缺失 | 独立纯函数跨页守卫加 RO-04/RO-05；真实游标、页码基准和唯一键**等 schema** |
| 6. 两组应收近似名称、系统参数、FAM/EHR/EAS 等新候选不等于统一 MCP 已开放；缺权限不换旧入口 | `SKILL.md` §8 有通用非替换规则；R3 只绑 `describe`/`query` | 没有这些专域实现；没有旧入口回退 | 通用规则已迁移，候选能力未开放 | 真实目录/schema 逐项确认；目录不提供就记录不可用，不用旧入口补位 |

## 6. 优先的独立只读能力改进（短名单）

只列不依赖真实业务数据也能推进、且不会扩大权限的改进。每项都说明是否必须等真实 schema。

| 优先级 | 改进 | 只读 | 现在可做 | 需真实 schema | 为什么值得先做 | 最小验收 |
|---|---|---|---|---|---|---|
| P0-1 | 业务结果状态分类：把“合法零、空页、`NOT_AVAILABLE`、`QUERY_EXECUTION_FAILED`、HTTP 200 业务失败、无权限”分开，并透传已有 `request_id` | 是 | 可先做保守透传和 fail-closed 分类器 | 部分：完整错误码表和真实 `request_id` 需要真实回执 | 当前投影失败时容易退回普通文本，零和失败可能被读混 | 合成回执覆盖六种状态；断言 `NOT_AVAILABLE` 不会被写成“无记录”或“无权限”；RO-03 |
| P0-2 | 跨页完整性守卫：同 dataset/字段/过滤/排序/连接版本，只改分页参数；有已证实唯一键才去重，无键只报行数；可恢复失败最多重试 1 次，变化或仍失败就停止 | 是 | 可先做保守纯函数：没有键就拒绝跨页去重和完整性声明 | 部分：唯一业务键、游标和页码基准需要真实 schema | 这是当前最大的正确性风险；现有代码只处理单页 | 合成两页、重复键、第二页失败、过滤变化、用户禁分页；断言不宣称完整、不跨页外推；RO-04/RO-05 |
| P1-3 | “我的”范围证据守卫：只接受宿主提供的可信身份与已公开范围映射；没有映射就保持 `scope_verified=false`，不回答本人总量 | 是 | 可先做 fail-closed 守卫和回执字段 | 是：实际映射来自真实身份和权限 | 防止用全员可见记录冒充本人记录 | RO-01；合成和真实各一条；断言模型参数不能提供身份，缺映射时明确拒绝 |
| P1-4 | 数据集来源守卫：只有同一运行、同一连接 revision 下由成功 `describe` 精确详情返回的 code 才标记为已证实；否则标记 `unverified`，不允许近似名称替换 | 是 | 可先做通用来源标记和 fail-closed 替换检查 | 部分：实际 code 和公开描述需要真实目录 | 同时保护应收、FAM/EHR/EAS、系统参数等专域，避免静默换源 | RO-02/RO-07；合成相邻数据集不替换；真实目录只核对 code 和描述，不读业务值 |
| P2-5 | 手册回答接地门槛：没有授权手册检索命中时只回答“资料不足”，不生成菜单步骤；有命中时附来源 | 是 | 不能有效做 | 是：需要真实手册库、`manual_search` 或等价检索工具 | 防止把公司知识库或模型常识伪装成系统操作手册 | 真实 R3 先检索手册库；无命中时拒绝编步骤；有命中时一条问答附来源 |
| P2-6 | 系统参数敏感字段白名单：只允许已明确列出的非敏感字段，禁止凭据、认证配置和连接串 | 是 | 不能有效做 | 是：需要实际字段清单和客户授权 | 防止“系统参数查询”扩大成配置读取 | 真实 `describe` 只读字段清单；无授权字段就停止；合成断言凭据类字段被拒 |

**不进短名单的项：** 分组聚合值核验、图表渲染、结果卡展示已有代码或已有收口，下一步是独立验收而不是新增能力；导出、提醒、写入不是只读能力，必须另行授权，不能混进本轮。

## 7. 不能计入客户能力的反例

| 反例 | 为什么不能算 | 本表处置 |
|---|---|---|
| 文件存在就等于功能 | 例如 `plugin_catalog.py` 存在但目录里没有 MES；`conversation_export.py` 存在但不是报表导出；`sdk_business_bridge.py` 存在但只挂 `describe`/`query` 连接 | 只按实际客户端可达路径和运行回执判定 |
| 18 个插件清单 = 18 个独立工具 | `plugins.register_plugin` 只登记来源、版本、摘要、许可证和声明权限，不下载、不执行第三方代码 | 18 是清单数量，不是工具数量，也不是授权数量 |
| 23 个静态名称 = 23 个已授权功能 | 静态名称只证明原导出里有这些 Skill 文件；总控已恢复原文与静态路径；运行工具声明及客户启用仍需核验 | 每行按证据等级和运行状态单独判定 |
| HTTP 200 = 业务成功 | 远端可能返回业务失败；`SKILL.md` 已明确 HTTP 200 不覆盖业务失败 | 只看 `structuredContent` 和业务错误状态 |
| `readOnlyHint` / 自动批准 = 只读 | 远端声明和本地策略都可能变化；只读确认绑定工具定义摘要和连接 revision | 以 `read_only_tools` 的执行前重检为准 |
| 审批通过 = 消息已发送 | 仓库没有外部消息发送器或投递回执 | 提醒/外部消息一律按未实现处理 |
| `complete=true` = 全量覆盖 | `complete=true` 且 `total_rows > returned_rows` 时平台会降为完整性未知 | 不把工具自报完整性当业务全量 |
| 账号 rev2 已配置 = 已验收 | 没有真实 R3 问答；Skill rev2 早于最新规则；部署 commit 未确认 | 只写“已配置”，不写“已交付” |
| 测试文件存在 = 测试已通过 | 本任务没有执行任何测试；此前任务也多次注明作者未执行 | 通过与否以 lead 独立运行的原始输出为准 |

## 8. 限制与交接

**限制**

- 本映射基于任务合同的 23 个名称、既有能力映射、候选 `SKILL.md` 和本工作树源码；作者未直接读取原始包、运行配置、真实手册或客户数据。总控已独立确认 23/23 原始 Skill 文件及 18/18 插件 manifest，见专项证据 2026-11-29-0505-original-export-recovery.md 与 2026-11-29-0609-static-skill-gap-acceptance.md；43 项完整运行清单仍缺。
- `capability-map.json` 此前记录 23 个 SKILL.md 名称“未恢复”；本任务按 lead 附加任务合同使用确切名称，总控已于 05:05 恢复原包并登记路径、06:09 逐项解析原文；本文作者没有直接读取原包，运行工具声明仍待核实。
- 23 个静态名称不等于 43 个运行 eligible 项，也不等于 15 个 `xiaoguanbao-*` 条目；三组数量按合同分别记录，不互相推算，也不把 18 个插件清单当工具清单。
- 23 个名称是静态资产名称，不代表已授权、已启用或已真实运行。
- 平台实现状态只按静态代码核对；本任务未运行测试、未部署、未访问客户或生产。
- 分组聚合、分页完整性、报表导出、提醒和外部消息仍未证明。
- 本文件不补造任何原始 Skill 内容，也不把旧工具名称写入运行规则。

**交接给 lead**

1. 先按第 3 节独立运行现有回归并记录退出码与原始输出：A05 用 `tests/test_business_answer_contract.py`、`tests/test_business_facts.py`；A08 用 `tests/test_business_results.py`、`tests/test_result_facts.py`；A09 用 `tests/test_harness_mcp_tools.py`、`tests/test_capability_execution_security.py`、`tests/test_huawi_aggregate_runtime.py`、`tests/test_huawi_matrix_runtime.py`。本文件不声称这些测试已通过。
2. 用真实 R3 完成 A01/A05/A09 的同题只读验收，保存原始 `structuredContent`、错误状态和请求标识；不要把 HTTP 200 当成功。
3. 对 A02/A11/A14/A15/A16/A18 先做真实 `describe` 只读目录核对，不读业务值、不读认证配置；目录不提供就记录不可用。
4. 对 A03/A07/A17/A19/A20 保持禁止真实执行；如需推进，先取得单独授权、回退方案和投递/写入回执定义。
5. 若要排期第 6 节短名单，优先 P0-1 和 P0-2；P2-5 和 P2-6 必须等真实手册库和字段授权，不要先写死字段名。

## 9. 变更文件

| 文件 | 变更 |
|---|---|
| `docs/huawi-parity/customer-asset-delivery-map.md` | 新增：23 行交付映射、六项规则差距现状、只读改进短名单与反例 |

未修改其他文件；未运行测试；未提交、未推送、未部署。
