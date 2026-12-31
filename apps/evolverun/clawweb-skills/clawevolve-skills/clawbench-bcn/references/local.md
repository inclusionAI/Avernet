# 本地执行检查项

## 发起前

- 确认 Python 已安装 PyYAML，Node.js 版本至少为 22.19，OpenClaw 在 PATH 中。用 `--check` 校验 Case 和 Profile，此步骤不验证模型和服务。
- 从 Skill 目录运行时，案例目录和自定义 Profile 建议使用绝对路径。默认读取案例下的 `profiles/`。Solo 只使用一份成员配置，关闭 BCN 插件、渠道和默认协作 Skill。
- 除 Solo 外，确认 BCN 插件已构建，Backend 和 BCS 已就绪。检查失败时向用户返回 Runner 的准备提示，不重启共享服务或启动默认 Demo。
- 默认从 `~/.openclaw/openclaw.json` 提取模型字段。遇到证书链错误时检查 Node 信任的 CA，保留证书验证。

## 核对证据

- 在 `run.json` 中核对策略、成员和实际会话。在 `evidence/<成员>/` 查找对应原始记录。单独说明日志缺失与模型用量缺失。
- A2A 对照 `run.json` 的 `consultation_count`、`consultation_replies_received` 和 `evidence/session.json` 的 `consultations`，逐条核对发送者、接收者、会话及回执。
- 核对 `cleanup` 和证据稳定性。Solo 的 `solo-agent-private.log`、`solo-stderr-private.log` 及运行配置可能包含私有内容，不纳入可分享材料。
