# 开物对标持续推进：唯一任务计划

目标：以官方 DeepSeek Harness 的通用能力和 Codex 的交互/持续执行为对标，复用成熟开源模块，保留开物企业权限、内网 MCP、业务数据边界。先检查 AGENTS.md 和 docs/architecture/OPEN_SOURCE_STACK.md。每次按一个可独立验收的增量推进；禁止重写已有通用内核或假称生产验收。所有开发临时数据放 data3。

## 当前状态与执行顺序

| 阶段 | 内容 | 状态 |
|---|---|---|
| 基线 | 320e9d7 的反馈、一次/每日/每周智能体任务；生产真实 MCP 自动查询已验收 | 已上线 |
| 开源选型 | fb2ffe0，官方 schedule domain、Mem0 2.2.1 隔离验证 | 已合入 |
| A1 | 官方 Cron/RRULE 规则引擎通过薄适配器接入原持久队列及前端高级规则入口 | c42d040 已合入主线，隔离验收通过，未上线 |
| A2 | 全局定时任务中心、编辑、暂停/恢复、立即运行、自然语言创建 | 周期暂停/安全恢复、全局任务中心、编辑、立即运行、自然语言创建/查询/修改及隔离回退闸门通过验收；自然语言创建/修改及拒绝审批真实浏览器 3/3 通过；生产变更文件基线已对账，覆盖版本隔离 34/34 通过；实时发布闸门受阻，未上线 |
| A3 | 反馈回执、我的反馈、状态/解决说明与逐消息入口 | 本人回执/历史/处理状态、管理员处理说明、逐回答快捷入口和站内处理结果通知已隔离验收；未上线 |
| B | 官方 Goal 状态、round driver 与预算/检查点恢复 | 开物真实浏览器支持显式授权、启动一轮、刷新及停止后续。单轮可走工具审批和子任务；进程中断后可读回且不重放。单轮上限已从用户界面隔离实测，回环派工、重试和重启结算见[逐笔验收](../evidence/KAIWU_GOAL_ROUND_BUDGET_2026-11-27.md)。真实供应商费用、可执行的生产封顶和无人值守多轮仍待验。 |
| C | 官方持久子智能体、子智能体通信、Team 任务板及多层协作 | 浏览器实测启用、创建、认领、刷新及完成各写一次；运行中可撤销管理授权。一轮 Goal 实际收回两个子任务结果，取消父轮后两个均停止，回环服务取消后收件 0 次。任务板条目仍须与执行派工分别看待。 |
| D | Mem0 派生索引适配、中文记忆质量和隔离评测 | 本人显式维护 API、真实 Service 与 Mem0 2.2.1 同进程联调通过（2 位用户、3 个会话、8 项检查）。开物记忆面板的中文录入、显式同步、带来源查询及刷新恢复已在真实浏览器通过。固定合成向量验证隔离、来源、重启、服务故障回退与逻辑退役；生产工厂准入、真实语义质量和物理处置待验。 |
| E | 终端/Jobs/工作区/Codex App Server 与受控浏览器环境 | 可在会话工程入口直接输入首问并追踪同一请求。隔离实测中位首文单跑 4.453 秒、四组并发 8.141 秒（各 2 次），同机 Codex CLI 为 2.840 / 2.121 秒。刷新、按旧请求编号找回和原第二轮取消路径见[首问实测](../evidence/KAIWU_CODEX_FIRST_REQUEST_2026-11-27.md)。固定 0.165.0、隔离内网回环提供方。整服务重启后精确核回 completed/interrupted，无重复模型请求。真实外部提供方、统一运行队列、工程工具授权及生产部署待验。 |

## A1 实现和验收

复用固定源码 fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159 的 Schedule domain。server/harness/schedule_rules.mts 只传时间规则、时区与时间参考，不传真实任务正文或凭据；server/app/official_schedule_rules.py 限时调用、不继承环境凭据、校验 upstream commit 与 tracked diff。高级规则用原 SQLite 持久记录、队列、权限和实际运行回执；不另开 Host scheduler。不触碰旧的 daily/weekly 算法和已存在计划的权限。高级规则错过多次只补最近一次；记录合并批次，不冒充精确漏跑次数。有限 RRULE 最后一个 occurrence 独立执行，series exhausted 不代表成功。引擎不可用暂停计划，不降级猜测时间。

A1 在独立 worktree /media/data3/dengkw/projects/kaiwu-official-schedule-rules-20261125。前端 26 项回归及生产路径构建通过；后端原有调度、消息队列及新增官方规则联调 21 项通过。新增创建并发限制后，5 项官方规则专项测试再次全部通过；前端 26 项再次通过。测试用合成会话/执行器，未在真实业务系统创建高级周期任务。

## A3 反馈回执与状态查询（2026-11-25 并行独立切片）

A1 工作树仍有开发活动时，独立工作树 kaiwu-feedback-tracking-20261125 完成不冲突的反馈功能；没有重复改写 A1 调度。A1 合入后，本切片基于 c42d040 重放。本人反馈 GET 只返回本会话最近 100 条；已有管理员状态通过弹窗查询和手动刷新可见。复用现有 FastAPI/SQLite、React 与官方 feedback 不唤醒 Agent 的契约。端到端验证用实际 Chromium、实际工作台、隔离数据库，不触发模型和客户业务。证据 [反馈验收](../evidence/KAIWU_FEEDBACK_TRACKING_2026-11-25.md)。下一步仍先做 A2，不因 A3 切片提前而改变总体优先级。

## A2.1 周期暂停与安全恢复（2026-11-25）

已在独立候选工作树实现会话内暂停与恢复，原失败 occurrence 的人工确认持久化，未来周期不重放旧运行；已提交 occurrence 不因暂停被撤销，活动 occurrence 拒绝恢复。直接调用固定版官方规则模块计算 Cron/RRULE 未来周期，用户恢复与创建共享单槽计算限制。18 项后端、6 项前端组件、TypeScript 与生产路径构建通过；尚未真实浏览器交互验收或上线。证据见 [周期任务生命周期验收](../evidence/KAIWU_SCHEDULE_LIFECYCLE_2026-11-25.md)。下一步为全局任务中心与编辑、立即运行、自然语言创建；仍须完成重启、回退闸门和负载验证。

## A2.2 全局任务中心（2026-11-25）

已实现当前用户全部会话的任务目录、分页、计划与执行历史、暂停/恢复/取消及关联会话跳转。沿用原 SQLite/FIFO 及授权接口，新增两个目录索引，不另建调度器。后端组合 38 项、前端 13 项、真实浏览器 5 项全部通过，生产路径构建通过。详见 [全局任务中心验收](../evidence/KAIWU_SCHEDULE_CATALOG_2026-11-25.md)。创建仍从会话侧栏进入；未上线。下一步编辑、立即运行、自然语言创建，继续原发布闸门。

## A2.3 计划编辑（2026-11-25）

全局目录之后，Codex 工程师实际启动但模型连接失败并退出，未产生改动；另一种启动被工具阻止。总控直接在同一独立工作树完成编辑，保留历史执行、原权限/频率类别及暂停状态，官方高级规则重新计算。24 项后端、17 项前端、3 项真实浏览器通过，生产路径构建通过。详见 [计划编辑验收](../evidence/KAIWU_SCHEDULE_EDIT_2026-11-25.md)。立即执行、自然语言创建待做；未上线。下一轮派工必须核查模型成功返回、执行事件和实际文件变化；若无活动工程师或工程师退出，直接接续下个切片，不以派发或定时启用等同于开发。

## A2.4 立即执行（2026-11-25）

总控直接完成单次提前执行和周期额外执行，复用原持久 FIFO/业务权限及原计划记录。请求键/计划版本绑定，原子生成真实执行回执，拒绝近期重复、活动实例、未确认失败及临近正常周期的额外运行。43 项后端、3 项真实 Harness 联调、20 项前端和 3 项真实浏览器全部通过，生产路径构建通过。见 [立即执行验收](../evidence/KAIWU_SCHEDULE_RUN_NOW_2026-11-25.md)。未上线。下一切片为自然语言创建及管理计划；随后完成正式发布闸门与负载/回退演练。

## A2.5 自然语言创建（2026-11-25）

固定官方 schedule_create 契约与规则计算接入现有 Harness 宿主；完整计划本人确认，原队列和权限不变，单轮唯一回执。7 项专项、1 项真实 Harness 联调、17 项前端、TypeScript 与构建通过。组合回归 119 项通过；18 项既有 profile 夹具失败复现于主线，修复测试夹具后完整 profile 61/61，其他 76 项组合已通过。详见 [自然语言创建验收](../evidence/KAIWU_SCHEDULE_NATURAL_LANGUAGE_2026-11-25.md)。未上线、未完成浏览器验收；反馈解决说明已在 A3.1 补齐浏览器验收；下一步补自然语言管理及发布前闸门。

## A3.1 管理员反馈处理说明（2026-11-25）

接续原候选而非重写：基于 22487b2 完成处理状态/说明显式发布、本人历史显示、乐观版本冲突拒绝、撤回说明与旧客户端兼容。5 项后端、7 项前端、真实 Chromium 5 项及生产路径构建全部通过。修复原浏览器测试未展开工作空间管理菜单的问题，使用 data3 短临时目录。详见 [处理说明验收](../evidence/KAIWU_FEEDBACK_RESOLUTION_2026-11-25.md)。逐消息快捷反馈和通知仍待做；未上线。下一步自然语言管理与调度发布前闸门。

## A2.6 调度重启、回退闸门和混合负载（2026-11-25）

复用原持久队列，新增旧版回退保护脚本 scripts/kaiwu_schedule_rollback.py，阻止存在活动任务、待发队列或未交付高级周期实例时进行不安全回退；只在停机、检查 token 一致且显式确认后暂停旧版不识别的活动周期。完整旧版 320e9d7 在隔离升级数据库中启动、再切回新版均通过；重启后请求和运行保持唯一。修复普通周期积压挤占高级周期名额问题。36 项调度组合测试、完整旧版启动 1 项、与最新反馈版本合并后 11 项全部通过。30 项混合计划在两次复验中均唯一入队，6 次扫描累计 5.557 / 5.803 秒，不代表生产 SLA。见 [调度发布与回退保护](../evidence/KAIWU_SCHEDULE_RELEASE_GUARD_2026-11-25.md)。未进行生产切换，仍需精确生产基线和实际发布条件验证；接续自然语言查看/管理计划及真实浏览器验收。

## A2.7 自然语言查询计划（2026-11-25）

复用固定版官方 schedule_list / schedule_view 参数契约及现有权威 SQLite 记录，工具范围限定当前人工会话，禁止跨会话、递归定时或子智能体查询，不新增业务权限。98 项后端、2 项真实 Harness（合成服务）、20 项前端和生产构建均通过。见 [自然语言查询验收](../evidence/KAIWU_SCHEDULE_NATURAL_READ_2026-11-25.md)。未上线。下一项是自然语言修改与取消，随后真实浏览器及正式发布验收。

## A2.8 自然语言管理计划（2026-11-25）

复用固定官方 schedule_edit 契约，提取既有网页编辑、暂停、恢复、取消的公共事务核心。本人批准完整前后预览、版本一致及权限仍有效才提交；取消保留历史，恢复不自动重放，单轮创建/修改总计至多一项。支持指令、原 RRULE、暂停/恢复/取消，目标、标题、模式、频率类别不变；其他时间调整及失败确认使用网页入口。52 项组合后端、3 项真实 Harness（合成模型）、61 项完整 profile、20 项前端、生产构建均通过。详见 [自然语言管理验收](../evidence/KAIWU_SCHEDULE_NATURAL_EDIT_2026-11-25.md)。当前生产只读预检正常，未发布；下一项自然语言审批真实 Chromium、精确生产基线与整包验收，完成当前阶段后继续 Goal。

## A2.9 自然语言审批真实浏览器（2026-11-25）

基于 7f19631 接续原候选，修复精简创建回执的测试误读、拒绝后合成模型错误回执及审批状态断言；真实 Chromium + 固定 Harness + 回环合成模型 3/3 通过，6 项浏览器检查，数据库审批/工具事件/回执一并核验。见 [真实浏览器验收](../evidence/KAIWU_SCHEDULE_NATURAL_BROWSER_2026-11-25.md)。未上线。下一步生产精确基线合并和整包隔离验收，之后反馈快捷入口与 Goal。

## A2.10 生产基线对账与隔离覆盖（2026-11-25）

实际工作台仍运行 320e9d7；工作台及控制面 active。旧发布归档 42 项哈希一致；在线指定路径 13 项存在、3 项新模块不存在，3 个生产差异文件与历史归档一致。保留实际 main.py，三方合并 db.py、service.py，无冲突；隔离覆盖 34/34（含真实 Chromium 3 项）。进一步实时任务/数据库/发布元数据只读预检被工具安全检查拦截，未绕过、未备份、未停止或切换生产。见 [生产基线对账](../evidence/KAIWU_SCHEDULE_PRODUCTION_BASELINE_2026-11-25.md)。生产发布闸门继续保持，已着手独立的 A3 逐消息快捷反馈；不得将隔离候选标为已上线。

## A3.2 逐回答快捷反馈（2026-11-25）

复用既有反馈弹窗与企业反馈存储，真实已持久化回答的快捷按钮打开同一弹窗并预选确切消息，不自动提交或触发模型。前端 9/9、TypeScript、生产路径构建、真实 Chromium 7/7 通过，详见 [逐回答快捷反馈](../evidence/KAIWU_FEEDBACK_MESSAGE_2026-11-25.md)。生产发布仍受 A2.10 闸门约束。下一步站内处理结果通知及反馈闭环回归，然后 Goal 的隔离接入。

## A3.3 反馈处理站内通知（2026-11-25）

复用既有反馈存储及工作台，管理员真实变更产生新版本通知；仅本人当前归属可见，明确已读、拒绝过期版本，打开会话不自动已读。旧记录不追溯通知、不外发、不触发模型。后端 6/6、前端 9/9、TypeScript、构建、真实 Chromium 8/8 通过。详见 [站内通知验收](../evidence/KAIWU_FEEDBACK_NOTIFICATIONS_2026-11-25.md)。A3 隔离闭环完成；A2.10 发布闸门未解除，进入 B 的独立隔离验证。

## B1 官方 Goal 基线（2026-11-25）

固定源码五个官方测试套件 149/149、退出码 0。恢复后 activation 不自动授权，round cap 不是资源预算；下一步在独立工作树 kaiwu-goal-pilot-20261125 接入状态服务并验证恢复/权限，自动 driver 后置。详见 [官方 Goal 基线](../evidence/KAIWU_GOAL_UPSTREAM_2026-11-25.md)。未完成开物产品集成，生产闸门仍保持。

## B2.1 原生 Goal 状态服务及工作台（2026-11-25）

直接使用固定官方 dsh-goal / session projection / JSONL 持久状态，增加 feature-gated 本人空闲会话 Goal 管理及工作台入口，默认关闭自动 driver。69 项 Goal/profile、24 项前端、真实浏览器 5 项检查通过，生产路径构建通过；扩展 85 项通过及旧记忆夹具 16 项修复复验通过。见 [Goal 状态验收](../evidence/KAIWU_GOAL_STATE_2026-11-25.md)。还未完成自主执行：下一项将官方 driver 与真实 run/FIFO/审批/用量及安全恢复对齐，未上线。

## B2.2 Goal 执行授权、预算和宿主租约（2026-11-26）

工人候选基于 ee5b491，修复测试初始化、审查后基于 97b89af 重放。原生读状态与写授权共用 actor 维护保留，权限重核、原生轮次严格一致、停止和重启失效；通用 actor 对未接官方 driver 的 continuation 明确拒绝，不触发模型或业务动作。真实 Node/Harness + 回环合成模型联调及组合回归 97/97 通过，默认关闭，未上线。详见 [Goal 执行安全边界](../evidence/KAIWU_GOAL_DRIVER_PILOT_2026-11-25.md)。下一步 B2.3 原生 driver 与真实 run/lease/usage 绑定：实际源码确认 resume 增 revision、activation 进程本地、正轮次 user/message 持久计数及 pre-step 栅栏。真实费用仍未知，单轮硬预算未完成；禁止默认/无人值守执行。生产 A2.10 闸门保持关闭。

## C1 与 D1 并行推进（2026-11-25）

官方固定持久子智能体/Team 12 套件 389/389 通过，见 [官方多智能体验收](../evidence/KAIWU_SUBAGENT_TEAM_UPSTREAM_2026-11-25.md)，产品接入仍待做。已验证 VIP 专用 Claude Code 启动入口 /media/data3/dengkw/.private-dev/bin/claude 正常模型响应；默认 CLI/额外 restricted 模式未登录。已派 Mem0 独立候选开发，工人 PID 3284543 / 会话 883778cb-25d1-4a97-a4f2-c1823979e04d，工作树 kaiwu-mem0-index-adapter-20261125，日志 /media/data3/dengkw/acceptance/kaiwu-mem0-index-adapter-20261125/worker.jsonl；已实际写入 server/app/mem0_index.py，仍需验收。不读取/重配密钥，不启动重复 worker，不合入未测试的候选。自动任务已更新为核对实际工人和继续独立任务。

## E1 官方工作环境基线（2026-11-26）

Goal driver 与 Mem0 工人仍实际修改各自候选时，总控独立运行固定官方 workspace、workspace-files/controller、路径、Jobs、terminal、sandbox policy 与 browser/computer provider registry 基线：37 套件 737/737 通过，退出码 0。详见 [工作环境基线](../evidence/KAIWU_WORKSPACE_UPSTREAM_2026-11-26.md)。这不是产品集成或真实桌面能力验收；生产闸门不变。下一步仍优先验收 Goal driver 与 Mem0 已写代码，其后 Team 原生状态接入；E2 先做只读工作区/任务视图，后续实际 provider 和 Codex App Server 独立固定版本验证。

## E2 Codex App Server 本地协议基线（2026-11-26）

现有独立 Codex 二进制报告 0.165.0，固定 SHA-256 并离线生成 320 个 JSON Schema，4 组方法、5 组参数、4 组身份约束、3 对审批 schema 检查通过。见 [本地协议基线](../evidence/KAIWU_CODEX_APPSERVER_SCHEMA_2026-11-26.md)。来源/许可复核、隔离 stdio 握手、真实 turn 与审批/恢复联调未完成，未启用任何模型或工具。仍优先 Goal 与 Mem0 工人候选验收、Team 产品接入；生产闸门不变。

## E2.1 Codex App Server 实际 stdio 元数据（2026-11-26）

在 Goal 组合回归同时独立完成；复用同一固定本地二进制，已有无特权 bubblewrap 隔离仅 lo/零 IPv4 route，清空环境，独立 data3 HOME 和 cwd，不挂载真实用户目录，不向外部发送遥测。实际进程 initialize/initialized、空 thread/list、隔离 thread/start、精确 thread/read 4/4 通过，零模型 turn。见 [实际 stdio 验收](../evidence/KAIWU_CODEX_APPSERVER_STDIO_2026-11-26.md)。来源/许可复核、真实 turn、审批、interrupt、重启后的 thread resume 与企业宿主集成未完成。优先接续 B2.3 官方 Goal driver 和 C2 原生 subagent/Team，生产闸门不变。

## D1 Mem0 派生索引独立验收（2026-11-26）

工程师已正常交付；总控修正 Mem0 2.2.1 get_all 默认20条限制，201条安全枚举哨兵与重复ID保留，适配器专项20/20、基于99da5c4组合回归76/76、真实SDK/Qdrant 100文件代次替换及隔离5/5。见 [派生索引验收](../evidence/KAIWU_MEM0_INDEX_ADAPTER_2026-11-25.md)。默认关闭，无产品调用、真实客户数据或生产安装；后续正式批准快照接线、预算、跨进程并发及质量评估。Goal 执行授权/租约/预算经总控审查及最新组合 97/97 通过（B2.2）；官方 driver 仍待接线，不能视为自主执行完成。

## C2.1 原生 Team 只读任务板接线（2026-11-26）

Goal 官方 driver 工人仍有实际开发时，总控在独立工作树实现未挂载的宿主只读接口，直接读取官方 agentTeam 投影。真实原生服务与 JSONL 8/8 隔离检查通过，含不同根隔离、子 Agent 不能冒充根、CAS/依赖、非法投影拒绝、恢复及零模型请求。见 [Team 接线验收](../evidence/KAIWU_TEAM_STATE_SEAM_2026-11-26.md)。下一项 C2.2 复用本人空闲会话 reservation，接入真实 Harness RPC/API/工作台只读视图；不启用 Team 工具或执行权限，待后续逐项验收。生产闸门不变。

## B2.3 官方 Goal driver 单轮许可接线（2026-11-26）

工人真实交付并退出 0；总控修正固定源码路径、取消跳过 pin 选项与重挂 driver 后的 pre-step middleware 注册顺序。实际官方 driver + 合成宿主许可/模型，5/5 场景、pytest 1/1 通过。确认无许可零模型、仅一轮、revision 失效、未知费用拒绝续行、同进程重挂及 session-start 边沿不重放。详见 [Goal 原生接线验收](../evidence/KAIWU_GOAL_NATIVE_DRIVER_SEAM_2026-11-26.md)。不是生产集成或真实进程重启。B2.4 下一步将实际 run/lease/FIFO 与原生 driver 准入对齐，权威费用及单轮硬预算仍未解决，禁止实际无人值守执行。生产闸门不变。

## C2.2a 原生 Team 只读产品 API（2026-11-26）

基于 f91de0e，独立工作树 kaiwu-team-product-read-20261126。总控直接完成默认关闭的官方只读服务装配、严格 RPC 回执、本人空闲会话 GET API 与既有 Goal 维护 reservation 复用。真实 Harness/API 与 Goal/profile 组合 74/74 通过；修复 Cordis 依赖注入错误，未改变上游或权限。见 [产品 API 验收](../evidence/KAIWU_TEAM_PRODUCT_READ_2026-11-26.md)。同一工作树前端候选 4/4、TypeScript、构建通过；浏览器脚本创建请求被安全检查阻止，尚未浏览器验收，保留独立候选，不绕过、不视为已合入 UI。下一项 C2.2b：正常可用授权工具下完成真实 Chromium 验收后合并 UI；B2.4 权威费用与硬预算未解决，禁止实际无人值守 Goal，继续其他独立事项。生产闸门不变。

## D2.1 Mem0 宿主授权与已发布快照准入（2026-11-26）

仅从已发布、当前授权、可证明初始为空的原生快照派生作用域，拒绝非空迁移、过期版本、撤权及未提交提案；运行内绑定实际 run。专项 31/31、组合 89/89、真实 SDK 5/5 通过。详见 [宿主准入验收](../evidence/KAIWU_MEM0_HOST_ADMISSION_2026-11-26.md)。仍无实际产品调用路径，下一项 D2.2 为显式注入单写服务、调用预算、回退及并发撤权验收。Team UI 候选 72873e0 尚无真实 Chromium 验收，不重试绕过安全拦截。Goal 权威费用及硬预算、生产发布闸门保持关闭。

## D2.2 Mem0 单宿主互斥及有界查询回退（2026-11-26）

基于 fd7df1c 总控直接实现默认关闭的 Mem0Host，复用现有适配器与权威快照；同一 data_dir 的合作进程互斥，不自动同步、查询至多一次并明确 fallback，限制完整命中正文的 UTF-8 字节数。39/39 组合（跨进程测试前）与最终 7/7 专项通过，真实独立进程验证锁持有和释放。详见 [单宿主验收](../evidence/KAIWU_MEM0_SINGLE_WRITER_2026-11-26.md)。不是分布式锁、费用硬预算或实际产品调用。D2.3 接续维护/检索生命周期、超时、撤权残留清理与真实 SDK 宿主链路验证；生产闸门不变。Remote Desktop Commander 本月用量已提示 86%，按剩余额度优先验收，不绕过。

## D2.3a Mem0 同步逐次准入及撤权回滚（2026-11-26）

基于 06cca57，复核独立候选及实际日志。同步逐次提交前后重新核对权威快照，异常时尽力清理已确认新增 ID，不重放写入。43/43 后端、6/6 真实 SDK/Qdrant 隔离通过。详见 [验收](../evidence/KAIWU_MEM0_SYNC_REVOCATION_2026-11-26.md)。仍未完成实际产品调用、在途取消、未知回执及残留清理；D2.3b 核对固定 SDK 的 I/O 超时及重试、保留单写锁直至实际调用结束。生产闸门不变。

## D2.3b Mem0 固定供应商传输超时与禁止 SDK 自动重试（2026-11-26）

基于 0020102；核对 Mem0 2.2.1/OpenAI 3.59.0 默认 600 秒/2 次自动重试，限制经验证的本地 Qdrant 路径与显式 OpenAI-compatible provider；默认 10 秒传输超时、0 次 SDK 重试。真实 SDK 8/8、后端 50/50，实际 HTTP 503 单次请求、停滞响应超时且宿主单写锁持有至本地调用返回。详见 [I/O 验收](../evidence/KAIWU_MEM0_PROVIDER_IO_2026-11-26.md)。不宣称批次硬截止、远端取消或硬费用预算。D2.3c 接续未知回执残留对账与独立撤权清理授权、资源生命周期。生产闸门不变。

## D2.3c1 Mem0 SDK 自有资源关闭与生命周期（2026-11-26）

基于 a1eb661，后端 53/53、真实 SDK 9/9 通过。加载器自有的 SQLite、OpenAI 客户端及本地 Qdrant 在 SDK 同步调用返回后关闭；重复关闭幂等，关闭后拒绝请求，验证同一路径重新打开并保留原记录。详见 [资源关闭验收](../evidence/KAIWU_MEM0_RESOURCE_CLOSE_2026-11-26.md)。D2.3c2 下一步：写入回执异常时停止后续派生写入及旧代次清理，明确未确认状态；经授权的后续对账只使用完整作用域枚举，不自动重放。撤权后残留的清理需独立授权，不因历史曾有读取权限而自动读回正文。生产闸门不变。

## D2.3c2 Mem0 未确认写入及完整枚举对账（2026-11-26）

基于 71bee64，后端 55/55、真实 SDK 10/10，退出码均为 0。未确认写入立即停止后续提交及旧代次删除，partial 回执明确未确认写入和延后文件；真实 SDK 已提交但宿主回执丢失后，经重新授权的显式 sync 完整枚举、保留有效行并补缺，不重复 add。详见 [未确认回执验收](../evidence/KAIWU_MEM0_UNCONFIRMED_WRITE_2026-11-26.md)。未建立持久对账队列或撤权清理权限；下一项 D2.3c3 复用已提交 clear 操作和权威空快照的宿主清理准入，再独立处理撤权残留的删除专用权限与持久回执。正式产品调用未接，生产闸门不变。

## D2.3c3 当前已提交原生清空的派生索引清理准入（2026-11-26）

基于 73cdb79，后端 57/57、真实 SDK/Qdrant 11/11，退出码均为 0。仅当前有效授权的空闲会话、权威空快照及精确 owner clear 回执允许清理；逐条核验作用域，清理后完整回读确认无残留。不调用 delete_all、不自动重放、不影响其他用户。详见 [清理准入验收](../evidence/KAIWU_MEM0_CLEAR_ADMISSION_2026-11-26.md)。下一项 D2.3c4 核对固定 SDK 是否支持仅元数据/ID 的枚举与删除，以及撤权后的独立删除授权；不能借用历史读权限。尚无正式产品接线，生产闸门不变。

## D2.3c4a 固定 SDK 删除边界与历史残留（2026-11-26）

基于 8d111c8，真实 Mem0 2.2.1 / Qdrant 1.20.0 合成数据 5/5、退出码 0。官方 Qdrant 可只投影归属字段；但 Mem0 get_all 返回正文，delete/delete_all 读取旧正文并写入 SQLite 历史，删除向量及重启后旧正文仍存在。详见 [删除边界验收](../evidence/KAIWU_MEM0_DELETE_BOUNDARY_2026-11-26.md)。当前清空仅保证向量索引空回读，不是物理删除。下一项 D2.3c4b 优先验证按权威作用域隔离的本地向量库/历史库生命周期与不读取正文的清理设计；不扩大权限，不直接操作共享历史或生产数据，不接实际产品直至删除准入与保留策略明确。其他独立事项继续，生产闸门不变。

## D2.3c4b 权威作用域独立 SDK 存储可行性（2026-11-26）

基于 c56af9e，真实 Mem0 2.2.1/Qdrant 1.20.0 5/5 通过，退出码 0。两个用户及同一用户的另一个会话各用独立 Qdrant/SQLite 路径，三套同时打开，向量与历史隔离；目标关闭后整体移动合成目录，其他作用域继续可用及重开。仅证明隔离和脱离原路径，不是删除或生产授权。见 [作用域存储验收](../evidence/KAIWU_MEM0_SCOPE_STORE_2026-11-26.md)。D2.3c4c 下一项：宿主权威作用域与独立存储身份持久绑定、只读解析和显式创建分离、关闭后禁止自动重开、路径与竞争边界测试；删除专用准入及持久回执后续独立验收。生产闸门不变。

## D2.3c4c 权威作用域持久绑定及退役拒绝重开（2026-11-26）

基于 e07fd52，独立 ScopeStore 复用 TrustedScope 与固定 SDK，明确 provision/只读 lease/退役终态分离，私有路径和绑定身份核验及跨进程互斥。后端 68/68、真实 SDK 4/4，退出码 0。详见 [持久绑定验收](../evidence/KAIWU_MEM0_SCOPE_BINDING_2026-11-26.md)。不是正式授权、清理或物理删除。下一项 D2.3c4d：复用权威清空回执/撤权事件，独立实现无需读派生正文的退役准入及持久清理回执，不能以历史读权限授权删除；随后正式产品生命周期。根分区仅余 60 MB，继续所有临时文件用 data3，生产闸门不变。

## D2.3c4d1 已提交清空回执的逻辑退役准入（2026-11-26）

基于 760f901，复用当前 native clear 权威校验、SQLite 写保留和 ScopeStore 持久原子标记。后端最终 72/72、真实 SDK 6/6（合成证明/真实隔离存储）通过，退出码 0。错误/过期授权及历史无证明退役拒绝；丢失回执仅同一仍有效的明确请求可复核，不自动重放。退役不读派生正文、不删除字节，回执明确 cleanup_status=not_performed。见 [退役准入验收](../evidence/KAIWU_MEM0_RETIREMENT_ADMISSION_2026-11-26.md)。D2.3c4d2 下一步为独立删除专用授权与持久处置回执、新代次生命周期；归档/禁用等可恢复授权状态不直接当作删除许可。正式产品接线、硬预算及质量评测待做，生产闸门不变。

## D2.4a 独立作用域宿主 SDK 生命周期（2026-11-26）

基于 b6450df，独立工作树完成 Mem0Host 显式 scoped_factory 接线，复用既有单写锁及 ScopeStore。仅显式 sync 创建私有路径，lookup 缺失/退役拒绝初始化，SDK close 返回前保持锁，关闭失败/撤权不交付命中；作用域模式拒绝旧向量清空入口。后端 75/75，真实 SDK/合成 authority 回环 4/4，退出码 0。见 [生命周期验收](../evidence/KAIWU_MEM0_SCOPED_HOST_2026-11-26.md)。仍非正式 API/模型运行接线，真实 Service/SDK 同进程环境待验收。下一步优先收敛 D2.3c4d2 独立删除处置与新代次边界、异常 close 持久隔离，随后正式接线、硬预算与质量评测；不重复基础 SDK 探针。生产闸门保持，月度远程额度提示 90%。

## D2.4b SDK 打开/关闭持久回执（2026-11-26）

基于 05ade36，独立工作树完成预先持久标记及确认 close 后恢复；异常退出、初始化异常或关闭回执不明确时，该作用域跨宿主实例拒绝重开，其他作用域正常。后端 77/77、真实 SDK 回环 5/5，退出码 0。见 [SDK 生命周期持久回执](../evidence/KAIWU_MEM0_SDK_LEASE_2026-11-26.md)。下一项优先完成真实 Service/SDK 同进程隔离联调和默认关闭的正式维护/实际 run 检索入口设计；删除专用授权、新代次和不明确状态的独立处置仍待，硬预算/质量及生产闸门不变。不因异常关闭而自动重试、清理或扩展权限。

### 发布前关键条件

1. A2 优先补齐暂停后恢复，以及明确重启/编辑/立即运行的去重语义。恢复须从未来规则时间计算，保留历史执行回执，不能自动重放上次可能产生副作用的动作。
2. 旧生产代码只理解 once/daily/weekly。**不得把有活跃 cron/rrule 的数据库直接交回旧调度器。** 必须先验证停用新规则/暂停其未来派发的回退闸门，保留运行中的 occurrence，不删除数据。仅在新 release 中完成向后兼容与回退演练才开启高级规则。
3. 生产精确基线可能与仓库存在历史差异；使用已有受控发布流程核对每个改动文件、实际 Harness node/source、备份、数据迁移和现有任务，不能直接覆写整个目录。增加负载/滞后边界测试；目前高级规则每轮最多计算一项、用户创建验证单槽，尚未压测多用户大量高级计划。
4. 需要新的客户业务写入、外部数据授权或无法独立确认的产品决策时暂停对应步骤，说明具体卡点。普通隔离测试及开源模块复用不等用户重复确认。

## 交接约束

自动推进每次先核对主线 HEAD、当前分支和活动工作，避免同模块并发开发。读取本文件和最新提交证据再确定任务，不重立项。已完成的 A1 候选不要重复开发；先收尾测试、合并或按主线实际状态继续 A2。每次更新状态、验收结果与下一步。达到目标后提交验收矩阵给用户确认结束。若主机不可达或审批拦截，真实记录阻塞，不反复重试绕过。


## 持续执行规则（用户已确认）

- 完成一个验收增量后立即选择下一项，不以阶段汇报作为结束条件，也不等待用户反复发送“继续”。在当前可用执行额度内连续推进；只有最终目标达成、无法解决的授权/技术依赖或必须由用户决策时才暂停对应任务。仍有独立事项则继续。
- 派工必须实际检查模型响应、工具执行事件、文件改动、测试输出和退出码。空闲、失败、仅创建线程、仅存在 PID 或等待授权都不是正在开发。工程师无法执行则由总控直接完成小切片或验收其他独立工作。
- 每次执行额度耗尽前写下 HEAD、工作树、测试证据、阻塞与下一条可执行任务；已启用的小时级自动推进任务接续。任务调度本身并非连续后台进程，不能宣称没有执行间隔。现有权限、开源复用、独立工作树及发布闸门不可放宽。

## 紧急优先事项：华微客户真实问答稳定性（2026-11-26）

客户反馈同题问答不一致且出现限流失败。短时模型限流的有界请求级恢复已完成隔离验收（79 项后端、2 项真实 MCP、17 项前端及构建）；生产事故原始日志尚不可得，未确认实际根因或上线。优先按 [专项证据与客户一致性验收](../evidence/KAIWU_CUSTOMER_RATE_LIMIT_2026-11-26.md) 完成生产基线、配额及实际业务问题对照。后续并行开发必须保留请求级恢复边界；不将开发模型与生产模型使用同型号推断为共享配额。


## D3 默认关闭的 Mem0 产品 API（2026-11-26）

独立 Claude Code 工程师完成，实际退出 0；总控审查、提交、基于 b445307 同步并运行回归。新增本人显式 sync/query/retire/status API，仅注入隔离 scoped_factory，默认关闭，不改变 NativeMemory 权威、租约或退役语义。产品与部署权限 40/40；扩展组合初次 173 通过、10 项既有 Claude 测试因缺凭据失败，在原主线复现并仅修正测试夹具，10/10 重跑通过；分组最终 183/183。见 [验收](../evidence/KAIWU_MEM0_PRODUCT_2026-11-26.md)。下一项 D3.1 真实固定 SDK 与实际 Service 联调，仅合成回环；不新开可能抢占客户配额的同路由模型任务。正式启用及生产发布仍受既有闸门约束。

## 并行工程师闭环（用户明确要求）

每个独立任务专属分支及工作树；退出即优先独立验收，提交并同步最新主线；测试通过才合并并推送，核对远端提交后清理对应干净工作树与已合并分支。保留任务书、实际模型/工具事件、退出码、测试与合并/清理回执。状态脚本 /media/data3/dengkw/acceptance/kaiwu-parallel-controller-20261126/snapshot.py 基于真实进程、JSONL 与 Git 生成 latest.json/latest.md；是核验时间点快照，不假称实时在线。新任务登记 tasks.json。未验证客户/开发共享额度前不扩大同路由并发，客户生产发布被工具安全限制阻塞时不绕过，独立验收照常推进。


## E2.2 Codex 产品宿主隔离验收（2026-11-26）

独立工程师完成，退出 0；总控基于 4be2518 收回并审查。修复旧回执淘汰后重复执行、发送前准入持久化、精确轮次恢复和丢失回执不造文本等风险；未确认真实执行器的安全隔离前，普通配置开关不能直接启动真实宿主。最终联合 63/63（Codex、部署权限及 Mem0）、独立 synthetic stdio 8/8 通过，见 [验收](../evidence/KAIWU_CODEX_APPSERVER_HOST_2026-11-26.md)。下一步 E2.3 核实固定真实二进制隔离执行与原生模型授权，将其接入统一运行历史/审批和受控队列；真实 provider/模型未确认，不启动付费或客户模型。生产未变更。


## L3 联合用户验收（2026-11-27）

在开发主线 6d040ea 上重放原 Goal 16a2401 和 Team bbec000，保留两个工作树及其原始回执。真实浏览器验出并修复运行中找不到停止按钮、短暂读取冲突丢失协作授权、取消父轮仍多发模型请求。对照与复跑指令见 [Goal、Team 及工具反馈](../evidence/KAIWU_GOAL_TEAM_JOINT_2026-11-27.md)。

独立工作同时验收 [Mem0 与产品 Service 同进程](../evidence/KAIWU_MEM0_PRODUCT_REAL_SDK_2026-11-27.md)、[固定 Codex 跨进程执行及恢复](../evidence/KAIWU_CODEX_NATIVE_TURN_2026-11-27.md)、[Codex 浏览器入口](../evidence/KAIWU_CODEX_BROWSER_2026-11-27.md)。三条旧回归已收回，华微现场由 L2 跟进。本轮全部使用隔离工作台；生产签发、外部费用和真实客户效果仍受原闸门约束。

下一项沿原排序验证有权威计量的轮次续作与单轮硬预算；无真实费用回执时保持显式拒绝。[记忆面板实测](../evidence/KAIWU_MEM0_CONVERSATION_PANEL_2026-11-27.md)已从会话内的原生文件编辑器执行；固定回环向量验证来源及工作流，中文语义质量仍待。使用同一个 L2/L3 接续任务和 VIP 验收队列。

B 续轮费用来源已进一步验收：旧版无依据的数值或零可能被当成可结算金额；新旧租约均须复核原始回执。独占完整组合 66/66。真实 Harness 尚无权威金额；不自动续轮。下一项是父、子、重试逐笔账单与执行前额度预留，另保留首次准备 Codex 会话并发超时的反例。见[续轮费用准入及性能记录](../evidence/KAIWU_GOAL_COST_PROVENANCE_2026-11-27.md)。

B 的下一段沿用逐笔接口，待有供应商可核对、可保证上限的正式报价和结算合同，再验生产计价及跨轮预算。当前无可信价格时在启动前显示原因，历史总预算授权保持原语义。隔离实测涵盖真实派工、重试、拒绝额外请求与服务重启；Codex 原并发超时证据继续保留。


### E2.3 首问、原生对照与同一请求恢复

同机测量保留四项并发原 31.504 秒失败；原 d604e89 与历史同哈希资源再跑一次，准备请求 11.062 秒。新版一键首问首次模型执行与建线程共用进程。输入、宿主接单、原生绑定及首文各有证据。原生 Codex、DeepSeek Harness 和开物的时钟定义、用量及会话持久化分别记录。已继续交付按请求编号找回旧回执；下一项仍是将工程执行接入统一运行历史、审批和队列。真实外部模型与生产部署另验。

### E2.3 关窗后从首页辨认工程会话

隔离成员使用两个不手动命名的工程会话。旧版首页两个标题都是“新对话”，试开 5 次点击才认出目标。开发版按首个已执行工程问题的本地主题显示“当前工作目录”和“日期与日历”。关窗 120.101 秒后，在首页一次选对，共 2 次点击读到原工程回答；6 次用户发送对应 6 次模型请求。手动改名、重开、原号重试、所有权与数据库争锁均有实测。较早工程回执进入会话历史仍归 P2-001。[首页对照与验收](../evidence/KAIWU_CODEX_HOME_TOPIC_2026-11-28.md)

同类工程会话已增加本地对象、操作及检查目的组合。标准组、第一版失败后的诊断组、新独立留出组分别从首页一次选对；旧版每组需要试开两项、6 次点击，新版各 2 次点击见原答。两套原生入口、真实关窗与失败反例见[同类工程任务首页辨认](../evidence/KAIWU_CODEX_SAME_TOPIC_2026-11-28.md)。


### P2-001 普通会话工程回执历史（2026-11-28）

已在 b17f630 基线上完成 [独立验收](../evidence/KAIWU_CODEX_RECEIPT_HISTORY_2026-11-28.md)：后端32/32、前端12/12、前缀构建、真实 Chromium + 固定 Codex 回环关窗重开及整页刷新均通过。两份旧回答按原回执同序读回，三个 history GET、回访零写入；第三轮仍携带前两轮，实际模型收件共三次。复用最近八份权威回执，不将回执混写普通消息/Run。生产未部署。P2-002a 接续统一会话执行准入，后续才做队列与审批。

- 2026-11-28 E 线普通成员在“继续工作”按真实工程阶段找回进行中会话。基线 b17f630、产品 9350105 及整合同期主线的 f8b67a5 各跑 1 场，回访无重发；已另存相同生命周期下的 Harness 网页和关闭终端的原生无守护进程 Codex 对照。证据见 [首页运行状态](../evidence/KAIWU_CODEX_HOME_RUNNING_2026-11-28.md)。

- 2026-11-28 E/P2-007 首问真实等待。在启用的隔离宿主可选准备原生运行环境，普通成员两次单跑从点击到真实首段为 2.154/2.236 秒，对照 4.912/3.994 秒。服务从零启动的成本另列，历史 31.380 秒收件和四组手动准备 31.504 秒仍保留。[首段对照、并发边界与复跑](../evidence/KAIWU_CODEX_FIRST_OUTPUT_2026-11-28.md)
- 同一 E/P2-007 的默认冷启动并发。两个普通账号 1 场、同一账号不同会话 2 场，6 条首发均实际收件；3 场握手重叠 0。在途副问另验 2 场，两边原生执行重叠。默认单跑 7.681 秒的较慢样本及旧 503 均保留。见同一首段实测报告。
- 已复用原 Goal/取消/Memory 四组混合负载做 3 场首问对照。基线关、最终关、最终开从点击到实见正文分别 5.839、5.846、3.534 秒；开启准备的一场在出首文前记忆作业已退出。后续 E 线保留长尾需同机原生失败分类、点击全链时钟与服务启动成本的采样项。P2-002a 仍由专属总控负责。

- 2026-11-28 工程任务查两份随机说明。普通聊天选入附件后，工程窗可预览原件并显示真实读取成败；只经普通上传的两个文件，工程读取均失败。隔离预置两份时，开物与原生 Codex、Harness 三端各逐字核对 2/2 处来源。缺一份与模型仅自述分别留 1/2 和 0/2 反例，回访保持原回执。普通授权交付至工作区仍归 P2-003。见[三端文件依据与回访](../evidence/KAIWU_ENGINEERING_FILE_SOURCES_2026-11-28.md)。
- 同一会话补齐第二份说明后重问也已回访。1 个双轮实测，先得到 1/2 处引用，后得到 2/2 处；关窗后从首页找回两轮的原顺序、原句与计数。隔离准备方补文件，成员两次主动发送，回访新增 0 次模型请求。证据在同页“双轮回访”小节。

- 2026-11-28 工程任务中途改问。开物 5aef128 运行时输入被锁，候选可在旧首段出现后先草拟下一问，旧轮结束后由成员明确发送。取消和正常完成两类均可从首页找回；旧模型尾部及真正迟到的状态 GET 分别核对。原生 Codex 的同轮追加和 Harness 的排队／显式引导单列。见[三个入口的叫停、改问和回访](../evidence/KAIWU_ENGINEERING_INTERRUPT_REPLACE_2026-11-28.md)。

- 2026-11-28 工程任务首段后可点「补充到当前任务」。同一轮补条件实测送达后模型采用与忽略各 1 场；另实测旧轮竞态、断网回访和停止另问。回访未重发。见[同一轮补充条件的用户路径和回执](../evidence/KAIWU_ENGINEERING_TURN_STEER_2026-11-28.md)。
- 补充送达后、最终答案写出前从首页找回同一运行轮次已实测 2 场。原首段、同号回执与随后采用补充的最终答复可核，回访新增模型请求 0 次。第二场确认首页异步读完状态后同一行显示「工程任务已有输出」。证据在同页的在途回访小节。

- 2026-11-28 工程窗未发草稿的会话切换、误刷新与全关回访。普通成员两会话基线 0/6、开发版 6/6 逐字恢复；同浏览器同账号，退出清理。已尝试原文按原编号核回执，明确完成后只看历史。断网、旧标签和本地提交编号写盘失败均有独立故障样本。见[工程草稿、已提交原文与三端对照](../evidence/KAIWU_ENGINEERING_UNSENT_DRAFT_2026-11-28.md)。
- 在已完成老任务且有未发下一问的同一会话，普通成员从首页先读常规工程历史再打开工程窗，33 字原稿仍在。本人再次明确发送才产生第 2 轮，冷开能核两条不同已完成答复。见同页“回来先看旧成果”。

- 2026-11-28 普通成员首次交工程任务。从首页提问框的可见文字入口到原工程窗，4 次点击、2 次输入改为 2 次点击、1 次输入，结果与普通发送分路核验。已有空会话也能带入普通草稿。先选错再改回普通、两侧待核与换号迟到回包均有隔离样本。见[三端首次工程任务入口](../evidence/KAIWU_ENGINEERING_FIRST_ENTRY_2026-11-28.md)。

## B/C 普通成员回到父会话取回先完成的子任务（2026-11-28）

普通成员从首页选回原会话，可在本轮原提问下辨认“订单导出”已完成和“发票预览”仍执行，并取回前一项原答。第二项稍后失败，两次回访新增提交及模型请求均为 0。共享名额未取得时显示排队。原生 Harness 从父通知可读先完成项；固定隔离 Codex 冷开父页找第二项实测另需一次追问。后续普通追问和另一条全成功父答经过原库回放，不会出现前一轮的部分回执。当父模型误称两项都完成时，同条答复下显示执行器真实的 1/2 完成、1 项失败，并可直接展开原答。见[三端回访、排队和父答实测](../evidence/KAIWU_GOAL_PARTIAL_RESULTS_2026-11-28.md)。P2 附件正常入口仍待其负责人集成，P2-002a/005 所有权照旧。

## B/C 从失败子项只补做一项（2026-11-28）

普通成员在旧父答展开失败的发票项，可写入普通续问草稿，或在另一个仍可分配的新父轮明确启动一个独立子任务。普通续问新增 0 个子项；独立分配成功与再次失败各实测 1 场，各仅 1 次新子模型收件、0 次订单重跑。6 次冷回访无新增写请求或模型收件。原生 Codex 与 Harness 各 1 场沿用原发票子号；开物创建新子号，原号延续与持久授权归 P2-005。见[三端执行、原答和补做归属](../evidence/KAIWU_FAILED_CHILD_FOLLOWUP_2026-11-28.md)。

同一项的启动回包丢失、真正拒绝和两个窗口向同一轮分配均已复验。读回 1 项不代表本窗口投递成功。A 窗发票模型 0 次，B 窗装箱清单 1 次。目标连续读失败时标明上次空记录，首次没有有效记录时只显示读取情况；“刷新子任务”未新增分配。见同页“启动回包丢失时”。

## P2-003w 原生 Jobs/Terminal 只读产品路径（2026-11-30）

基于已独立验收的主线只读 seam 531f986，新增默认关闭的本人空闲会话 GET `/api/v1/conversations/{conversation_id}/native-state`。复用 `app/harness_native_state.py` 的 Strict 回执契约、`profile.py` 的仅服务装配和 Team 只读状态所用的 actor `goal_requests` 维护保留；读取前后重核归属、原生会话、归档、活动任务、记忆变更和助手可用性。宿主独立校验两份回执的会话、30 秒时效、可用性和结构：功能关闭返回 404，注册表/服务不可用返回 503，外部、过期或畸形回执返回 502，绝不降级为空注册表。响应明确 `live_only=true`、`completion_evidence="none"`；空列表不证明进程退出或持久工作完成。未新增 job producer、PTY、shell、工具、写接口、租约、supervisor 或迁移。隔离测试已编写，结果待总控独立执行，未上线。

## P2-003y 原生状态回收栅栏（2026-12-01）

基于 P2-003x 冻结候选，为原生状态读取增加同一宿主进程内的回收栅栏。native-state 读取关闭运行时后，必须由同一 runtime 的 `require_process_reaped` 证明原进程已退出；关闭抛错或证明失败时，管理器保留该 runtime 及捕获到的 `owned_process` 精确身份，不再把 `runtime=None` 当作可以重开。后续 actor 构造、`connect`、普通 run、context/fork/Goal/Team 等维护路径在进入前统一复核栅栏；`harness_native_state_enabled` 等开关的关闭或恢复都不解除栅栏。释放条件仅为同一 runtime 仍持有同一进程对象且其 `require_process_reaped` 明确通过；等待时间、空注册表、功能开关变化或新建 runtime 均不作为退出证明，没有证明时保持阻断。健康路径仍按原流程关闭并继续，真实固定 dsh 的无模型用例保留。未新增依赖、持久生命周期迁移、job producer、PTY、shell、工具或模型权限，生产未变更。

限制：该栅栏只在当前宿主进程内有效。宿主重启后内存中的 runtime/process 身份与证明一并消失，本实现不做持久化生命周期迁移，也不能据空状态或经过时间推断旧子进程已退出；跨宿主或重启后的旧进程处置必须由宿主/进程监管另行提供证据。

## P2-003z 普通关闭路径的精确进程退出证明（2026-12-01）

接续 P2-003y 冻结候选，修复普通关闭路径可绕过栅栏的问题。`_close_runtime(require_reaped=False)`（普通 run 完成/取消、context、fork、配置指纹变化、actor 退役等）在 runtime 已发布 `owned_process` 时，关闭返回后必须由同一 runtime 的 `require_process_reaped` 对关闭前捕获的精确进程对象给出证明；关闭抛错、证明缺失/返回 false/为异步、或关闭过程中进程身份被替换或清空，均保留该 runtime 与精确进程身份并抛出错误，不再把 `runtime=None` 当作可重开。从未 spawn 进程（`owned_process is None`、无证明能力）的 legacy SDK/分路径保持原行为，不生成退出回执。新增确定性回归测试覆盖普通关闭无证明、健康证明、no-spawn、legacy、缺失/假/替换证明与精确进程释放；结果待总控独立执行，未上线。

限制沿用 P2-003y：栅栏仅限当前宿主进程，重启后内存中的 runtime/进程身份与证明一并消失；本实现不声称父进程回收证明子进程，也不做持久生命周期迁移、跨宿主或重启后的旧进程处置。

## P2-003aa 原生 Jobs 持久写入准入（2026-12-01）

基于 ff6ba79 新增默认关闭、未接产品的隔离组件 `server/app/native_jobs_admission.py`：每个会话一条 `conversation_id` 主键的 owner/generation 记录，活动行无过期、PID、心跳、空注册表、重启或父回收清除路径。`admit` 在宿主既有 `Database.transaction()`（`BEGIN IMMEDIATE`）内完成读取、插入/代次 CAS 和事务内回读，提交成功后返回；两个独立连接只有一个赢家。释放只接受成功准入返回的精确 `WriterClaim`（generation + owner_token + host_instance），释放后保留行；下一次准入再按代次 CAS 递增。快照不暴露 token。缺表、残表、无会话主键、写入失败或回读不一致均 fail closed，显式 `initialize_schema` 只建表/索引且不修复残表。未修改 `runtime.py`/`config.py`/`db.py`，未创建 job、PTY、shell、子进程、模型或工具权限，未新增依赖或外部调用。原始27项及新增1项真实 SQLite 确定性测试，覆盖默认关闭零访问、两连接竞争、释放后代次 CAS、foreign/stale 身份、重启、时间老化、故障回滚、残表与无恢复面；原始27/27、修订联合82通过及固定Harness补验1/1、独立重启探针通过，未上线。证据见 [持久写入准入](../evidence/KAIWU_JOBS_DURABLE_ADMISSION_2026-12-01.md)。

产品接入前置已逐条记录：先做显式迁移、再加默认关闭开关、准入必须在 `ensure_runtime` 的 `runtime_factory`/`connect` 之前、释放只能在 P2-003y/z 的同一精确进程退出证明之后；首次连接失败且无 `owned_process` 时保留活动行，重启/空注册表/父回收/超时均不释放。混合模式（部分 host 关闭或旧版本）不被本切片保护；若需支持，先落部署模式标记。回滚只停新准入，不删表、不删行。

## P2-003ab 原生 Jobs 部署模式标记与显式迁移（2026-12-01）

基于 `805d2d0` 新增默认关闭、未接产品的隔离合同 `server/app/native_jobs_deployment_mode.py`。SQLite 中只有一条 `id=1` 的权威 `legacy/durable` 记录；显式 `initialize_schema` 在一个 `BEGIN IMMEDIATE` 事务内创建标记表，并按 `native_jobs_admission.SCHEMA_STATEMENTS` 幂等创建/校验既有 admission 表。`bootstrap_legacy`、`migrate_to_durable`、`rollback_to_legacy` 均要求操作员 `operator/evidence`、revision CAS 和单调 fence：每次真实转换 revision/fence 各 +1，同 revision 重跑为 `unchanged`；过期 revision 为 `MODE_STALE`；两个独立连接只有一个转换赢家。

存在任何 `active` admission 行时，bootstrap、激活和回滚都拒绝，活动行不会被本模块释放、重置、过期、删除或按 PID/重启/空注册表/父回收清除；已释放行保留为证据。`require_mode(expected_mode, fence=...)` 提供混合模式与陈旧 fence 拒绝：本地配置与权威标记不一致的 host 必须 fail closed。组件不修改 `runtime.py`/`config.py`/`db.py`，未创建 job、PTY、shell、子进程，无模型/工具权限、新依赖或网络调用，未接产品、未上线。

产品接入前必须：(1) 先在所有能创建旧 runtime 的 host 的 spawn 前调用 `require_mode("legacy", fence=<observed>)`；(2) 停止或禁用旧创建路径后，操作员才能声明 `legacy_runtime_creation_fenced=true`；(3) 显式 `initialize_schema` 并 `bootstrap_legacy`；(4) 确认 `unresolved_count()==0` 后 `migrate_to_durable`；(5) host 切到 durable，仍未切的 legacy host 必须 fail closed。回滚同理要求 `durable_writer_creation_fenced=true` 且无活动行，之后只改标记，不删 admission 表/行。该 fence 不杀死已 spawn 的旧 runtime，也不能关闭“最后一次检查后、spawn 前”的竞争窗口；不声称旧二进制会遵守标记，操作员 evidence 也不证明旧进程或后代退出。见 [证据](../evidence/KAIWU_JOBS_DEPLOYMENT_MODE_2026-12-01.md)。工人未执行测试；总控独立固定上游联合166/166，零跳过；修复计数与历史转换不一致的非法标记，并通过双OS进程竞争与重启探针。

## P2-003ac 原生 Jobs 部署模式产品门（2026-12-01）

基于 `45092a1` 把 P2-003ab 的只读 `require_mode` 合同接入产品原生 Harness 创建路径，不新增调度器、队列或自动迁移。新增默认未配置的严格配置 `AGENT_NATIVE_JOBS_DEPLOYMENT_MODE`（仅接受未设置、`legacy`、`durable`，其他值启动即拒绝）。`SessionActor.ensure_runtime` 在 `runtime_factory` 构造和 `connect` 之前调用 `app/native_jobs_runtime_gate.py`：普通 run、只读 native-state、context、fork、Goal、Team 的 actor 路径经过同一入口；独立 HarnessChild 创建另调用同一个只读门，不能绕过。`claude`/SDK 与其他执行器不进入该门；标记与准入表均缺失且配置未设置时保持既有 legacy 行为；孤立准入表、大小写异常标记或 legacy 下未解除准入均拒绝创建。

门只读 SQLite：不执行 DDL、不调用 `initialize_schema`、不 bootstrap/迁移、不改 admission 行。显式 `legacy`/`durable` 配置要求标记表已显式初始化且有效，缺表、缺记录、残表/非法记录或模式不一致均 fail closed；`durable` 标记不允许未配置或 `legacy` host 继续启动原生 runtime。当前 durable writer/claim 生命周期尚未接入 runtime 构造，因此即使配置与标记都为 `durable` 也拒绝构造，绝不静默回落到 legacy。错误发生在 factory/connect 之前，不产生 job、PTY、shell 或子进程。

限制：spawn 前读取不是离线静默证明，不能停止已在运行的旧二进制，也不能关闭“读取后、spawn 前”的竞争窗口；创建/激活模式时必须由操作员保证所有旧创建路径已离线，该离线静默是强制前置条件。门不提供迁移 API、不做自动模式变更，也不改变既有 P2-003y/z 精确进程回收栅栏。新增独立测试覆盖未迁移默认 legacy、显式缺失/非法/不一致、durable 标记拒绝默认 host、匹配 durable 拒绝未接线、SDK 不受影响、拒绝时零 factory/connect、无 DDL/无 admission 行变化及既有栅栏优先。未上线。

## P2-003ad 父会话原生 Jobs 持久写入产品生命周期（2026-12-01）

基于合并基线 `2eaf1d2`，把 P2-003aa 的耐久准入、P2-003ab 的权威标记和 P2-003ac 的产品门接到父 `SessionActor` 的原生 Harness runtime。新增薄接线 `server/app/native_jobs_writer_lifecycle.py`；`native_jobs_admission.admit()` 新增可选同步 `authorize` 回调，在同一 `Database.transaction()`（`BEGIN IMMEDIATE`）内、会话行读写之前执行；`native_jobs_deployment_mode.require_current_mode(db, expected_mode, fence=...)` 只做 `sqlite_master`/`PRAGMA`/`SELECT`，不开启事务、不 await、不建表。因此模式/fence 校验与 claim 插入/CAS 是一个被 SQLite 写锁串行化的原子决定，不依赖门和 claim 的两次独立读取：迁移先提交则 claim 被 `NATIVE_JOBS_WRITER_MODE` 拒绝；claim 先提交则迁移看到 `active` 行而 `MIGRATION_BLOCKED`。

`SessionActor.ensure_runtime` 仅在“显式 `AGENT_NATIVE_JOBS_DEPLOYMENT_MODE=durable` + 标记 `durable`”时，于 `runtime_factory`/`connect` 之前 claim；claim 失败或模式/fence 变化时零 factory、零 connect。释放只发生在 `_close_runtime` 的 P2-003y/z 精确证明通过之后：捕获的同一 `owned_process` 对象未被替换/清空、`require_process_reaped()` 同步返回 `None`/`True`，且 actor 仍持有绑定到该 runtime 的精确 `WriterClaim`（generation/owner_token/host_instance 由 `release` 的 SQL 再比对）。未知进程、factory/connect 异常、取消、重启、时间、PID、空注册表、开关切换、关闭失败或证明缺失一律不释放；释放失败只告警，行保持 active 并阻断后续 claim。取消发生在 claim 提交后但 actor 尚未接管时，`holder` 证明已落库但不释放，重试在 factory 前失败。

默认/legacy 配置、未迁移数据库、legacy 标记和 `claude`/SDK 路径行为不变；HarnessChild 和任何未显式授权的创建路径继续使用门默认值 `allow_durable=False`，在 durable 标记下拒绝，不能创建 durable 子进程；仓库中仍无真实 job/PTY/shell producer。未新增表/列、依赖、自动 DDL 或模式迁移。明确缺口：未证明退出、释放失败或取消后未接管会让行永久 active，本切片不提供 `recover`/`expire`/`reset`/`takeover`/`force_release`；同宿主栅栏后置证明不会补释放 claim；模式回滚会被遗留 active 行阻断；跨宿主/重启不释放；离线静默仍由操作员保证。新增测试使用真实隔离 SQLite 和注入 runtime，覆盖声明顺序、事务内 guard、双连接/双宿主、模式转换竞争、正常证明释放与重开、无证明、factory/connect 失败、取消、释放失败、默认/SDK/legacy、缺 schema 与 durable 子进程拒绝；工人无 Bash，测试待总控独立执行。证据见 [持久写入生命周期](../evidence/KAIWU_JOBS_WRITER_LIFECYCLE_2026-12-01.md)。未上线。

## P2-003ae 同宿主延迟退出证明与精确 claim 释放（2026-12-01）

补上 P2-003ad 明确记录的缺口：当时 `_close_runtime` 未证明退出时，`NativeRuntimeFence` 只保留精确 runtime/process，精确 `WriterClaim` 留在即将退役的 actor 内存里；后续 `require_native_runtime_clear` 即使证明旧进程已退出也不会补释放 claim，导致行永久 active。本切片复用既有 `NativeRuntimeFence` 与 `WriterClaim`，不新增 supervisor、调度器、表或依赖：

- `NativeRuntimeFence` 增加 `claim` 槽；`SessionActor._close_runtime` 只在 claim 绑定到同一 runtime（`durable_runtime is runtime`）时把它交给管理器，管理器在 actor 退役后仍保留该精确关系。未知进程、未接管 claim、legacy/SDK runtime 的 `claim` 恒为 `None`。
- `RunManager.require_native_runtime_clear` 对无 claim 栅栏保持原行为（证明通过即释放）；对带 claim 的栅栏，证明通过只返回该栅栏，不提前遗忘。
- 新增 `RunManager.release_native_runtime_fence`：再次校验同一 runtime 的同一 `owned_process` 证明，然后只释放栅栏里那笔精确 claim。释放异常或 `stale`/`foreign`/`absent` 等非 `released` 结果一律保留栅栏并以 `NATIVE_JOBS_WRITER_UNRESOLVED` 拒绝创建；成功后才移除栅栏并返回该 claim。
- `SessionActor.ensure_runtime` 在栅栏证明通过后调用上述释放；`_reconcile_fenced_claim` 只有在管理器释放的对象就是栅栏里的同一 claim 且绑定同一 runtime 时，才清空本 actor 的 `durable_claim`/`durable_runtime`。旧 claim 永远不会重新绑定到 SDK 或新 runtime；不同 claim 或不同 runtime 保持原状并 fail closed。

不把 PID、时间、空注册表、宿主重启或开关变化当作退出证明；不做跨宿主自动恢复；不释放未知进程或取消后未接管的 claim；未新增表/列、依赖、自动 DDL/模式迁移、job/PTY/shell producer、模型/网络调用或生产访问，legacy/SDK 行为不变。新增确定性测试覆盖 actor 退役后的延迟证明、同 actor 重试、释放失败后精确重试、陈旧/伪造/异宿主 claim 拒绝、false/async/身份变化证明不释放、未知进程、跨宿主重启仍阻断、并发重试无重复代次或 factory、正常关闭与 SDK 切换回归；测试使用真实隔离 SQLite 与注入 runtime，待总控独立执行。证据见 [延迟精确释放](../evidence/KAIWU_JOBS_DELAYED_RELEASE_2026-12-01.md)。未上线。

## P2-003af 真实官方 Jobs producer 的隔离产品宿主端到端证据（2026-12-01）

基于 `ba1af70`，首次通过实际产品 `create_app`、`SessionActor.ensure_runtime`、`HarnessRuntime.connect()`、固定上游 Node/tsx 宿主和真实 `workspace/jobs-state` RPC 读取官方 `jobs-local` 的真实 owner-scoped 注册表。固定上游明确没有安全的生产 producer：`write_profile` 只挂只读 `jobs-local`/`terminal`，不挂 `tool-jobs`、`tool-terminal`、`terminal-bash`、`subprocess`、`sandbox`；`jobs-local.start()` 没有 controller 时直接拒绝。因此本切片不新增调度器、生产端点或仅 mock 抽象，而是记录精确缺口，并交付最小可执行证据：测试通过 monkeypatch 包装 `harness.profile.write_profile`，只向指定会话的生成 profile 追加一个显式、隔离、默认不可用的 Cordis producer fixture；生产 `write_profile` 未引用它。

fixture 只调用官方 `ctx.jobs.attachController`/`start`/`get`/`list`/`kill`，启动一个固定脚本、32 位 token 在 argv、忽略 SIGHUP/SIGINT/SIGTERM/SIGPIPE、生命周期有界的原生子进程；不 import writer lifecycle、不释放 claim、不调用模型/网络/工具、不接受任意命令。测试用真实产品 HTTP 读取本人非空 job，断言 `available/live_only/live_jobs`、`completion_evidence="none"`、`execution_enabled=false`，并用官方 registry 的 foreign `get`/`list`、产品外部用户 404 和 0 次模型请求证明 owner 隔离。完成与取消分别产生真实 `completed`/`killed` 和 `finishedAt`/`detail`；同时用 `capture_identity`/`observe`/`evaluate_stop_proof` 独立证明精确 `/proc` incarnation 已退出。

负证明：产品关闭后宿主 Popen 已被 `require_process_reaped()` 精确回收，但同一 job 子进程仍 `ALIVE`；随后一个不挂 producer 的产品宿主返回空 job 列表时，该 child 仍 `ALIVE`，`StopProof` 明确 `STILL_LIVE:<pid>` 且未 proven。因此宿主退出、空列表和注册表状态都不能冒充子进程退出。durable 模式下 job 完成后 `native_jobs_writer_admission` 行仍 `active`，只在同一 runtime 的宿主进程退出证明通过后 `released`；job 状态不释放 claim，跨宿主自动释放继续 blocked。fixture 在宿主 teardown 路径有意留下 detached child，作为测试专用反例；Python 测试持有精确 identity 并最终终止、证明退出，child 另有硬生命周期上限。

精确入口：`server/tests/test_harness_native_jobs_producer.py`。测试使用真实隔离 SQLite、真实产品 app/actor/runtime、固定上游 Harness；`HARNESS_TEST_NODE`/`HARNESS_TEST_SOURCE` 缺失时 skip，提供但损坏时 fail closed。证据边界：proof 仅覆盖本测试捕获的 owned fixture 进程（`covers_all_writers=false`），Linux `/proc` 限定，无 cgroup/namespace/subreaper 以外的强隔离；不做跨宿主/重启恢复；多步状态轮询绕过 `native_state_command` 的一次读取后关闭包装，HTTP 用例仍走完整产品授权/回执/关闭路径。未新增表、列、依赖、生产配置、模型/网络/客户/生产访问；未上线。测试已编写，本环境无 Bash，工人未运行，总控须独立执行。证据见 [真实官方 Jobs producer](../evidence/KAIWU_JOBS_ACTUAL_PRODUCER_2026-12-01.md)。

## P2-003ag 绑定 owner 的 Jobs 启动准入（2026-12-01）

基于 `61fb7bc`，实现最小的产品化“启动准入”切片，**不创建第二个调度器或生产 producer**。新增隔离合同 `server/app/native_jobs_start_admission.py` 与产品路由 `server/app/conversation_native_jobs_start.py`，尽可能复用既有权威来源：`conversations`（精确 owner 与已绑定 Harness 会话）、`users`（启用状态）、`runs`（既有请求账本）、`approvals`（已授予的 `native_jobs_start` 审批）和 `native_jobs_deployment_mode`（权威 `durable` 标记）。

存储：表 `native_jobs_start_admission` 主键 `(conversation_id, client_request_id)`，`approval_id` 唯一索引（一个审批最多授权一个启动意图），行内 `state='admitted'`、`execution_enabled=0`、`dispatch='not_performed'`、`producer='unavailable'`、`containment='unproven'`、`completion_evidence='none'` 的 CHECK 约束保证“已准入但不可执行”。表不在 `app.db.SCHEMA`，只由显式 `initialize_schema` 创建；缺表/残表/缺主键/缺唯一审批索引一律 fail closed，`initialize_schema` 不修复残表。

准入：`NativeJobsStartAdmission.admit()` 在一个宿主 `Database.transaction()`（`BEGIN IMMEDIATE`）内完成精确 owner/会话/run/approval 绑定校验、审批状态（`pending` 冲突、`denied/expired/cancelled/revoked` 拒绝、`allowed` 但过期拒绝、未知状态不可用）、规范化审批参数摘要（`json.dumps(..., sort_keys=True, separators=(",",":"), allow_nan=False)` 的 SHA-256）与 replay/insert。`authorize` 回调在同一事务内调用只读 `require_current_mode(db, "durable")`，模式转换与准入写被 SQLite 写锁串行化。相同 `(conversation, request, digest, approval, run, owner, session)` 幂等 replay 返回原记录；请求内容、审批或绑定变化为 `NATIVE_JOBS_START_CONFLICT`；同一审批被另一请求复用为冲突；异 owner/会话/run/approval 为 404，不泄露存在性。

非执行合同：成功响应明确 `execution_enabled=false`、`dispatch="not_performed"`、`producer="unavailable"`、`containment="unproven"`、`completion_evidence="none"`；`require_dispatch_authorized()` 是未来 producer 必须调用的唯一放行点，当前恒以 `producer_unproven` 拒绝。P2-003af 的真实 detached child 反例证明宿主 Popen 回收、空注册表与 job 状态都不能冒充子进程退出，因此本切片**不执行任何后台进程、不允许实际 dispatch、不制造 running/success**。

配置与挂载：`Settings` 新增默认关闭的 `harness_native_jobs_start_admission_enabled`（`AGENT_HARNESS_NATIVE_JOBS_START_ADMISSION_ENABLED`），开启时强制要求 `AGENT_NATIVE_JOBS_DEPLOYMENT_MODE=durable`，否则启动拒绝；`main.create_app` 仅在 `not policy.is_trial` 且开关开启时挂载 `POST /api/v1/conversations/{id}/native-jobs/start` 与只读 `GET .../start/{client_request_id}`。

边界：不新增依赖、不写任意 shell/PTY、不做外部请求、不访问生产/客户数据、不保存密钥、不自动释放、不做跨宿主/重启恢复；不提供 `recover`/`expire`/`reset`/`takeover`/`force_release`。独立测试覆盖默认关闭零访问、显式迁移、并发同请求只准入一次、不同请求复用审批冲突、replay/conflict、pending/revoked/expired/未知状态、异 owner/run/approval、会话未绑定/已归档、模式非 durable、双人审批策略绑定、路由 422 校验、无副作用/无模型请求与静态执行面边界。测试使用真实隔离 SQLite 与注入 runtime；本环境无 Bash，工人未运行，总控须独立执行。证据见 [Jobs 启动准入](../evidence/KAIWU_JOBS_START_ADMISSION_2026-12-01.md)。未上线。

## P2-003ah / P2-CLAUDE-01 Jobs 实际审批申请与授权来源（2026-12-01）

接续 P2-003ag，补齐“审批从哪里来”的缺口：新增默认关闭、绑定 owner 的实际审批申请入口，只复用既有 `HighRiskApprovalService.request_snapshot` / `record_vote` 双人策略、`approvals`/`approval_votes` 表和既有 `POST /api/v1/approvals/{id}/decision`。**没有第二个审批引擎、调度器或 producer。**

新增隔离合同 `server/app/native_jobs_approval_request.py` 与路由 `POST/GET /api/v1/conversations/{id}/native-jobs/approval-request`。表 `native_jobs_approval_request` 主键 `(conversation_id, client_request_id)`，`approval_id` 与 `(run_id, request_digest)` 唯一索引；不在 `app.db.SCHEMA`，只由显式 `initialize_schema` 创建。申请体只接受 `harness_session_id`、`client_request_id`、`run_id`、`kind`、`label`、`confirm=true`；`extra="forbid"` 使 `approval_id`、`arguments`、`status`、`approver_ids`、`required_approvals`、policy 字段一律 422。服务端在一个 `BEGIN IMMEDIATE` 事务内生成 `approval_id`、规范化参数（与启动准入共用 `normalize_intent`）、策略 id/revision/digest、白名单、`required_approvals=2` 和过期时间，并写入 pending 双人审批与绑定行；相同请求幂等返回同一审批，参数/run/session 变化冲突，同一 run 的同一意图不得重复申请，旧审批不被收养。

授权来源：启动准入新增 `dual_provenance_ok`，要求 `approval_mode='dual'`、`required_approvals=2`、`decision_source='dual_admin'`、`approver_ids` 为两个不同白名单管理员、发起人不在其中、`approval_votes` 恰有两张来自这两人的 allow 票且角色为 admin、`approval_request_digest` 与 `{tool,arguments}` 一致。新开关 `AGENT_HARNESS_NATIVE_JOBS_APPROVAL_REQUEST_ENABLED` 默认关闭，开启需同时开启启动准入且 `AGENT_NATIVE_JOBS_DEPLOYMENT_MODE=durable`；开启后启动准入还要求 `native_jobs_approval_request` 中存在与 approval 逐字段一致的绑定行，旧版单人审批、手工构造双人审批或其他入口审批均被 409 `NATIVE_JOBS_START_APPROVAL_REVOKED` 拒绝。新开关关闭时保留 P2-003ag 旧合同；trial 不挂载路由。

过期/撤销：申请入口复用 `approval_seconds`；重放时在事务内把到期且仍 pending 的审批条件更新为 `expired`（`decision_source='approval_expiry'`），不删行；决策 API 继续拒绝过期和策略变更后的投票；启动准入在事务内重查状态、过期、策略版本和投票来源。不自动批准、不自动重试、不跨宿主恢复。

非执行合同不变：成功响应明确 `execution_enabled=false`、`dispatch="not_performed"`、`producer="unavailable"`、`containment="unproven"`、`completion_evidence="none"`；`require_dispatch_authorized()` 仍恒以 `producer_unproven` 拒绝，不创建 job、PTY、shell、进程、模型或外部请求。独立测试使用真实隔离 SQLite、真实产品 `create_app`、真实申请与决策 API、注入 `FakeRuntime`；覆盖默认关闭、trial、配置依赖、owner/租户隔离、调用方伪造字段、两位不同授权管理员、重复投票、发起人 allow/deny、非白名单管理员、拒绝、过期、策略变更、会话变化、同意图重复、意图不匹配、审批复用、旧单人审批与无绑定双人审批旁路、无执行/无模型请求和静态执行面。本环境无 Bash，工人未运行，总控须独立执行。证据见 [Jobs 审批申请](../evidence/KAIWU_JOBS_APPROVAL_REQUEST_2026-12-01.md)。未上线。
