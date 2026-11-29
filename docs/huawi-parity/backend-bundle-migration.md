# 客户私有业务配置后端批量迁移

复用开物现有会员鉴权及业务 API，不逐项操作浏览器、不直接写数据库、不扩大原 MCP 权限。此命令适用于已审核的只读 Skill 以及独立只读验收助手，不是通用管理员代登录机制。

## 使用方式

由目标会员在自己的受信任终端正常登录（隐藏密码输入），或者由已取得本人合法 API 会话的调用方直接调用 `apply_bundle`。客户端只在内存中持有新建 API 会话，结束后正常 logout，不接触浏览器 Cookie；目标会员的其他登录会话不受影响。操作端必须使用正确 HTTPS 工作台地址并确认会员账号。不得把密码放进参数、清单、日志或工具输入。

```bash
python scripts/migrate_private_business_bundle.py --manifest approved.json
python scripts/migrate_private_business_bundle.py --manifest approved.json --apply --receipt migration-receipt.json
python scripts/migrate_private_business_bundle.py --manifest approved.json --rollback --receipt rollback-receipt.json
```

无 --apply / --rollback 时只预览业务配置，不进行业务配置写入（登录、退出本身产生正常会话变更）。清单需明确目标会员 username、私有 assistant_id、assistant_base_revision、assistant_base_sha256、connection_id、connection_revision、existing_skill_ids 以及 skills 数组。每项 Skill 指定 name、审核正文 SHA256、default 布尔值；复用已有资产必须指定 id，新导入使用明确审核过的 markdown 文本及唯一版本化名称。不得直接导入不明原始插件、运行代码、授权配置或带副作用的业务规则。

## 审计及安全边界

- 正常会员登录后校验 /auth/me；私有资源必须是该会员所有且可编辑。管理员角色不能代替其他会员私有资源。连接要求原版本、connected，助手仅绑定 describe/query 且不自动审批；原连接配置不写。
- 已有 Skill 正文哈希、启用状态、空工具声明、空附加资源必须完全匹配；Skill PATCH 暂无 expected_revision，不覆盖发生冲突的已有 Skill。缺失的已审核 Skill 通过正式 import API 创建；有同名但不匹配或多条同名时拒绝。
- 默认规则显式写入助手 instructions，普通对话不必手动选择 Skill。保留原助手指令，以版本化规则段覆盖旧业务规则文字冲突而不扩大授权。助手更新走 expected_revision，并独立 GET 核对实际结果。无变化重复执行不再修改。
- 批量导入要求同一账号同一时间只有一个迁移操作；现有 import API 无幂等键，不将不确定请求自动重试，不承诺跨多个资源原子事务。失败可能留下已成功导入但未绑定的私有 Skill，保留并重新预览，不盲目删除。
- 回滚只在已应用的助手版本及内容仍精确匹配时通过 CAS 恢复原指令和原 Skill 绑定，不删除 Skill、不恢复旧数据库。出现后来编辑则拒绝。
- 真实客户配置仍需正常会员认证及明确资产审核，不能伪造用户、读取浏览器凭据或绕过安全检查。实际业务运行需另外使用正常只读工具及人工审批，本命令不提交业务问题或执行 MCP。
