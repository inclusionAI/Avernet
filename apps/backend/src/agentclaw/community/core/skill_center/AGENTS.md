# Skill Center 维护约束

从 [Context Boundary](README.md#context-boundary) 确认模块职责。接口变更沿 Router、Protocol、服务到 Repository 或 Plugin 验证。公开 wire 以 Router 与 DTO 为准，业务语义以领域合同和测试为准。历史 Spec 用于追溯决策。

## 身份与期望态

- Bot 入口兼容历史 locator。解析后用稳定 entity、Bot 和环境定位资源，使用当前 Owner 与真实 actor 做授权和审计。Bot ID 可以重复，歧义与查询失败须关闭访问。写入在编辑保护内复核权限。
- Bot 有效态由 Installation 和 [Capability State Reader](services/bot_capability_state_reader.py) 提供。资产、集合、排除和来源是输入。成员关系不能证明未知历史来源。普通资产和发布查询保持只读，不触发 Bot 同步。
- Skill 与集合成员的写入共享目标 Bot 的事务边界。事务内复核成员身份、来源与冲突。区分用于排除的原始成员键和用于归属判定的稳定资产身份。平台 Default MCP 是独立政策来源。Bot MCP override 属于 Bot，集合变更或暂时失去供给不能清除它。
- 修改批量 Apply 时，同时检查 Manifest 与 Genome 调用方。保留分组提交、冲突边界和重试证据。历史默认补齐开关按环境上线，确认回填后再切换。

## 资源与发布

- Local 内容归 Bot，Repo 与 Center 可共享。保持现有来源标识。Center 内容通过 [精确版本物化](services/skill_version_materializer.py) 写入 Canonical Store，消费绑定已发布版本的内容及其依赖。外部异常、下载凭据和私有地址留在服务端。
- Space 成员资格、编辑 Grant 与租约各有不同责任。编辑创建不可变 revision 后以 CAS 切换。发布冻结本次输入，外部提交结果不确定时复用同一 Attempt 恢复，避免重复提交。DB 与任务队列之间保留幂等重放和补投窗口。
- 资产删除先确认引用和历史归属。下线、删除 Draft 和删除资产各自保留已有持久事实。外部安全观察记录独立于上传成功，恢复不确定提交时沿用已保存的观察身份。

## 设备投影

- 以已提交的期望态解析投影，通过 [Runtime Projector](services/bot_runtime_projector.py) 按引擎交付。局部 mutation 明示变更范围，设备重连可重投完整期望态。Whole Artifact 消费完整内容，文件型引擎依照实际布局和设备回执处理映射。
- Engine 拥有物理目录。排查 Legacy、Pool 和服务构建时先确认设备标识、有效引擎与真实 probe，见 [Skills Pool](../skills_pool/README.md)。发布后的 Service Bot 重启、扩缩容和回滚只消费冻结产物。
- 并发投影可乱序。退休映射须核对同一设备、精确身份及当前是否还有供给。由原请求保存的清理证据只能在对应回执确认后消费。外部共享凭证按源 Bot 锁保护，审批发布负责收敛最终授权。
- 保留设备失败和 DB 成功的独立结果。Desktop 明确离线时等待重连事件，不能把将来可重试解释为当前任务应主动轮询。
- 启停企业安全观察前核对实际数据库 schema 和 provider 能力。退役投影表待旧 Worker、存量任务及回滚窗口退出后交由运维移除。

## 验证入口

从 Backend 应用根选择最贴近的 `tests/community/core/skill_center/`、`tests/community/repository/skill_center/` 或 Legacy/OpenAPI 合同测试。修改依赖边界时同步核对本目录 README 的 Context Boundary 与架构测试。修改企业 SC/OSS、设备 provider 或外部凭证的装配时，在对应 OCB ref 验证 DI 和实际运行时；公共测试只证明社区绑定。
