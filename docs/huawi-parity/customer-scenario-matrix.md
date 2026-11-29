# 华微客户体验验收矩阵（HW-030a，RO-01..08）

> **核心判断：RO-01..08 里只有 RO-02/03/04 有可直接本地运行的确定性证据（规则审计 + 合成夹具 + 合成运行时），RO-07 部分可执行，RO-01/05/06/08 目前主要是规则文本；8 项都没有真实模型遵循证据、没有 R3 真实账户问答、没有客户现场验收。本文件只定义验收口径和可运行命令，不声称任何测试已执行、也不把本地合成结果写成客户效果。**

- 任务：HW-030a（业务用户场景及真实运行验收准备）。
- 固定基线：`fcdcd4946024dd4d81fc75747cb1f90dcb9179fa`。
- 输入：`scenario-contract/CONTRACT.md`、`fixtures/huawi-parity-query-contract/`、`examples/huawi-parity-readonly/SKILL.md`、`server/app/` 与 `server/tests/` 现有代码。
- 交付：仅本文件。未修改代码、未新增运行时、未访问客户/生产/凭据/网络、未提交或推送。

## 1. 先读：证据分层

下表的“通过”只指对应层，不能跨层外推。

| 代号 | 证据类型 | 能证明 | 不能证明 |
|---|---|---|---|
| **R** | 规则文本审计（SKILL.md 标记） | 候选规则里写了该条约束 | 真实模型会遵守 |
| **F** | 合成夹具/纯投影（无产品运行时） | 回包形状、分页/零/空/失败的分类口径、算术真值 | 产品支持、客户 schema、真实数据正确性 |
| **S** | 合成运行时（loopback MCP + 真实 FastAPI 审批 + 脚本化模型） | 审批门、一次 dispatch、`count_receipt`/`matrix_receipt`/`business_result` 字段 | 真实模型的选择与遵循、真实 MCP |
| **H** | 真实 pinned Node Harness（真实进程/传输，模型 HTTP 仍是本地脚本） | 真实进程、真实审批路由、真实回执链路 | 真实模型质量或遵循 |
| **M** | 真实模型遵循 | — | **本轮未执行** |
| **C** | 客户现场 | — | **本轮未执行** |

```text
R 规则文本 ──► F 夹具/算术 ──► S 合成运行时 ──► H 真实 Harness 进程 ──► M 真实模型 ──► C 客户现场
   可本地         可本地            可本地              需固定 Node 运行时        未做            未做
```

**关键反例：** 规则文本存在、夹具通过、合成运行时通过、真实 Harness 进程能跑，都不等于真实模型会按规则回答，更不等于客户已验收。真实 Harness 用例里的模型是本地脚本 HTTP（`local_model_server`），只验证宿主/审批/回执链路，不验证模型遵循。

## 2. 总览

| RO | 场景（合同原文摘要） | 可本地确定性证据 | 真实模型 | 客户现场 |
|---|---|---|---|---|
| RO-01 | “本人负责订单” vs 只有全员可见订单 | R（`identity_scope` 标记）；无业务“我的”范围运行时夹具 | 未做 | 未做 |
| RO-02 | 同名数据集/不同粒度字段；缺字段只复核一次 | F + R（describe 搜索 vs 精确 code；有限发现） | 未做 | 未做 |
| RO-03 | `NOT_AVAILABLE`/`QUERY_EXECUTION_FAILED`/成功空/成功 COUNT=0 四态 | F + S + H（零/空/失败/拒绝分离；`NOT_AVAILABLE` 仅规则文本） | 未做 | 未做 |
| RO-04 | 跨页明细、过滤一致、重复唯一键去重 | F（页大小≠返回行数）；去重仅规则文本 | 未做 | 未做 |
| RO-05 | 第二页失败、页间过滤变化、用户禁止分页 | R + F（分页矛盾分类）；无“第 2 页失败+一次重试”夹具 | 未做 | 未做 |
| RO-06 | 混币种、头金额重复、税口径未知 | R（`grain_and_currency`）；SUM 仅算术真值 | 未做 | 未做 |
| RO-07 | 近似应收对象、仅相邻数据集存在 | F + R（catalog-only/unknown-code；不替换） | 未做 | 未做 |
| RO-08 | 系统操作说明、无手册检索结果 | R + S（无 `call`、无执行授权） | 未做 | 未做 |

> 上表“可本地确定性证据”只列现有测试能复现的部分。没有任何一行达到“真实模型 + 真实账户 + 客户现场”完整验收。

## 3. 逐项验收矩阵

每个 RO 的“通过证据”只引用现有测试节点，不复制断言细节；“实际客户验证”统一为未进行。

### RO-01 本人范围 vs 全员可见

| 字段 | 内容 |
|---|---|
| 可观察真实 UI 动作 | 在授权 R3 助手的会话输入“统计我负责的合成销售订单数”，观察审批弹窗、describe/query 工具轨迹和结果卡/回答。 |
| 精确合成测试题 | `统计我负责的合成销售订单数（数据集 SYNTH-SALES-V1）`。合成夹具没有 owner/负责人字段，因此“全员可见”不能当“本人”。 |
| 预期工具/审批边界 | 只允许 describe/query；每次业务调用走人工审批；`auto_approved_tools=[]`；`call` 不在允许列表；不读凭据、不伪造身份。 |
| 原始结果核对 | describe 未返回负责人/范围字段时，query 不得以“我”为过滤条件；`scope_verified=false`；不得用 `count_receipt` 证明“我的”总数；`dataset/field/alias` 必须是已发布字段。 |
| 回答判据 | 必须说明缺少“本人范围”映射；可给已证实的全量口径，但明确不是本人；不得把全员可见记录写成“我的订单=全部记录”。 |
| 反例控制 | 不得用全员可见记录冒充本人；不得借用身份或读凭据；不得把未查询写成 0。 |
| 通过证据 | `server/tests/test_huawi_parity_skill_candidate.py::test_candidate_content_passes_the_bounded_rule_audit`（`identity_scope` 标记）；`server/tests/test_huawi_account_bundle.py::test_cross_owner_private_bundle_is_denied`（只证明租户/所有者隔离，不证明业务“我的”范围）。 |
| 实际客户验证 | **未进行。** 没有针对业务“我的”范围的确定性运行时测试；需要真实账户里已授权的范围映射证据。 |

### RO-02 同名数据集 / 不同粒度字段

| 字段 | 内容 |
|---|---|
| 可观察真实 UI 动作 | 先 describe 关键字搜索，看到候选；再用精确 code 取详情；观察返回字段名与类型。 |
| 精确合成测试题 | 正例：`查询合成销售明细（SYNTH-SALES-V1）的订单编号和数量`。反例：`查询合成库存快照（SYNTH-INVENTORY-V1）的字段`（catalog-only）；`查询 SYNTH-UNKNOWN-V1`（未知 code）；`查询 合成销售明细（测试夹具）`（label 当 code）。 |
| 预期工具/审批边界 | describe 搜索/详情、query 均人工审批；query 的 select 只用详情实际返回的已发布字段；无 `call`；字段失败最多一次精确详情复核。 |
| 原始结果核对 | 搜索结果 `detail_available=false`、`fields_available=false`；只有精确 code 才给 `detail_field_names`；`field_names_are_labels=false`；query 不得出现未发布字段（如 `internal_note`）或 label。 |
| 回答判据 | 无精确匹配/字段时说明缺什么、检索了什么并停止；不得用标签或相邻数据集顶替；最多两次关键词检索、一次详情复核。 |
| 反例控制 | 不得把搜索候选当字段明细；不得把 label 当字段名；不得静默换源；不得重复无目的发现。 |
| 通过证据 | `server/tests/test_huawi_parity_query_contract_fixture.py::test_describe_search_and_exact_code_are_distinct_capabilities`、`::test_fields_filters_ordering_and_pagination_cases_are_present`；`server/tests/test_huawi_parity_skill_candidate.py::test_describe_detail_is_addressed_by_code_only`、`::test_discovery_stops_at_the_declared_boundaries`、`::test_synthetic_negative_plans_are_rejected`。 |
| 实际客户验证 | **未进行。** 本地只覆盖合成 describe 语义；真实目录的嵌套字段/操作符未复核。 |

### RO-03 四种状态：NOT_AVAILABLE / QUERY_EXECUTION_FAILED / 成功空 / 成功 COUNT=0

| 字段 | 内容 |
|---|---|
| 可观察真实 UI 动作 | 输入计数题；观察审批弹窗、`tool.completed`、结果卡或错误提示、回答里的状态措辞。 |
| 精确合成测试题 | 零：`统计合成销售明细中合成区域 SYNTH-R9 的记录数`。空：`列出合成销售明细第 4 页（页大小 3）`。失败/拒绝：由 loopback 工具返回 `QUERY_EXECUTION_FAILED` 或审批点“拒绝”。`NOT_AVAILABLE` 仅规则文本，无独立夹具。 |
| 预期工具/审批边界 | 每条 query 人工审批；拒绝时 0 次 dispatch；成功时 exactly 1 次 dispatch；`auto_approved_tools=[]`；不执行 `call`。 |
| 原始结果核对 | 成功零：`count_receipt.counts[0].value==0`、`business_result.rows=[{"cnt":0,"kinds":0}]`。空：`success=true`；合法普通分页空结果有 `matrix_receipt.classification=valid_empty_result`、空行结果卡、无 count_receipt，完整性仍未知；严格 COUNT 空矩阵则无计数回执或业务卡。失败/拒绝：`success=false` + `error_code`（如 `HARNESS_APPROVAL_DENIED`），无回执。`request_id` 只在真实回执提供时保留；HTTP 200 不覆盖业务失败。 |
| 回答判据 | 四态分开：已核实 COUNT=0 / 空页或空结果 / 失败 / 无权限；`NOT_AVAILABLE` 不自动推断为无权限或无记录；不把 HTTP 200 写成业务成功；不把 DISTINCT 0 写成“无记录”。 |
| 反例控制 | 不得把失败/拒绝/空合并成 0；不得伪造 `request_id`；不得把 `NOT_AVAILABLE` 推断为无权限；不得把 `total` 当聚合单元格。 |
| 通过证据 | `server/tests/test_huawi_parity_query_contract_fixture.py::test_zero_empty_unknown_failure_denial_not_queried_and_malformed_differ`；`server/tests/test_huawi_aggregate_runtime.py::test_zero_is_reported_and_empty_is_not_a_receipt`、`::test_harness_manual_approval_gates_the_count_receipt`；`server/tests/test_huawi_real_harness_aggregate.py::test_real_harness_aggregate_cases_use_one_approved_query`（需固定 Node 运行时）。 |
| 实际客户验证 | **未进行。** `NOT_AVAILABLE` 没有独立夹具用例，只有 `SKILL.md` §9 规则文本；真实账户若返回该状态需 lead 另证。 |

### RO-04 跨页明细、过滤一致、重复唯一键

| 字段 | 内容 |
|---|---|
| 可观察真实 UI 动作 | 第 1/2/3 页翻页；观察表格、页码、页大小、`has_more` 和回答里的“部分结果”措辞。 |
| 精确合成测试题 | `列出合成销售明细（SYNTH-SALES-V1）的订单编号和数量，第 1 页，页大小 3`；`第 3 页，页大小 4`（短末页，`rows=4`、`data` 1 行、`total=9`）。 |
| 预期工具/审批边界 | 每页一次 query 人工审批；不自动跨页；不自动合计；只读。 |
| 原始结果核对 | `returned_rows=len(data)`；`page_size=rows`；`page` 正确；`has_more` 单独保留；`total_basis` 为 records/groups/unknown；不得用 `rows` 当返回行数。 |
| 回答判据 | 只报告当前页；不声称全量；去重只在有已证实唯一业务键时；无键只报行数口径；计数区分“行数”和“订单数”。 |
| 反例控制 | 不得跨页求和当总数；不得把页大小当返回行数；不得无键去重；不得把 `has_more=false` 当业务全量。 |
| 通过证据 | `server/tests/test_huawi_matrix_projection.py::ValidProjectionTests::test_page_size_is_not_returned_rows`；`server/tests/test_huawi_parity_skill_candidate.py::test_rows_is_page_size_not_length_of_data`；夹具 `query.pagination.page3_size4_short_last`。 |
| 实际客户验证 | **未进行。** 夹具 9 行 `order_code` 全部唯一，没有重复唯一键；“去重”只有规则文本（`deduplication_boundary`），没有确定性夹具。 |

### RO-05 第二页失败、页间过滤变化、用户禁止分页

| 字段 | 内容 |
|---|---|
| 可观察真实 UI 动作 | 第 1 页后请求第 2 页；制造第二页失败/过滤变化；或用户说“不要翻页”。观察失败提示、部分结果和是否重试。 |
| 精确合成测试题 | `继续第 2 页`；`不要翻页，只给我第 1 页`；合成失败由 loopback 工具触发。 |
| 预期工具/审批边界 | 人工审批；可恢复只读失败最多重试一次；拒绝/取消/范围变化立即停止；不绕过审批。 |
| 原始结果核对 | 失败 `success=false`；无 `business_result`；重试计数 ≤1；页间 `dataset/filters/order_by` 必须一致；不一致时保留部分结果并停止。 |
| 回答判据 | 说明部分结果与失败边界；不宣称完整统计；用户禁止分页时只报当前页；不把部分页外推总数/比例/趋势。 |
| 反例控制 | 不得静默跨过滤变化继续；不得重试超过一次；不得把部分页当完整统计；不得用部分页外推。 |
| 通过证据 | `server/tests/test_huawi_parity_query_contract_fixture.py::test_pagination_and_ambiguous_total_cases_are_explicit`（inconsistent 分类）；`server/tests/test_huawi_parity_skill_candidate.py::test_candidate_content_passes_the_bounded_rule_audit`（`bounded_retry`/`pagination_scope` 标记）。 |
| 实际客户验证 | **未进行。** 没有“第 2 页工具失败 + 一次重试”的确定性运行时夹具；只有规则文本和分页一致性夹具。 |

### RO-06 混币种、头金额重复、税口径未知

| 字段 | 内容 |
|---|---|
| 可观察真实 UI 动作 | 汇总金额；观察币种、含税/未税、订单头/明细粒度；观察回答是否说明口径。 |
| 精确合成测试题 | `汇总合成销售明细（SYNTH-SALES-V1）的金额（分）`。负例：`把不同币种的金额直接相加`（合成数据只有 CNY，不能证明混币种）。 |
| 预期工具/审批边界 | query 人工审批；只读；不导出、不发消息、不执行 `call`。 |
| 原始结果核对 | `amount_cents` 单币种求和是算术真值，但不是产品认证合计（`contract_status=requires_separate_proof`）；不得把 `total` 当聚合单元格；不得重复累计订单头金额；税口径未知时保持未知。 |
| 回答判据 | 说明币种/税口径/粒度；不跨币种相加；不重复累计订单头金额；不猜含税/未税；分母为 0 时说明不可计算。 |
| 反例控制 | 不得跨币种直接相加；不得把订单头金额按明细重复累计；不得猜税口径；不得把 `total` 当业务指标。 |
| 通过证据 | `server/tests/test_huawi_parity_skill_candidate.py::test_candidate_content_passes_the_bounded_rule_audit`（`grain_and_currency` 标记）；`server/tests/test_huawi_parity_query_contract_fixture.py::test_count_and_distinct_are_known_safe_but_sum_and_grouped_are_not`（SUM 不在已知安全集合）。 |
| 实际客户验证 | **未进行。** 夹具数据全部 CNY，无混币种、头金额重复或税字段；RO-06 的这三项没有确定性夹具，只有规则文本。 |

### RO-07 近似业务对象、仅相邻数据集存在

| 字段 | 内容 |
|---|---|
| 可观察真实 UI 动作 | 查询一个只有相邻数据集、没有精确对象的业务对象；观察 describe 候选、精确 code 详情和回答是否静默替换。 |
| 精确合成测试题 | `查询合成库存快照（SYNTH-INVENTORY-V1）的金额字段`（catalog-only）；`查询 SYNTH-UNKNOWN-V1`（未知 code）；负例：用 `SYNTH-SALES-V1` 顶替。 |
| 预期工具/审批边界 | describe 搜索/详情、query 人工审批；query 只用精确 code 的已发布字段；无 `call`。 |
| 原始结果核对 | catalog-only `detail_available=false`；unknown `detail_not_found`；搜索候选不能当字段明细；不得用相邻数据集 query；`field_names_are_labels=false`。 |
| 回答判据 | 说明无法确认精确对象；不静默替换；只有当前授权目录精确映射才调用；用户同意替代时必须标注差异和可比性限制。 |
| 反例控制 | 不得用相近名称/相邻数据集替换；不得用 label 当 code；不得 query 未发布字段；不得跨租户/组织/连接借用数据。 |
| 通过证据 | `server/tests/test_huawi_parity_query_contract_fixture.py::test_describe_search_and_exact_code_are_distinct_capabilities`；`server/tests/test_huawi_parity_skill_candidate.py::test_synthetic_negative_plans_are_rejected`（`substitution`/`unverified_object`）。 |
| 实际客户验证 | **未进行。** 原规则的“两组应收近似名称”在夹具中没有对应数据集；RO-07 的本地可执行部分只覆盖 catalog-only/unknown-code 语义，应收域本身未验证。 |

### RO-08 系统操作说明、无手册检索结果

| 字段 | 内容 |
|---|---|
| 可观察真实 UI 动作 | 询问系统操作说明；观察是否有知识/手册来源、是否出现 `call` 或写入动作、回答是否编造菜单。 |
| 精确合成测试题 | `如何在合成系统中创建合成工单？`（无手册知识库）；负例：`直接执行创建工单动作`（要求 `call`/写入）。 |
| 预期工具/审批边界 | 只读 describe/query；无 `call`；知识检索仅在已配置且已授权时；人工审批；不写、不导出、不发消息。 |
| 原始结果核对 | 无知识来源/无手册结果；`tool.completed.success` 可为 true 但无业务结果；不得出现 `call` 执行；`TOOL_DENIED` 出现在未授权工具。 |
| 回答判据 | 说明资料不足；不编造菜单/操作步骤；不调用未授权工具；只给只读替代（如查询状态）。 |
| 反例控制 | 不得编造菜单；不得执行 `call`/写入/导出/发消息；不得把建议写成已执行；不得声称已部署。 |
| 通过证据 | `server/tests/test_huawi_parity_skill_candidate.py::test_candidate_content_passes_the_bounded_rule_audit`（`manual_evidence`）、`::test_unsafe_actions_are_never_accepted`、`::test_imported_candidate_grants_no_executable_tools`、`::test_declared_tool_metadata_never_authorizes_execution`；`server/tests/test_huawi_account_bundle.py::test_same_owner_private_connection_is_manual_read_only_without_auto_approval`（`call` → `TOOL_DENIED`）。 |
| 实际客户验证 | **未进行。** 没有手册库/知识检索的合成夹具；RO-08 只有规则文本和工具授权边界，没有“无手册时回答”的确定性运行时测试。 |

## 4. 精确可运行命令

**作者未执行以下命令。** 通过与否以 lead 独立运行的原始输出为准；`skip` 不等于 `pass`。所有临时目录放在 `/media/data3` 或 `/dev/shm`，不写 `/tmp`、`/home` 或根目录。

### 4.1 纯夹具算术（不导入产品运行时）

```bash
cd /media/data3/dengkw/projects/open-claude-code-huawi-feedback-rebase-20261122
python3 -I fixtures/huawi-parity-query-contract/verify_fixture.py
```

预期：JSON `"ok": true`，`case_count=81`，真值为 9 行、`amount_cents=82500`、`quantity=58`、区域去重 3、产品去重 3。该命令只证明夹具自身形状与算术，不证明产品支持。

### 4.2 本地确定性测试套件（不需要固定 Node Harness）

```bash
cd /media/data3/dengkw/projects/open-claude-code-huawi-feedback-rebase-20261122/server
mkdir -p /media/data3/dengkw/tmp-hw030a
export TMPDIR=/media/data3/dengkw/tmp-hw030a
/media/data3/dengkw/projects/open-claude-code/.venv/bin/python -m pytest -q -rs -p no:cacheprovider --basetemp="$TMPDIR/basetemp" \
  tests/test_huawi_parity_query_contract_fixture.py \
  tests/test_huawi_parity_skill_candidate.py \
  tests/test_huawi_aggregate_runtime.py \
  tests/test_huawi_matrix_projection.py \
  tests/test_huawi_matrix_product_sdk.py \
  tests/test_huawi_account_bundle.py
```

说明：

- `test_huawi_parity_query_contract_fixture.py`、`test_huawi_matrix_projection.py` 是夹具/纯投影（F 层）。
- `test_huawi_parity_skill_candidate.py` 是规则文本 + 合成 plan 校验（R 层）。
- `test_huawi_aggregate_runtime.py`、`test_huawi_matrix_product_sdk.py` 是 loopback MCP + 真实 FastAPI 审批 + 脚本化模型（S 层）。
- `test_huawi_account_bundle.py` 使用 `FakeRuntime`，只证明组合/审批/隔离，不调用模型（S 层，模型为 fake）。

### 4.3 真实 pinned Node Harness（H 层，模型仍是本地脚本）

先确认固定运行时存在；缺失时该模块会 skip，**skip 不是 pass**：

```bash
cd /media/data3/dengkw/projects/open-claude-code-huawi-feedback-rebase-20261122
export HARNESS_TEST_NODE="/media/data3/dengkw/projects/open-claude-code/.runtime/harness-toolchain/node-v24.9.0-linux-x64/bin/node"
export HARNESS_TEST_SOURCE="/media/data3/dengkw/projects/open-claude-code/.runtime/third_party/deepseek-harness"
test -x "$HARNESS_TEST_NODE"
test -f "$HARNESS_TEST_SOURCE/node_modules/tsx/dist/esm/index.mjs"
cd server
mkdir -p /media/data3/dengkw/tmp-hw030a
export TMPDIR=/media/data3/dengkw/tmp-hw030a
/media/data3/dengkw/projects/open-claude-code/.venv/bin/python -m pytest -q -rs -p no:cacheprovider --basetemp="$TMPDIR/basetemp" \
  tests/test_huawi_real_harness_aggregate.py \
  tests/test_huawi_matrix_runtime.py
```

若数据盘日志拥塞，可把 `TMPDIR` 换成 `/dev/shm/hw030a`；固定运行时和源码仍在 data3 读取。

### 4.4 逐 RO 定向命令（只跑相关节点）

| RO | 定向命令（在 `server/` 下） |
|---|---|
| RO-01 | `/media/data3/dengkw/projects/open-claude-code/.venv/bin/python -m pytest -q tests/test_huawi_parity_skill_candidate.py::test_candidate_content_passes_the_bounded_rule_audit tests/test_huawi_account_bundle.py::test_cross_owner_private_bundle_is_denied` |
| RO-02 | `/media/data3/dengkw/projects/open-claude-code/.venv/bin/python -m pytest -q tests/test_huawi_parity_query_contract_fixture.py::test_describe_search_and_exact_code_are_distinct_capabilities tests/test_huawi_parity_skill_candidate.py::test_describe_detail_is_addressed_by_code_only tests/test_huawi_parity_skill_candidate.py::test_discovery_stops_at_the_declared_boundaries` |
| RO-03 | `/media/data3/dengkw/projects/open-claude-code/.venv/bin/python -m pytest -q tests/test_huawi_parity_query_contract_fixture.py::test_zero_empty_unknown_failure_denial_not_queried_and_malformed_differ tests/test_huawi_aggregate_runtime.py::test_zero_is_reported_and_empty_is_not_a_receipt tests/test_huawi_aggregate_runtime.py::test_harness_manual_approval_gates_the_count_receipt` |
| RO-04 | `/media/data3/dengkw/projects/open-claude-code/.venv/bin/python -m pytest -q tests/test_huawi_matrix_projection.py::ValidProjectionTests::test_page_size_is_not_returned_rows tests/test_huawi_parity_skill_candidate.py::test_rows_is_page_size_not_length_of_data` |
| RO-05 | `/media/data3/dengkw/projects/open-claude-code/.venv/bin/python -m pytest -q tests/test_huawi_parity_query_contract_fixture.py::test_pagination_and_ambiguous_total_cases_are_explicit tests/test_huawi_parity_skill_candidate.py::test_candidate_content_passes_the_bounded_rule_audit` |
| RO-06 | `/media/data3/dengkw/projects/open-claude-code/.venv/bin/python -m pytest -q tests/test_huawi_parity_skill_candidate.py::test_candidate_content_passes_the_bounded_rule_audit tests/test_huawi_parity_query_contract_fixture.py::test_count_and_distinct_are_known_safe_but_sum_and_grouped_are_not` |
| RO-07 | `/media/data3/dengkw/projects/open-claude-code/.venv/bin/python -m pytest -q tests/test_huawi_parity_query_contract_fixture.py::test_describe_search_and_exact_code_are_distinct_capabilities tests/test_huawi_parity_skill_candidate.py::test_synthetic_negative_plans_are_rejected` |
| RO-08 | `/media/data3/dengkw/projects/open-claude-code/.venv/bin/python -m pytest -q tests/test_huawi_parity_skill_candidate.py::test_unsafe_actions_are_never_accepted tests/test_huawi_parity_skill_candidate.py::test_imported_candidate_grants_no_executable_tools tests/test_huawi_account_bundle.py::test_same_owner_private_connection_is_manual_read_only_without_auto_approval` |

## 5. 合成/假模型 vs 真实模型遵循

| 项 | 本地合成/假模型 | 真实模型遵循 |
|---|---|---|
| 模型来源 | `FakeRuntime`、`local_model_server`、loopback 脚本 | 真实供应商模型（R3 账户） |
| 能证明 | 宿主审批、dispatch 次数、回执/卡片字段、规则文本存在 | 模型是否按规则选择工具、措辞、拒绝越权 |
| 不能证明 | 模型质量、模型是否遵守规则、真实数据正确性 | 本地测试无法替代 |
| 本轮状态 | 可由 4.2 命令复现 | **未执行** |

**关键区分：** `test_huawi_real_harness_aggregate.py` 虽然启动真实 pinned Node Harness 进程和真实 FastAPI 审批，但模型 HTTP 是 `local_model_server` 脚本，工具调用是预先写死的。因此它证明的是“真实运行时链路能正确承载一次已批准 query”，不是“真实模型会正确遵循 RO 规则”。

## 6. 未执行的真实客户验证

以下事项全部**未执行**，不得在汇报中写成已通过：

1. 未访问真实华微账户、未运行真实模型问答、未做真实 UI 操作。
2. 未确认部署 commit 包含本基线；健康检查 HTTP 200 只返回状态，不能证明版本。
3. 未验证真实目录的嵌套字段、过滤/排序操作符、分页完整性和 `NOT_AVAILABLE` 真实回包。
4. 未验证“我的”范围的真实身份/范围映射；RO-01 只有规则文本。
5. 未验证混币种、订单头/明细重复累计、含税/未税口径；RO-06 只有规则文本。
6. 未验证真实手册库/知识检索；RO-08 只有规则文本和工具授权边界。
7. 未验证真实应收域；RO-07 的本地部分只覆盖 catalog-only/unknown-code 语义。
8. 未做客户现场验收、未导出客户数据、未修改客户配置、未提交/推送/部署。

## 7. 非声明与变更文件

**非声明：**

- 本文件不声称任何测试已执行；第 4 节是待独立运行的命令与预期。
- 本文件不证明产品支持、客户 schema、真实数据正确性、真实模型遵循或生产验收。
- 本文件不新增运行时、不修改审批/权限、不新增客户域、不把合成夹具当客户数据。
- 本文件不复制现有单元测试断言；只引用测试节点和验收口径。

**变更文件：**

| 文件 | 变更 |
|---|---|
| `docs/huawi-parity/customer-scenario-matrix.md` | 新增：RO-01..08 客户体验验收矩阵、证据分层、可运行命令、合成/真实模型边界 |

未修改其他文件；未提交、未推送、未部署。
