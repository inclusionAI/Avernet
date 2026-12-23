# Singlebox Profiles

项目后续新增的 singlebox Bot profile 统一放在 `singlebox/agents/`。每组 profile 使用一个稳定主题名的子目录，由该目录的 `bots.json` 定义要启动的 Bot。

## 目录约定

```text
singlebox/agents/
├── README.md
└── <name>/
    ├── README.md
    ├── bots.json
    └── <source>/
        ├── AGENTS.md
        ├── IDENTITY.md
        ├── KNOWLEDGE.md
        ├── TOOLS.md             # 按需提供
        └── skills/              # 该角色需要的 Skill
```

- `--profile-dir` 指向包含 `bots.json` 的具体子目录，不指向 `singlebox/agents/` 本身。
- 同一组新增 Bot 时，在该组目录下追加 source 子目录和 bots.json 条目；新增独立主题组时，在 `singlebox/agents/` 下追加子目录。
- 命名表达稳定职责，不包含开发阶段或 Bot 数量。
- 沿用 singlebox 现有 manifest、角色文件、端口和 Skill 复制规则。各角色只在自己的 `skills/` 中提供所需内容；bots.json 的 `skills` 字符串仅为能力描述。
- `bots.json` 条目的 `name` 同时用于 `botId` 和 `botName`。
- v1、v2 的每个 Bot 都可设置 `lifecycle`：`resident`（常驻，省略时的默认值）或 `ephemeral`（一次性）。`status bots` 会展示该值。它描述的是 Bot 身份，与 `runtime`、一次性协作或会话无关。

## 停止、清理和删除身份

`stop bots` 只停止进程，`clean bots` 还会移除启动日志等可再生文件。两者保留 profile、工作区、会话和首次启动进度。旧五 Bot 脚本的 `force-stop-bots`、`clean-bots` 不删除身份。一次 Run 或 Session 结束也不会触发删除。

常驻身份的有效范围是当前 BCS 数据库。`clean bcs` 会删除本地 SQLite 和生成的配置，有 Bot 会话时拒绝执行。若确实要重置整个本地环境（包括常驻身份、群和消息），使用 `clean bcs_bots` 或范围更大的 `clean all`；动态组附带原 `--profile-dir DIR`。两者会同时清除匹配的会话和首次启动进度，不清空工作区，也不会向远端发出 DELETE。其他组的会话或未确认的 purge 会阻止重置。

确需删除时，使用启动时的隔离根目录、端口和 manifest。不要让不同组共用同一个 profile。先停止 Bot，**保持本地 BCS 运行**。OpenClaw 需要 `lsof` 确认端口已停止。

```bash
./singlebox/singlebox.sh status bots --profile-dir DIR
./singlebox/singlebox.sh stop bots --profile-dir DIR
./singlebox/singlebox.sh purge bots --profile-dir DIR                     # 仅 ephemeral
./singlebox/singlebox.sh purge bots --profile-dir DIR --bot-profile NAME  # 单个 ephemeral
# 仅在明确要删除指定常驻身份时使用；NAME 是 profile，不是显示名称
./singlebox/singlebox.sh purge bots --profile-dir DIR --bot-profile NAME --allow-resident
```

旧五 Bot 不传 `--profile-dir`，均按常驻保护。删除命令从本地 `.bcs/session.json` 读取 UUID，向对应的本地 BCS 发出 DELETE，再以 GET 404 确认。成功后仅移除该会话及重试记录，不清空工作区。失败时保留会话、返回非零；检查端口、权限和身份后重试同一命令。若 DELETE 回包丢失或确认失败，`.bcs/purge-pending.json` 只记录 UUID、profile、生命周期和时间，重启前须先完成重试。

## Avernet 使用帮助

已交付目录为 `singlebox/agents/avernet-help/`，一期只包含自定义协作助手 `avernet-help-collaboration`。该助手提供咨询、YAML 编写/校验和只读副屏预览，不自动建群或执行协作。设计与验收边界见 [spec](../../apps/bcs/specs/2026-09-23-collaboration-definition-preview/spec.md) 与 [tasks](../../apps/bcs/specs/2026-09-23-collaboration-definition-preview/tasks.md)。

交付完成后，在仓库根目录使用：

```bash
./singlebox/singlebox.sh start bots --profile-dir singlebox/agents/avernet-help
./singlebox/singlebox.sh status bots --profile-dir singlebox/agents/avernet-help
./singlebox/singlebox.sh restart bots --profile-dir singlebox/agents/avernet-help
```
