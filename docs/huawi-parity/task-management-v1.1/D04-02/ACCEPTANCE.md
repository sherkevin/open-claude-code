# D04-02｜验收报告（本地阶段通过，正式对标待验）

- 对应 [PRD](PRD.md)、[工程师候选](ENGINEER_CANDIDATE.md)。
- 2026-12-03，总控独立复核；基线 52015b3ebbe88e2be37ae99a02f10297e7af77ed；工程师 Session 130176bd-e33d-4151-8c21-0592e2c7e2c4。

| 条件 | 实测结果 | 结论 |
|---|---|---|
| 双指标看板独立来源、单位、零值和缺失条件 | 前端三文件69项通过，不伪造第二面板 | 本地通过 |
| 中文筛选下批次摘要与计数回执一致 | 真实原实现离线重现哈希不一致；总控统一新回执摘要为旧计数回执已有的ASCII JSON编码，保留内部签名与权限校验 | 本地修复通过 |
| 旧版恢复与历史精确证明 | 仅接受同一查询的精确旧/新摘要；旧计数摘要不变；错误摘要继续拒绝；后端79项通过，覆盖批次、计数、恢复与历史 | 本地通过 |
| 原生与开物正式同题看板、实际客户筛选及分母 | 尚未执行 | 待验 |

原始证据：VIP 原项目 `.runtime/huawi-live/evidence/consolidation-20261203/deep-closeout/execution-20261203/parallel-claude-round2-v11/` 下 D04-unicode-red.log、D04-digest-regression.log、D04-frontend-regression.log、independent-retest-exits.txt。

实际命令：`pytest -q -p no:cacheprovider tests/test_huawi_private_metric_batch.py tests/test_huawi_aggregate_receipt.py tests/test_metric_recovery.py tests/test_metric_settlement_history.py`；`vitest run src/privateMetricDashboard.test.tsx src/businessDashboard.test.tsx src/businessShareChart.test.tsx --reporter=dot`。结果后端79通过、前端69通过。

结论：总控在独立分支完成跨模块缺陷修复与本地验收，未改前端来源验证、权限、客户数据或线上；真实对标后置，不提前提高相对分。
