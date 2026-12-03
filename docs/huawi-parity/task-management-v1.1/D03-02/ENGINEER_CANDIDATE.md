# D03-02 销售合同、区域和交付口径｜工程师候选结果

- 分支：`feat/huawi-v11-d03-erp-queries-20261203`
- 基线：`52015b3ebbe88e2be37ae99a02f10297e7af77ed`
- 日期：2026-12-03
- 状态：本地候选，未做客户验收

## 核心判断

**未发现需要修改产品运行时的 D03-02 本地缺陷。** 现有矩阵/计数投影在回执 `dataset` 与同一 query 不一致时失败关闭，并按“精确、有序的列名”绑定合同业务键、区域列和交付列；本次只新增 5 个组内合成测试，证明合同计数不能当作订单计数、业务键/区域/交付列不能被近似字段替换。剩余缺口是本地没有合同/交付对象夹具，也没有两端真实同题回执。

```text
合同 query（contract dataset + 精确字段）
    ├─ 同一 dataset、同一列名 ──> 可投影；区域筛选标记 scope_verified=false
    ├─ 回执是订单 dataset      ──> 失败关闭，无合同计数回执
    ├─ order_code 顶替 contract_code ─> 失败关闭
    └─ 空页 / isError          ──> 空结果 / 无回执，均不是合同零值
```

## 1. 已核事实（静态读取）

| D03-02 边界 | 既有实现/规则 | 核对结果 | 证据性质 |
|---|---|---|---|
| 合同与订单不混用 | `server/app/huawi_matrix_projection.py:390` `project_matrix_result`，`:404` dataset 等值检查；`server/app/huawi_aggregate_receipt.py:91` `project_count_receipt`，`:108` dataset 等值检查 | 在矩阵/计数回执路径，回执 dataset 与 query 不同即返回 `None`，不生成该路径的业务卡或计数回执；canonical table 的旧卡路径见第 2 节缺口 4 | 代码路径 |
| 明确业务键 | `huawi_matrix_projection.py:410-414` | 返回列名必须与 select 的字段/显式 alias 逐项相等，多列、少列、改名列均失败关闭 | 代码路径 |
| 区域筛选 | `huawi_matrix_projection.py:268` `filters_present`；`:561` `scope_verified=False`；`huawi_aggregate_receipt.py:168-179` | 筛选存在时只标记 `filtered=true`；矩阵回执始终 `scope_verified=false`；过滤计数回执保留请求摘要和 `applied_filters_status="not_reported"` | 代码路径 |
| 交付口径 | `huawi_matrix_projection.py:410-414`；`examples/huawi-parity-readonly/SKILL.md` 第 2 节 | `delivery_date`、`delivery_region_code` 与 `order_date`、`order_region_code` 只能按实际列名绑定；名称不同即失败关闭 | 代码路径 + 规则文本 |
| 合同/订单业务键规则 | `SKILL.md` 第 2 节（订单头与明细、客户区域/销售组织/送货地区分开）、第 5 节（只用已核实字段）、第 8 节（不替换对象）、第 9 节（零/空/失败分开） | 规则明确要求先拆对象、范围、指标、单位；不得用相近对象或字段替代 | 规则文本 |
| 区域筛选的规则校验 | `server/tests/test_huawi_parity_skill_candidate.py:238-242` `validate_query_plan` | `filters` 和 `order_by` 中未在 describe 字段集合内的字段返回 `unverified_field` | 测试辅助代码 |
| 区域/未发布字段夹具 | `fixtures/huawi-parity-query-contract/cases/query_fields_filters_order.json`：`query.filters.eq_region_published`、`query.filters.unpublished_field_rejected`、`query.ordering.unpublished_field_rejected` | 已发布 `region_code` 的 eq 过滤被记录为字段发布级证据；未发布 `internal_note` 过滤/排序被判拒绝 | 夹具有界 |
| 本地对象范围 | `fixtures/huawi-parity-query-contract/dataset/synthetic_sales.json:24-32` | 只有 `SYNTH-SALES-V1` 的订单字段（`order_code`、`region_code`、`product_code`、`currency_code`、`quantity`、`amount_cents`、`status_code`）；没有合同对象、合同号、交付日期或送货区域字段 | 夹具有界 |
| 零/空/失败 | `huawi_matrix_projection.py:477-495`；`server/app/runtime.py:144` `result_fact_metadata` | 数值 0 保留；空 data 归为 `valid_empty_result`；`isError`/`success=false` 不生成回执 | 代码路径 |

## 2. 真实缺陷与最小修复

**产品代码缺陷：未发现。** 本轮未修改 `server/app/`、共享鉴权、其他组文件、公共规则或夹具。

本地证据缺口（不是产品缺陷，不能用合成测试替代真实验收）：

1. **没有合同/交付对象夹具。** `synthetic_sales.json` 只有订单对象；现有夹具无法证明合同号、合同明细、交付日期或送货区域在客户侧的真实字段。新增测试用纯合成的 `SYNTH_CONTRACT_V1` 补本地契约检查，不声称映射客户 schema。
2. **宿主不校验筛选字段是否已发布。** `project_matrix_result` 只记录“有筛选”，`project_count_receipt` 只记录过滤计数摘要；字段发布校验在规则/测试辅助层（`validate_query_plan`）和 describe 层完成。若总控要求宿主硬校验，需要共享契约变更，本组不直接改。
3. **列名不能证明值语义。** 精确列名能阻止 `order_date` 顶替 `delivery_date`，但不能发现同名列内的值被交换（例如客户区域与送货区域的值互换）；这只能由真实回执和同题对照核实。
4. **通用 `business_result` 卡不带 `dataset`。** 矩阵/计数回执带 `dataset`，canonical 卡的对象身份只能从同一 `tool.started` 的已批准参数和审计事件核对。

## 3. 本轮新增

新增 `server/tests/test_huawi_d03_02_sales_contracts.py`，5 个用例：

| 用例 | 正/反例 | 断言重点 |
|---|---|---|
| `test_contract_count_is_not_an_order_count` | 正例+反例 | 合同 `COUNT(*)=3` 生成 `dataset=SYNTH_CONTRACT_V1` 的回执；合同计数 0 生成有效零值卡；订单 dataset 回执对合同 query 返回 `None`，无回执/业务卡；反向 query 也不接受合同回执 |
| `test_contract_business_key_binds_exactly` | 正例+反例 | `contract_code` 按精确列名投影；`order_code` 改名、`customer_region_code` 改名、额外 `internal_note` 列均返回 `None` |
| `test_region_filter_is_marked_unverified_and_empty_is_not_zero` | 正例+反例 | 区域过滤投影 `filtered=true`、`scope_verified=false`、`global_coverage=false`、`complete=null`；矩阵回执同样 `filtered=true`、`scope_verified=false`；空 data 归为 `valid_empty_result`，无计数回执；`isError` 无任何回执 |
| `test_delivery_columns_do_not_substitute_order_or_customer_region` | 正例+反例 | `delivery_region_code`、`delivery_date` 精确投影；`order_region_code`、`delivery_region`、`order_date` 改名或缺少交付列均失败关闭 |
| `test_filtered_contract_count_binds_request_digest_not_order_scope` | 正例+反例 | 区域过滤合同计数保留 64 位请求摘要、`requested_filter_count=1`、`applied_filters_status="not_reported"`、`scope_verified=false`，回执不含原始区域值；订单 dataset 回执返回 `None` |

测试中的 `SYNTH_CONTRACT_V1`、`SYNTH_SALES_ORDER_V1`、`contract_code`、`delivery_region_code`、`delivery_date` 都是为本测试发明的，不是客户 schema 或真实字段。

## 4. 精确可运行命令

在 `server/` 目录执行（不安装依赖）：

```bash
cd /media/data3/dengkw/projects/open-claude-code/.runtime/huawi-live/worktrees/HW-036-v11-D03/server

/media/data3/dengkw/projects/open-claude-code/.venv/bin/python -m pytest \
  tests/test_huawi_d03_02_sales_contracts.py -q -p no:cacheprovider
```

预期：`5 passed`。若上述解释器不存在，改用总控已配置的同一 pytest 解释器。

最小纯函数回归：

```bash
/media/data3/dengkw/projects/open-claude-code/.venv/bin/python -m pytest \
  tests/test_huawi_d03_02_sales_contracts.py \
  tests/test_huawi_matrix_projection.py \
  tests/test_huawi_aggregate_receipt.py \
  tests/test_huawi_parity_query_contract_fixture.py \
  tests/test_huawi_parity_skill_candidate.py -q -p no:cacheprovider
```

说明：

- **本轮未执行任何测试**：当前会话没有命令执行工具。以上“预期 5 passed”是代码路径静态核对，不是已观测回执；以总控独立运行的原始输出为准。
- 上述回归均为纯函数/夹具检查，不需要 Node、模型、MCP、网络或客户账号。
- 不把未执行写成通过；不把合成测试写成客户验收。

## 5. 预期正反例（具体值）

正例：

- 合同 query `dataset=SYNTH_CONTRACT_V1`，select `contract_code, region_code, delivery_region_code, delivery_date`，回包两行含 `SYNTH-CT-001`、`SYNTH-DR-01`、`2027-01-15`：投影成功，列名逐项一致，业务卡保留合同号和交付字段。
- 合同 `COUNT(*)=3`：计数回执 `dataset=SYNTH_CONTRACT_V1`、别名 `contract_count`、值 3；`COUNT(*)=0` 生成值 0 的有效回执卡。
- 带 `region_code eq SYNTH-R1` 的合同计数：回执 `requested_filter_count=1`、`scope_verified=false`，不声称筛选已执行或范围已核实。

反例：

- 合同计数 query + 订单 dataset 回执：`None`，无 `count_receipt`/`business_result`/`matrix_receipt`。
- 合同 query + 回执列 `order_code` 顶替 `contract_code`：`None`。
- 合同 query + 回执列 `customer_region_code` 顶替 `region_code`：`None`。
- 合同 query + 回执列 `order_region_code`、`delivery_region` 或 `order_date` 顶替交付列：`None`。
- 合同 query + `data=[]`：`valid_empty_result`，不是合同零值；无计数回执。
- `isError=true`：无业务卡、无矩阵/计数回执；不得写成 0。
- 区域过滤合同 query + 订单 dataset 计数回执：`None`。

## 6. 后置真实验收条件

1. 在两端已授权的同一代表场景，使用**同一合同对象、同一区域维度、同一交付口径、同一统计粒度和等价可核范围**；记录测试日期、账号角色（不记录凭据）、版本和原始问题。
2. 先分别取得合同对象和销售订单对象的精确 describe code 与字段详情；合同号、订单号、合同明细行号、订单明细行号必须是当前授权目录实际返回的字段，不能用品名、标题或标签代替。
3. 明确用户问的是哪个区域：客户区域、销售组织还是送货区域；明确交付口径是交付日期、交付状态还是交付数量/金额。没有证据时保留待验证，不猜测。
4. 正例：分别取得合同计数和订单计数，证明两者是不同 dataset/业务键；同题与小管宝核对字段、内容、数量、状态或可见操作，差异给出可复核原因。
5. 零值/空页/失败/拒绝：各保留一次原始回执，证明合同计数 0 未被写成订单计数，空页未被写成零，失败/拒绝未被写成 0。
6. 区域筛选：保留筛选字段、操作符、值、请求摘要和原始回执；确认结果回执是否回报已应用筛选。宿主的 `scope_verified=false` 不能替代真实范围核实。
7. 只有同题原始证据支持实测相对分 ≥1，才由总控按标准编制验收结论；合成测试不能替代真实业务验收。

## 7. 变更文件

- 新增：`server/tests/test_huawi_d03_02_sales_contracts.py`（5 个合成契约用例）
- 新增：`docs/huawi-parity/task-management-v1.1/D03-02/ENGINEER_CANDIDATE.md`（本文件）
- 未修改：`server/app/` 运行时、共享鉴权、其他组文件、公共规则、夹具和既有测试
