# BCS 命令迁移与兼容验证

| 操作 | 执行者 | 迁移边界 |
| --- | --- | --- |
| `session complete` | 无 | 自由群不结束根 Session。Local 观察成员执行状态，Inhouse 按窗口收卷。 |
| `terminate-group` | Local Runner | 按原身份向本机 BCS 发送 `POST /groups/{gid}/terminate`，校验响应中的群 ID、终止标志和状态。失败时在 release 阶段补偿，不追溯修改证据稳定性。 |
| `group-status` | 无 | 仅查询本轮 Session 及消息。 |

建群、查询和直聊继续使用 bcs-cli。主从保留原生 `bcs_task_complete`。Inhouse 不清理远端群或成员。独立评测端无需向 Driver 共享归档或凭据。

## 下线前检查

1. BCN 维护者列出命令、下线版本、原接口、调用方权限、回执和失败语义。Bench 维护者核对脚本、Skill、Profile 和案例的实际依赖。
2. 保持原调用身份、提交时序、业务 Prompt、评分与清理规则。先对同一请求比对路径、身份头、正文和回执，拒绝、超时、响应丢失都不能算成功。
3. 新旧 CLI 搭配对应协作 Skill 分别在 Local 和指定 Inhouse 测试沙箱验证四种策略。核对收卷原因、业务输出、分项分数和清理状态，再用同一归档重评。记录版本与运行 ID，不记录凭据。
4. Bench 先合入并更新评测包。BCN 同步最新 dev 后仅移除自己的命令与说明，确认 Bench 无差异，再复测主从和对等群。任一环境未验证时暂缓下线。
