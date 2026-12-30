# BCS 命令迁移与兼容验证

| 操作 | 执行者 | 迁移边界 |
| --- | --- | --- |
| `session complete` | 对等群 Driver | 通过 `scripts/bcs_lifecycle.py` 向原根 Session 提交，保留 JSON、@文件、可选 error 和重复提交回执。 |
| `terminate-group` | Local Runner | 用建群时的环境清理已确认的临时群。首次失败在 release 补偿，不追溯更改已采集证据的稳定性。 |
| `group-status` | 无 | Bench 不调用。 |

建群、消息、轮询、私聊和成员准备仍使用 bcs-cli。主从使用 bcs_task_complete。Solo 和 A2A 不调用这两个写接口。Inhouse 超时只停止等待，不终止远端群。

## 部署与身份

Local 启动方式不变。Inhouse 按下方说明部署。共享的是本次评测资源，凭据留在各 Bot 的执行环境。终端只能访问发起方目录时，不应启用不同 Bot 的 Driver 评测。

支持 Local 和沙箱直连 BCS 的 Bot Token 路径。沿用运行环境的 BCS 地址或 Bot 会话文件、Bot Token、Actor 和可选 Cookie。仅配置编译时默认地址、依赖办公网 OAuth 或 AgentPass 代理的环境不在此入口的支持范围内。禁止复制凭据、降级鉴权或使用发起方代交。

## 当前版本的对等群交卷

仅当你是本轮评测的 Driver 且已完成协作时，使用自己的 Bot 身份提交原始 JSON 交付。普通群消息不能结束 Session。Local 按临时工作区 TOOLS.md 执行。

Inhouse 启动前，确认 Driver 可以执行同版 Skill 并只读访问本轮 capture.json。沿用原建群权限，发起方指定其他 Driver 时需已获 BCS 授权。Driver 在共享评测目录按当前根 Session ID 匹配对应的 bench-runs/<run_id>/capture.json，禁止按时间猜测或读取其他任务的答案。使用自定义输出目录时相应替换路径。

```bash
python3 skills/clawbench-bcn/scripts/bcs_lifecycle.py session complete "<根 Session ID>" \
  --capture "bench-runs/<run_id>/capture.json" --output @delivery.json
```

delivery.json 是 Driver 自行准备的交付文件，内容为合法 JSON，也可直接传 JSON 字面量。不要覆盖 Runner 的结果文件。无法确认身份、会话或回执时，保留失败信息，由 Runner 查询原会话，禁止代交。

## 下线前检查

1. BCN 维护者列出命令、下线版本、原接口、调用方权限、回执和失败语义。Bench 维护者核对脚本、Skill、Profile 和案例的实际依赖。
2. 保持原调用身份、提交时序、业务 Prompt、评分与清理规则。先对同一请求比对路径、身份头、正文和回执，拒绝、超时、响应丢失都不能算成功。
3. 新旧 CLI 搭配对应协作 Skill 分别在 Local 和指定 Inhouse 测试沙箱验证四种策略。核对 Driver 执行记录、正式输出、分项分数和清理状态，再用同一归档重评。记录版本与运行 ID，不记录凭据。
4. Bench 先合入并更新评测包。BCN 同步最新 dev 后仅移除自己的命令与说明，确认 Bench 无差异，再复测主从和对等群。任一环境未验证时暂缓下线。
