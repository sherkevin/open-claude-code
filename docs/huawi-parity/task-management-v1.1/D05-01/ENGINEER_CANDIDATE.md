# D05-01 技能发现与安装｜工程师候选结果

日期：2026-12-03。分支：`feat/huawi-v11-d05-skills-reminders-20261203`。基线：`52015b3ebbe88e2be37ae99a02f10297e7af77ed`。工作树：`.runtime/huawi-live/worktrees/HW-036-v11-D05`。

范围：仅核查现有 Skill 目录、会员私有技能导入/绑定、安装（绑定到助手）与更新/版本/权限边界。新增合成测试 `server/tests/test_huawi_skill_lifecycle_d05.py`；**未改产品代码**，未改共享鉴权、线上配置、调度或其他工作树。

## 核心判断

现有实现已经覆盖 D05-01 要求的目录发现、私有导入、私有/团队绑定、版本递增与历史保留、停用/撤权/跨范围阻断；**本轮未发现可复现的产品缺陷，因此不做产品代码修改**。新增一组 D05-01 专属合成测试固化这些边界。测试**未在本会话执行**（会话未提供命令执行能力），以下预期不冒充已通过回执，由总控独立运行核实。

## 已核实事实

| 审查点 | 代码与现有测试证据 | 结论 |
|---|---|---|
| 目录发现 | `server/app/skills.py:125-127` 列表只返回 `resource_access` 可读且未删除的 Skill；`server/app/resources.py:9-10` 规定团队 Skill 对成员可读、私有 Skill 仅所有者可读（管理员也不继承他人私有）。 | 私有 Skill 不进入他人目录 |
| 私有导入 | `server/app/skills.py:77-99` 解析 SKILL.md 的简单元信息；`skills.py:133-135` 以当前用户私有作用域保存。`server/tests/test_huawi_parity_skill_candidate.py:820-864` 已验证导入后成为带版本的声明式 Skill，声明工具不授予执行权限。 | 导入存在且不越权 |
| 安装（绑定助手） | `server/app/service.py:586-589` 保存助手时逐个校验 Skill 可读并去重；`service.py:564-568` 团队助手只能绑定团队 Skill；`skills.py:102-109` 可用列表按访问权限和 `enabled` 过滤；`skills.py:112-119` 发消息时再次拒绝未绑定或停用的 Skill。 | 安装入口为助手 `skill_ids`，跨用户/跨范围绑定被拒 |
| 更新与版本 | `server/app/skills.py:48-74` 在同一事务内校验 `expected_revision`、递增 `revision` 并写入 `skill_versions` 快照；`skills.py:141-144` 返回版本历史；`server/app/db.py:943-944` 定义 `skills` 与 `skill_versions`。`server/tests/test_resources_04.py:86-117` 已验证提交时快照固定、更新后版本为 `[2,1]`、旧内容不丢失。 | 更新有冲突保护，历史版本可回看 |
| 运行期版本固定 | `service.py:884-897` 在提交时选取 Skill 并写入运行快照；`service.py:926-931` 持久化 `skill_snapshots`；`service.py:1248-1252` 执行前复核启用状态和助手绑定；`server/app/skill_discovery.py:12-44` 对按需发现的 Skill 同时固定 revision 并要求当前 revision 一致。 | 更新不会改写已提交运行的内容 |
| 停用/撤权/删除 | `skills.py:102-109` 与 `112-119` 在可用列表和发消息两处过滤；`skills.py:150-153` 删除为软删除并停用；`service.py:1248-1252` 对已排队运行失败关闭（`SKILL_UNAVAILABLE`）。`server/tests/test_huawi_account_bundle.py:319-371` 已验证停用后明确选择被拒且不写消息。 | 停用和撤权不跨作用域继续生效 |
| 范围转换 | `server/app/service.py:354-364` 在团队 Skill 转私有前扫描全部未删除助手；仍被团队助手或他人私有助手绑定时返回 `RESOURCE_IN_USE`。`server/tests/test_resources_04.py:47-53` 已验证团队助手不能绑定私有 Skill（`PRIVATE_DEPENDENCY`）。 | 发布/收回共享配置不会静默带走私有依赖 |
| 并发更新 | `server/app/db.py:1266-1274` 使用进程锁加 `BEGIN IMMEDIATE` 事务；`save_skill` 的 revision 校验和写入在同一事务内，后到事务读到新 revision 后返回 `SKILL_REVISION_CONFLICT`。 | 陈旧 `expected_revision` 不会覆盖新版本 |

## 真实缺陷与最小修复

**未发现真实缺陷，产品代码零改动。** 已重点排除以下候选：

- 跨会员读取/修改私有 Skill：`resource_access` 与 `require_resource` 在 API 层返回 404，管理员也不继承。
- 团队助手绑定私有 Skill：保存助手时返回 `PRIVATE_DEPENDENCY`。
- 更新覆盖并发修改：事务和 `expected_revision` 双重保护，未发现丢失更新路径。
- 团队 Skill 转私有时仍被他人助手引用：`validate_resource_scope_change` 阻断并保留回退。
- 停用/撤权后继续使用：选择入口、运行配置复核和按需发现三处均失败关闭。

未修改共享鉴权、权限、线上配置或调度；未访问 ClawHub、客户系统或真实业务数据；未批量安装。

## 新增合成测试

`server/tests/test_huawi_skill_lifecycle_d05.py`：单文件、单用例，覆盖：

1. 管理员创建团队 Skill 与管理员私有 Skill；成员只能创建自己的私有 Skill，成员发布团队 Skill 返回 `ADMIN_REQUIRED`。
2. 成员目录同时看到团队 Skill 和自己的私有 Skill，看不到管理员私有 Skill。
3. 私有助手安装团队 Skill + 私有 Skill；可用列表返回两者及当前 revision。
4. 其他成员与管理员均无法读取、修改或绑定该私有 Skill（404）。
5. 更新后 revision 递增、版本历史保留旧内容、可用列表反映新 revision；陈旧 `expected_revision` 返回 `SKILL_REVISION_CONFLICT`。
6. 解除绑定或停用后，显式选择返回 `SKILL_UNAVAILABLE`，且不写入消息；重新绑定/重新启用后恢复可用。
7. 团队助手不能绑定私有 Skill（`PRIVATE_DEPENDENCY`）；已绑定助手的团队 Skill 不能直接转私有（`RESOURCE_IN_USE`）。

该测试不访问任何外部服务，仅使用进程内 API 与既有合成运行时夹具。

## 测试命令与预期

```bash
cd server
python -m pytest tests/test_huawi_skill_lifecycle_d05.py -q
```

预期：`1 passed`。

回归相关既有用例：

```bash
cd server
python -m pytest -q \
  tests/test_resources_04.py::test_skills_are_versioned_and_snapshotted_at_submission_not_permission_escalation \
  tests/test_huawi_account_bundle.py::test_skill_versions_and_revocation_guard_explicit_selection \
  tests/test_bound_skill_discovery.py::test_bound_skill_pages_follow_active_member_snapshot \
  tests/test_huawi_parity_skill_candidate.py::test_candidate_imports_through_api_as_a_versioned_declarative_skill \
  tests/test_huawi_parity_skill_candidate.py::test_imported_candidate_grants_no_executable_tools
```

预期：以上 5 个用例全部通过；它们分别覆盖提交时快照与撤权、私有版本历史与停用拒绝、按需发现固定 revision、SKILL.md 导入、声明工具不授予执行权。测试回执以总控原始输出为准；本文件不声称已执行。

## 正例 / 反例（合成）

- 正例：成员导入私有 Skill → 绑定到自己的私有助手 → 可用列表出现 → 更新后 revision=2 且版本历史保留 v1 → 解除绑定后拒绝选择 → 重新绑定并启用后可再次提交。
- 正例：成员私有助手可同时使用管理员发布的团队 Skill；团队 Skill 更新后新提交使用新 revision，旧运行保留旧快照。
- 反例：成员创建团队 Skill（403）、成员绑定他人私有 Skill（404）、管理员读取成员私有 Skill（404）、团队助手绑定私有 Skill（422）、陈旧 revision 更新（409）、停用/撤权后显式选择（403，不写消息）、已绑定团队 Skill 直接转私有（409）。
- 边界：按需发现路径要求运行快照中的 revision 与当前 revision 一致；Skill 更新后该运行不能再读取旧发现条目，需重新提交。

## 后置真实验收条件（本次未做）

1. 在两端已授权的同一代表场景、同对象/筛选/统计粒度下，用同一原始问题核对技能目录可见数量、名称与安装结果；记录测试日期、账号角色（不记录凭据）、版本和原始问题。
2. 在开物侧完成一次私有导入 → 绑定到私有助手 → 更新 → 查看版本历史 → 停用/撤权 → 恢复的完整操作，保留页面可见结果与原始回执；核对更新后旧运行仍使用旧快照。
3. 若授权范围包含小管宝/ClawHub 原生技能发现与安装，再对照其目录、安装、更新、版本和撤权行为；本次不得访问真实 ClawHub，也不得批量安装。
4. 合成测试、代码存在和本文件预期均不能替代真实业务验收；总控独立验收并核实正式合入后，才可标记完成。
