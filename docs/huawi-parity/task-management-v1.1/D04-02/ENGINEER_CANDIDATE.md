# D04-02 双指标看板｜工程师候选结果

日期：2026-12-03。分支：`feat/huawi-v11-d04-visual-export-20261203`。基线：`52015b3ebbe88e2be37ae99a02f10297e7af77ed`。
范围：只核 `PrivateMetricDashboard.tsx`、`settledDashboard.ts` 及看板专属测试；未改共享结果入口、鉴权或后端，未修改其他工作树。测试未在本会话执行（按约定由总控运行），以下均为静态核查。

## 核心判断

双指标看板的两份独立计数、单位和来源绑定成立，缺一份或任一份不完整时不会伪造第二面板。未发现需要修改前端专属组件的确切缺陷，因此**没有改产品代码**。另发现一处跨模块问题：带非 ASCII 筛选值的已核实指标会被前端误判为不可用（失败关闭，不会伪造数字）；最小正确修复在后端摘要规范化，按本项“不改后端”限制未实施。

## 已核实事实

| 审查点 | 核查结果 | 证据 |
|---|---|---|
| 两份独立结果 | 每个指标必须有独立 `tool_call_id`；同一回执或同一查询哈希或同一标签重复即整板拒绝；两份均须绑定到结算开始前完成的 query 回执 | `client/src/settledDashboard.ts:45-66` |
| 指标单位 | 每项强制 `field='*'`、`aggregate='count'`、`value_precision='structured_integer'`、非负安全整数；面板单位固定“条”，不会把 SUM/金额或小数混入 | `client/src/settledDashboard.ts:55`、`client/src/PrivateMetricDashboard.tsx:31` |
| 来源不串用 | 数据集、select 别名、计数回执单元格、业务结果卡单元格四处数值一致；每项单独显示“查询回执 {receiptId}” | `client/src/settledDashboard.ts:51-68`、`client/src/PrivateMetricDashboard.tsx:32` |
| 缺一份不伪造 | 有效指标少于 2 项返回 `undefined`；任一项结构、数值或绑定不一致时整板失败关闭；非 returned 项计入“另有 N 项未取得可核实的数字” | `client/src/settledDashboard.ts:42,47-71`、`client/src/PrivateMetricDashboard.tsx:35` |
| 零值 | `exactCount` 接受 0；测试断言 0 面板保留 | `client/src/settledDashboard.ts:8`、`client/src/privateMetricDashboard.test.tsx:32-38` |
| 透明度 | 未验证范围时显示“账套、组织与可见范围尚未另行核实”；筛选未回显时逐项提示；九套预设主题 | `client/src/PrivateMetricDashboard.tsx:32-35`、`client/src/dashboardThemes.json` |
| 回退路径 | 结算失败时不造看板；只列出逐项已核实的无筛选计数，并附各自回执编号 | `client/src/settledDashboard.ts:77-103`、`client/src/DashboardAnswer.tsx:12-16` |

说明：`businessDashboard.test.tsx` 主要覆盖“看板”请求路由和普通结果卡；双指标结算板的专属用例在 `client/src/privateMetricDashboard.test.tsx`，两份文件都已核查。

## 发现的问题（未改前端）

**现象**：带筛选条件的指标，若筛选值含中文等非 ASCII 字符，即使回执与数值都真实，`settledDashboard` 也会拒绝该指标；当两项都如此时整板不显示。

**原因**：批次回执的 `item.query_sha256` 用 `ensure_ascii=False` 规范化后取哈希；计数回执的 `request_sha256` 用 `ensure_ascii=True` 规范化后取哈希。两者对同一查询在非 ASCII 字符上产生不同字节，前端却要求两者严格相等：

- `server/app/private_metric_batch.py:67-68,371`（`ensure_ascii=False`）
- `server/app/huawi_aggregate_receipt.py:36-51,175-179`（`ensure_ascii=True`）
- `client/src/settledDashboard.ts:61,64`（要求两个哈希相等）

示例：筛选值 `张三` 在批次哈希中按原字符编码，计数回执摘要先把中文转成 U+5F20/U+4E09 的 JSON 转义形式再哈希，两者 SHA-256 不同。

**为何未修前端**：前端无法在同步渲染路径重算后端 `ensure_ascii=True` 的摘要；删除相等检查会削弱“来源不串用”的验证强度。最小正确修复是让后端两处使用同一规范化（建议 `_filtered_count_request_digest` 与 `canonical_query` 对齐），属共享/后端范围，需总控另行派工或批准。当前行为是失败关闭：不显示看板，但不会伪造第二项或错误数值。

## 测试命令与预期

```bash
cd client && npm test -- src/privateMetricDashboard.test.tsx src/businessDashboard.test.tsx
# 等价：cd client && npx vitest run src/privateMetricDashboard.test.tsx src/businessDashboard.test.tsx
```

预期：两文件全部通过。双指标用例覆盖双面板、零值、九个主题、缺失/冲突/重复/丢弃回执不生成看板、独立计数回退；本次未新增测试，因为未改产品代码。上述筛选摘要问题现有夹具均为无筛选计数，测试不会暴露它。

## 真实对标后置条件（本次未做）

1. 授权账号下用同一原始问题、同对象/筛选/统计粒度分别请求原生与开物双指标看板；记录日期、角色、版本、问题，不记录凭据。
2. 核对两块面板的指标名、各自数值、来源回执是否一一对应；零值是否保留；缺一项时是否只显示一项能核实的结果、绝不补造第二块。
3. 专门加一组带中文筛选值的双指标问题：当前预期为“不生成看板”（失败关闭）；待后端摘要规范化修复后，预期正常生成两块已核实面板。此结果决定该问题是否单独立项。
4. 保留两端原始回执和页面可见结果；合成测试与本文档不能替代原生验收。总控独立验收并核实合入后才可标记完成。
