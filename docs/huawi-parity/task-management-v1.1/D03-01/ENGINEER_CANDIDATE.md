# D03-01 设备备件｜工程师候选结果

- 分支：`feat/huawi-v11-d03-erp-queries-20261203`
- 基线：`1a9eb802e86d64f44145331be3d1a2ee69849fbd`
- 日期：2026-12-03
- 状态：本地候选，未做客户验收

## 核心判断

**未发现需要修改产品运行时的 D03-01 本地缺陷。** 现有严格投影已经把“对象/字段绑定、零单元格、空页、失败/拒绝”分开；本次只新增 1 个组内合成验收测试（5 例），不改共享 runtime、鉴权或其他组文件。剩余缺口是两端真实账号下“同对象、同范围”的设备备件原始回执，本地无法生成。

```text
describe 精确 code ──> 已发布字段
query 同一 dataset/范围 ──> structuredContent
    ├─ 成功且单元格为 0 ──> 有效零值回执（不是空）
    ├─ 成功但 data=[]   ──> 空页/空结果（不是零）
    └─ isError/拒绝/失败 ─> 无业务卡、无计数回执（不是零）
```

## 1. 已核实的实现（静态读取）

| D03-01 边界 | 既有实现 | 读取到的行为 | 证据性质 |
|---|---|---|---|
| 同对象 | `server/app/huawi_matrix_projection.py:390` `project_matrix_result`；`:600` `matrix_receipt_metadata` | 回包 `dataset` 必须与同一 query 参数完全相等，否则失败关闭；`matrix_receipt.dataset` 保留对象 code | 代码路径 |
| 同范围 | 同上；`server/app/huawi_aggregate_receipt.py:91` `project_count_receipt` | 只绑定同一已批准 query 的筛选/分页参数；`scope_verified` 始终为 `false`，不把结果写成权限范围或全量 | 代码路径 |
| 字段选择 | `huawi_matrix_projection._select` / `_stock_unit_sum_select`；`huawi_aggregate_receipt._request` | 返回列名必须与 select 的字段或显式 alias 逐项相等；库存 SUM 仅接受已观察的 `erp_inv_main_account` + `Unit_Name` + `Current_Qty` | 代码路径 |
| 零值 | `huawi_matrix_projection.py:477-495`；`huawi_aggregate_receipt.py:155` | 数值 `0` 单元格 -> `valid_table`、`zero_cell_count>0`、`empty=false`；COUNT/COUNT DISTINCT 的 `0` 进入严格计数回执 | 代码路径 |
| 空页/空结果 | 同上 `:480-494` | `data=[]` 且 `total=0` -> `valid_empty_result`；越界空页 -> `valid_empty_page`；均不是零单元格 | 代码路径 |
| 失败/拒绝 | `project_matrix_result` 的 `_payload`；`result_fact_metadata`；`harness_tools.invoke` | `isError/is_error` 或 `success=false` 时不生成 `matrix_receipt`/`business_result`/`count_receipt`；拒绝时 0 次 dispatch（既有 runtime 测试） | 代码路径 + 既有测试节点 |
| 不换对象 | `examples/huawi-parity-readonly/SKILL.md` 第 8 节；`project_matrix_result` dataset 等值检查 | 近似对象/相邻数据集不得静默替换；投影层对 dataset 不匹配直接返回 `None` | 规则文本 + 代码路径 |
| 字段未发布 | `examples/huawi-parity-readonly/SKILL.md` 第 3 节；`fixtures/huawi-parity-query-contract/cases/query_fields_filters_order.json` | 规则要求只使用 describe 详情实际返回的字段；夹具把未发布字段分类为拒绝 | 规则文本 + 夹具有界 |
| 零与失败分开 | 以上投影 + `server/tests/test_huawi_aggregate_runtime.py::test_zero_is_reported_and_empty_is_not_a_receipt` | 既有测试已断言 `0` 有回执、空结果无回执、拒绝无回执 | 既有测试节点 |

## 2. 本轮新增（仅测试，无产品代码改动）

新增 `server/tests/test_huawi_d03_01_equipment_parts.py`，5 个用例：

| 用例 | 正/反例 | 断言重点 |
|---|---|---|
| `test_same_object_receipt_binds_dataset_fields_and_preserves_zero_stock` | 正例 | 同一 `SYNTH_SPARE_PARTS_V1` 查询/回包；receipt 的 dataset 一致；返回行 2；`stock_qty=0` 保留；`total_rows/complete` 未知；`scope_verified=false` |
| `test_other_object_and_unselected_columns_fail_closed` | 反例 | 相邻对象 `SYNTH_EQUIPMENT_V1`、多出列、改名列均返回 `None`，且不生成 matrix/business/count 回执 |
| `test_empty_page_and_failure_are_not_a_zero_stock_receipt` | 反例 | 空结果归为 `valid_empty_result`，无 count 回执；`isError` 与 `success=false` 都不生成业务卡 |
| `test_ungrouped_count_zero_is_a_receipt_but_empty_and_failure_are_not` | 正例+反例 | `COUNT(*)=0` 生成值 0 的严格计数回执；空 data 无回执并给出 `count_result_evidence_incomplete`；`isError` 无回执 |
| `test_observed_stock_wire_shape_is_bound_and_zero_is_not_empty` | 正例+反例 | 已观察库存线形状 `erp_inv_main_account`/`Unit_Name`/`Current_Qty` 的零值保留；带筛选的同形状请求不被投影；dataset 不匹配被拒 |

测试中的 `SYNTH_SPARE_PARTS_V1` 是纯合成对象，不是客户 schema；`erp_inv_main_account` 只复用仓库已观察到的库存线形状，不据此断言客户“设备备件”对象就是库存主账户。

## 3. 精确可运行命令

在 `server/` 目录执行（解释器使用主控已配置的同一套依赖，不安装新依赖）：

```bash
cd /media/data3/dengkw/projects/open-claude-code/.runtime/huawi-live/worktrees/HW-036-v11-D03/server

/media/data3/dengkw/projects/open-claude-code/.venv/bin/python -m pytest \
  tests/test_huawi_d03_01_equipment_parts.py -q -p no:cacheprovider
```

预期：`5 passed`。若上面的解释器路径不存在，改用主控已配置的同一 pytest 解释器；不要安装依赖。

最小回归组合：

```bash
/media/data3/dengkw/projects/open-claude-code/.venv/bin/python -m pytest \
  tests/test_huawi_d03_01_equipment_parts.py \
  tests/test_huawi_matrix_projection.py \
  tests/test_huawi_matrix_runtime.py \
  tests/test_huawi_aggregate_runtime.py \
  tests/test_huawi_parity_query_contract_fixture.py -q -p no:cacheprovider
```

说明：

- `test_huawi_d03_01_equipment_parts.py` 是纯函数/投影检查，不需要 Node、模型、MCP 或网络。
- `test_huawi_matrix_runtime.py` 依赖固定 Node Harness；运行时不存在时该模块会 skip，**skip 不是 pass**。
- **本轮未执行任何测试**：当前会话只有文件读写/检索工具，没有命令执行工具。以上“预期”来自代码路径静态核对，不是已观测通过记录；通过与否以总控独立运行的原始输出为准。

## 4. 预期正反例（具体值）

正例：

- `SYNTH_SPARE_PARTS_V1`，select `part_code, stock_qty`，回包 `data=[["SYNTH-PART-001",0],["SYNTH-PART-002",5]]`：投影成功，`returned_rows=2`，`zero_cell_count=1`，`empty=false`，结果卡保留 `stock_qty=0`。
- `erp_inv_main_account`，select `Unit_Name, SUM(Current_Qty) AS stock_qty_sum`，group by `Unit_Name`，回包 `data=[["SYNTH-UNIT-A",0],["SYNTH-UNIT-B",12.5]]`：`stock_unit_sum=true`，零值保留，`aggregate_value_verified=false`。
- 同一对象 `COUNT(*)=0`：严格计数回执的 `part_count=0`，结果卡行 `{"part_count":0}`。

反例：

- 回包 dataset 改为 `SYNTH_EQUIPMENT_V1` 或 `erp_inv_other_account`：`None`，无业务卡/回执。
- 回包多出 `internal_note` 列或把 `part_code` 改名为 `equipment_code`：`None`。
- `data=[]`：归为 `valid_empty_result`，无计数回执；不得写成“业务为零”。
- `isError=true` 或调用 `success=false`：无 `matrix_receipt`、`business_result`、`count_receipt`；不得写成 0。
- 已观察库存形状带 `filters`：`None`；当前特别契约不认证带筛选的范围，需另行取得真实回执。

## 5. 现有证据边界

1. **没有客户登录/真实业务数据**：未访问客户 ERP、MCP、凭据、生产或外部服务；本候选不包含真实账号、对象 code、字段值或答案。
2. **没有两端正式回执**：PRD 要求的“开物 vs 小管宝”同题同范围原始回执未取得，不能计算实测相对分，也不能写成 D03-01 已验收。
3. **对象映射未证明**：本地只有已观察的库存主账户线形状（`erp_inv_main_account`），没有证据证明它就是 PRD 的“设备备件”对象；客户真实 dataset code、字段名和目录未在本地出现。
4. **测试未运行**：见第 3 节；不把静态预期写成通过。
5. **字段发布校验在宿主侧不完整**：规则要求只使用 describe 详情返回的字段，但 `project_matrix_result` / `project_count_receipt` 只校验请求与回包的形状和对象绑定，不重新比对 describe 发布字段；实际依赖模型遵守规则和远端工具拒绝。若总控认为需要硬校验，这是共享契约变更提案，不在本组直接修改。
6. **通用结果卡不带 dataset**：`project_business_result` 生成的 canonical 卡没有 dataset 字段；矩阵/计数回执带 dataset。 canonical 卡的对象身份只能从同一 `tool.started` 的已批准参数和审计事件核对。

## 6. 后置真实验收条件

1. 在两端已授权的同一代表场景，使用同对象、同筛选、同统计粒度、等价可核范围；记录测试日期、账号角色（不记录凭据）、版本和原始问题。
2. 保留 describe 的精确 code/字段详情，以及 query 的原始参数和原始回执；对象 code 必须来自当前授权目录，不能用品名或标签代替。
3. 正例：取得同对象同范围的设备备件回执，和小管宝同题结果逐项核对字段、内容、数量、状态或可见操作；差异给出可复核原因。
4. 零值：取得一次成功查询中的真实零值单元格，说明 dataset/字段/范围/时间/单位；另有一次空页和一次失败/拒绝，证明三者未混写。
5. 反例：对象不匹配、字段未发布、缺授权、空页、失败时，分别保留“未换对象、未外推、未写成零”的原始轨迹。
6. 只有同题原始证据支持实测相对分 ≥1，才由总控按标准编制验收结论；合成测试不能替代真实业务验收。

## 7. 变更文件

- 新增：`server/tests/test_huawi_d03_01_equipment_parts.py`（5 个合成契约用例）
- 新增：`docs/huawi-parity/task-management-v1.1/D03-01/ENGINEER_CANDIDATE.md`（本文件）
- 未修改：`server/app/` 运行时、共享鉴权、其他组文件、公共规则文件、夹具和既有测试
