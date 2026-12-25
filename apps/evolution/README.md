# RSI 执行 SDK

这里产出沙箱运行时、策略/评测插件示例和 Backend 使用的 ARCA 客户端，**不部署独立 RSI 应用**。用户只访问 Gateway → Backend。Backend 的 [Run 服务](../backend/src/agentclaw/community/core/evolution_runs/README.md)冻结父修订、插件版本和可修改范围，异步拉起一次性沙箱。作者代码不在 Backend 进程内执行。

| 阶段 | 沙箱中的工作 | Backend 采纳的结果 |
| --- | --- | --- |
| 父版评测 | 评测镜像读取限定的父版输入 | 固定 case 和 seed 的父分 |
| 策略 | 独立策略镜像读取冻结输入并提出补丁 | 通过范围和权限校验后只登记 candidate；也可以不交候选 |
| 候选评测 | 相同评测版本、case 和 seed 读取候选输入 | 记录证据、候选分和判定，不移动 active |

零模型样例见 [persona 策略](examples/image-strategies/persona-heading/) 与[标题评测](examples/image-evaluators/persona-heading/)；模型样例见 [meeting 策略](examples/image-strategies/meeting-llm/) 与[八题 IFEval](examples/image-evaluators/meeting-ifeval/)。后者完整路径是 8 次父评测、1 次策略、8 次候选评测；模型凭据留在宿主侧。面向协作者的策略 SPI、`StrategyContext` 能力边界与热注册说明见[RSI 策略开发与热注册指南](docs/strategy-development-guide.md)。

## Context Boundary

```yaml
purpose: Provide the isolated RSI execution protocol and plugin runtime.
provides:
  - StrategyContext
  - Strategy and evaluator image manifests and offline step entrypoint
  - ARCA host client and synthetic probes
consumes:
  - avernet_genome pure patch and mutation contracts
internal_dependencies: []
```

### Change impact

按[镜像构建、验证与登记步骤](deploy/arca/README.md)以各自的发布身份登记两个不可变 digest。新版本无需重启 Backend；登记成功不自动放行执行，已提交的 Run 不跟随新版本。修改线协议时同时运行 `scripts/ci_test.sh`、Backend 离线 Run 契约，并按[预发手册](../../docs/specs/2026-12-03-evolution-backend-control/preflight.md)核验目标镜像、实例销毁和 active。

## 挂载任务中的宿主 Agent

新挂载策略如需使用宿主模型中继，在 `strategy.json` 的 `needs` 中声明 `"models@1": {}`。
使用 `agent_backend=host` 时，宿主按运行记录固定模型，并复用 AgentSwarm 的 LLMProvider。
`ctx.model` 与 `ctx.models` 指向同一接口。模型调用不会启动策略 Bot，也不能访问工具。

```python
reply = await ctx.model.complete(
    messages=[{"role": "user", "content": "Summarize the supplied evidence."}],
    max_tokens=1024,
)
```

**SDK 1 升级兼容性**。旧包即使没有声明 `models@1`，只要执行器已注入模型提供方，
或非 host 模式已配置沙箱模型客户端，仍可直接调用 `ctx.models.complete()`，无需重新打包。
这条兼容规则不会启动宿主模型中继。使用中继仍需显式声明能力、固定插件版本并由宿主绑定模型。
host 模式不会读取沙箱模型凭据。直接调用 `build_context` 时，省略 `granted` 可沿用已注入的模型，
显式传入的授权列表（包括空列表）则限定可用能力。

支持可选的首条 system 消息和以 user 结束的多轮文本。每次运行最多 8 次调用，
单次最多 64 条消息、96 KiB 请求和 8192 个输出 token。模型不可用时调用失败，
不会回退到沙箱环境中的密钥。当前 `cost_usd=0.0` 表示没有金额数据。

在策略包的 `strategy.json` 中声明 `agents.isolated@1` 和 `storage@1`，参数 schema 允许 `agent_backend` 和可选的 `max_agent_calls`。发布时将 `skills/<名称>/SKILL.md` 一起打包。两个示例默认继续在本地执行，选择 `agent_backend=host` 后由宿主执行带可选文件附件的独立任务。策略的 `run(ctx)` 决定执行顺序、选取哪些证据、是否修改以及提交什么候选。

```python
key = await ctx.storage.write("output/review.diff", diff.encode())
reply = await ctx.subagents.run(
    skill="review",
    prompt="Check the proposed change against the supplied evidence.",
    inputs={"task": task_key},
    files={"review.diff": key},
)
```

- [运行存储](src/avernet_evolution/core/evolution_strategy/storage.py)只接受本次运行的逻辑键。`input/x` 对应只读的 `run_input_dir/storage/x`，`output/x` 对应可读写的 `output_dir/storage/x`。用 `await ctx.storage.read(key, offset=0, limit=4096)` 按字节读取。写入的对象纳入结果摘要。跨轮增量仍用 `ctx.state`，提交候选仍用 `ctx.candidates`。

### 分片交付工作区快照

可用 `avernet_evolution.workspace.workspace_usage(archives)` 预检压缩后的总字节数、分片数、限额与余量。余量为负时，SDK 在写入任何分片前拒绝整个批次。选择哪些数据由策略决定。

支持 `workspace_v1` 的挂载宿主允许 prompt 策略携带二进制资料。策略需要
`agents.isolated@1` 和 `storage@1`。只在拥有读取授权的运行中导出已冻结的仓库。
[工作区协议](src/avernet_evolution/workspace.py)使用 6 MiB 分片，每次最多 32 个 ZIP，
合计最多 512 MiB。已有文本附件独立计量。宿主只按运行、调用序号和分片下标读取，
校验长度和摘要后交付清单。清单中的分片路径相对于临时工作区，顺序拼接后按整包摘要校验。
将归档作为数据读取，不能执行其中的脚本或跟随符号链接。临时副本可写，候选仍须对照冻结版本校验。

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from avernet_evolution.workspace import repository_archives

with TemporaryDirectory() as scratch:
    snapshots = await repository_archives(ctx.repos, ["project"], Path(scratch))
    snapshots["evidence.zip"] = authorized_archive
    reply = await ctx.subagents.run(prompt=prompt, workspace=snapshots)
```

- [执行器](src/avernet_evolution/plugins/mount_subagents.py)支持独立 prompt 或插件内 Skill。策略通过 `files` 指定附件名与存储键的映射，远端只接收选定的文件，无沙箱工作目录、存储凭据或仓库写权限。普通本地角色沿用原执行器。宿主与插件均检查调用上限，默认 32 次，可设 1 至 64 次。请求正文和回复内容各限 96,000 字节，运行总时限仍生效。
- [附件准备](src/avernet_evolution/plugins/mount_attachments.py)接受最多 1,024 份 UTF-8 文件。5 份以内逐个发送，超过时按大小降序保留前 4 份，其他原文合并到保留文件名 `evidence-index.txt`，索引提供起始行、字节数和逻辑名。含索引总计超过 96 MiB 会拒绝本次调用。
- 挂载协议沿用 `output/agent/N.request.json` 和 `N.response.json`，序号从 0 开始。先写入 `N.files/0` 等附件对象，再发布请求。请求字段为 `role`、`skill`、`input` 和可选的 `attachments` 列表，每项只含 `file_name`、`size`、`sha256`。宿主按调用序号和附件下标生成临时下载链接，使用消息附件传输。回复需要原请求字节的 SHA-256 十六进制 `digest` 以及 `content` 或脱敏错误码 `error`。宿主独立限制工具和记忆权限。
- 宿主回复 `error: "timeout"` 时，本次调用返回 `ExitStatus.TIMEOUT`，仍计入调用预算。仓库优化策略会记录该任务的分析失败，用其他已完成的分析继续汇总。独立评审超时不会批准候选。其他宿主错误仍会终止执行。
- 如果对象存储中已有回复而策略仍在等待，检查挂载目录是否缓存了文件不存在的结果。[挂载客户端](src/avernet_evolution/plugins/mount_subagents.py)每遇到五次文件缺失就重新列举该运行的 `output/agent/` 目录，仍仅读取并校验当前序号的回复，不重发请求或延长截止时间。
- 仅需报告时，声明入口 `avernet_evolution.plugins.skill_strategy:Strategy`，提供 `skills/main/SKILL.md`，按需传入 `params.inputs`、`params.files`。[通用入口](src/avernet_evolution/plugins/skill_strategy.py)将内容写入 `artifacts/report.md`。需要提交候选时参照[仓库优化](examples/image-strategies/aicoding-rsi/aicoding_strategy.py)和[目标 Bot 进化](examples/image-strategies/bot-goal-rsi/bot_goal_strategy.py)编写策略自己的校验和提交逻辑。
- 仓库优化示例会将长判断按顺序拆为 `text_chunks` 并逐行写入综合分析附件。综合分析返回无效 JSON 或报告读取失败时，仅在预留编辑和独立复核调用后仍有预算时重试一次。有效的 `{"selected": null}` 表示无需修改，不触发重试。
- 仓库优化示例先用 `dima_ids` 筛选任务，再按任务键顺序取前 `max_tasks` 条符合终态条件的任务，最后应用增量缓存和调用预算。指定 `force_rejudge: true` 可重放该范围内的已缓存任务，保留其他任务的进度。生成候选时使用 `repo:glob` 限定可改路径，`target_repos` 可进一步收窄仓库范围。
