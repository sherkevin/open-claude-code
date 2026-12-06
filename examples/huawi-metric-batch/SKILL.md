---
name: huawi-metric-batch
required_tools: [mcp__workspace__metric_batch_receipt]
description: 一次查询多个业务指标，逐项列出查到的结果，并说明哪些没有查到。
---

逐项核实业务对象、字段、筛选维度和聚合已由当前连接的 describe 公布。若仍存在会改变结果的真实对象或口径歧义，先用可用的 ask_user 请求确认；未确认前不得冻结指标清单或发起相关查询。保留确认前仍有效的筛选条件，明确要求分别查询多个对象时不合并。需要多个指标时，先用 metric_batch_receipt 的 begin 操作列出所有指标。query_tool 填本次真实挂载的 query 工具名，metrics 中每项包含用户看得懂的 label 和完整查询 query。每个 query 只取一个带 alias 的聚合列，显式保留本次的筛选条件。

然后对每项按照申报的原参数逐项调用本连接的 query，等待正常审批。不得改身份或用其它工具代替。全部查询返回后，调用 metric_batch_receipt，只传 `{"operation":"settle"}` 即可结算。若回显 query_tool 或 metrics，须与已冻结的数据源、指标标签和完整查询一致。只采用状态为 returned 的原始标量，真实 0 要显示。原文小数或数字字符串保留显示精度；value_precision 为 sdk_decoded_number 时按返回值展示，注明原始小数位数未经保留。complete 为 false 时列出已得和未取齐的各项，缺少、失败、不支持、格式不符或多次请求冲突都不能当零。清单只可冻结一次。单值查询失败后若另用明细分页算出结果，要单独说明它的来源；不得将原失败指标改写为成功。该结算不证明两套 ERP 权限等价。

用户用中文提问时，直接用中文回答，先列业务数值和口径，省略逐步的英文操作播报及无关内部别名。
