# BCS 命令迁移与兼容验证

| 操作 | 执行者 | 迁移边界 |
| --- | --- | --- |
| `session complete` | 对等群 Driver | 通过 `scripts/bcs_lifecycle.py` 向原根 Session 提交，保留 JSON、@文件、可选 error 和重复提交回执。 |
| `terminate-group` | Local Runner | 用建群时的环境清理已确认的临时群。首次失败在 release 补偿，不追溯更改已采集证据的稳定性。 |
| `group-status` | 无 | Bench 不调用。 |

建群、消息、轮询、私聊和成员准备仍使用 bcs-cli。主从使用 bcs_task_complete。Solo 和 A2A 不调用这两个写接口。Inhouse 超时只停止等待，不终止远端群。

## 部署与身份

Local 启动方式不变。Inhouse 按 [Driver 交卷说明](../SKILL.md#对等群-driver-交卷) 部署。共享的是本次评测资源，凭据留在各 Bot 的执行环境。终端只能访问发起方目录时，不应启用不同 Bot 的 Driver 评测。

支持 Local 和沙箱直连 BCS 的 Bot Token 路径。沿用运行环境的 BCS 地址或 Bot 会话文件、Bot Token、Actor 和可选 Cookie。仅配置编译时默认地址、依赖办公网 OAuth 或 AgentPass 代理的环境不在此入口的支持范围内。禁止复制凭据、降级鉴权或使用发起方代交。

## 下线前检查

1. BCN 维护者列出命令、下线版本、原接口、调用方权限、回执和失败语义。Bench 维护者核对脚本、Skill、Profile 和案例的实际依赖。
2. 保持原调用身份、提交时序、业务 Prompt、评分与清理规则。先对同一请求比对路径、身份头、正文和回执，拒绝、超时、响应丢失都不能算成功。
3. 新旧 CLI 搭配对应协作 Skill 分别在 Local 和指定 Inhouse 测试沙箱验证四种策略。核对 Driver 执行记录、正式输出、分项分数和清理状态，再用同一归档重评。记录版本与运行 ID，不记录凭据。
4. Bench 先合入并更新评测包。BCN 同步最新 dev 后仅移除自己的命令与说明，确认 Bench 无差异，再复测主从和对等群。任一环境未验证时暂缓下线。
