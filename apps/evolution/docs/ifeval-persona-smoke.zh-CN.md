# 本地验证：用 8 道 IFEval 题比较两个 Persona（不晋升）

评测实现属于 Avernet。§1–2 是独立 Docker 实验，不需要宿主平台、Bot Cookie、策略注册令牌或 Kubernetes；已启用平台的 Bot 用户直接看 §3。只投影两个版本的 `persona/SOUL.md`，不是对完整 Bot（Skill、记忆、工具、模型配置）的复刻。默认部署不启用它，不更改 `behavior-quality@1`。**先用探针验证版本确实生效，再换成真实模型；两种结果分开记录。**

## 1. 第一次跑：无需模型凭据的接线探针

前提：Avernet Evolution 的 Python 3.12 环境、本机 Docker、已审查且**已经在本机**的 OpenClaw 镜像（内含 Node 和 `openclaw agent --local`，支持 provider `request.allowPrivateNetwork`、JSON session 与提示词报告）。不能用 evolution-worker 镜像代替。下列命令在 Avernet 根目录执行；用 Colima 时显式 `export DOCKER_CONTEXT=colima`，否则使用当前 Docker context。

```bash
export PYTHON="$PWD/apps/evolution/.venv/bin/python"
export IMAGE_ID=$(docker image inspect --format '{{.Id}}' "$OPENCLAW_IMAGE")  # 先设置已有镜像名
LAB=$(mktemp -d)
REV=26d8ccdab6fec61b5c83ad6327ea8bda9e580288
curl -fL "https://raw.githubusercontent.com/google-research/google-research/$REV/instruction_following_eval/data/input_data.jsonl" -o "$LAB/input.jsonl"
bash apps/evolution/examples/ifeval/probe.sh "$LAB/input.jsonl" "$LAB/probe"
cat "$LAB/probe/verdict.json"
```

程序校验整份输入的 SHA-256 `67ffeee0fcb87c317c5b08a2de85557b4a7e96ada6178aa645b4954fe4b53d49`；不联网下载、不执行上游代码。只选 8 个固定 ID：validation `1162,2015,1187,2239`；regression `2324,281,3323,2010`。这两个划分是本实验定义的，不是 IFEval 官方划分。评分只实现这 8 题涉及的两条 strict 规则（无英文逗号、首尾 ASCII 双引号），见[上游规则](https://github.com/google-research/google-research/blob/26d8ccdab6fec61b5c83ad6327ea8bda9e580288/instruction_following_eval/instructions.py)。这**不是** IFEval 全量分数，也不评价回答的事实质量。另有现存的明文密钥标记扫描，不是完整安全验证。

探针在专用临时内网启动确定性模型替身。它只在 OpenClaw **实际发出的系统消息**中看到相应 SOUL 标记时才返回指定答案。期望：16 次真实 OpenClaw 调用、验证均值差 `1.0`、`accept`。这个 `accept` 只证明接线，不证明模型变好了。脚本清理专用网络及容器，证据留在 `LAB`。

## 2. 换真实模型：仍然只评测

准备一个**专用 internal bridge**，只连接评测容器和由你管理的模型网关（内网别名 `model-proxy`，端口 `8080`，OpenAI 兼容 `/v1`）。网关应只允许指定模型推理、固定模型版本/采样设置、限制请求/费用；密钥和上游网络只在网关侧。不要使用共享业务网络、生产 Bot 配置、用户 Secret、工作目录或 Docker socket 挂载。此版本要求操作者已具备本地 Docker 权限，**不要为了它给普通 Evolution 服务授予宿主 Docker 权限**。

```bash
"$PYTHON" -m avernet_evolution.plugins.verifiers.ifeval \
  --dataset "$LAB/input.jsonl" --output "$LAB/real" \
  --parent /path/to/parent/SOUL.md --candidate /path/to/candidate/SOUL.md \
  --image "$IMAGE_ID" --network "$EVAL_NETWORK" --model "$EVAL_MODEL"
```

每个 case/revision 都有新的非 root、只读根文件系统容器和临时会话，只允许模型内网、不挂载宿主目录、禁用 Bot 工具。执行器核对模型身份、成功的会话终态、SOUL 注入以及工具列表；失败不拿报错文本评分。每个沙箱有 CPU、内存、进程数及时间上限。`seed=1` 是配对标识；网关不支持确定性采样时，不承诺逐字重放。版本、模型、数据必须在两组之间保持不变。此版只记录 tokens，不计价；报告的 USD 字段不能用来核账或限制实际消费。

`verdict.json` 包含父/候选摘要、判定、各 split 的改进及新失败；每个 rollout 的私有记录含 case/revision/seed、SOUL 摘要、模型、镜像、tokens、原始回答；对应 `.grade` 文件存分数。CLI 的 revision 是**导出 SOUL 字节的摘要**，不是对线上 Genome revision ID 的声明。运行时失败返回 `inconclusive` 和非零退出码；没有统计证据也可能 `inconclusive`，质量不改进可能 `reject`。只使用可发给指定模型的测试材料，证据不要提交到 Git。

## 3. 平台边界

- **在已启用的平台使用：** 选择会生成候选且只改 `persona/SOUL.md` 的策略。保留目标 Bot 的其他 Binding，只把目标条目的 `verification_profile` 设为 `eval-only/ifeval-persona@1`，可参考 [Binding 示例](../../backend/docs/flows/examples/rsi-acceptance/eval-binding.template.json)，其中的 `strategy` 需替换为本环境已注册的 ref。保存后提交**新的** Run。历史 Run 不重算；没有候选就没有 verdict。
- **看什么：** `GET /runs/{run_id}/evidence` 的 `verdict.progress` 只包含 `candidate_id`、`completed` 和 `total`；两个 revision 的同组用例都评分完才递增。8 道公开题加 1 组安全检查共 9 组，完整一轮共 16 次真实推理。按候选查看 `verdict.finalized` 及 `GET /candidates/{candidate_id}` 的分片与门禁。进度不是分数，失败可在未到 9/9 时落为 `inconclusive`；重启补跑可重新从 0 开始。完整路径和鉴权见[接口参考](strategy-api-reference.zh-CN.md)。
- **人工读分：** 展开「候选报告 → 验证（07）→ 公开 benchmark 评分报告」。`benchmark_report.items` 列出每道公开题的 ID、分片、指令规则以及父版本和候选的 strict 分（通过 1，未通过 0）。8 题全部配对后才有 `candidate_points` / `parent_points`（满分 8），第 9 组安全检查不计分。中途失败保留已完成的配对；其余题与总分为 `null`，不能把超时当零分。历史终态无评分卡不会回填；需要分数请在更新后提交新 Run。逐题回答和 SOUL 不在报告内。
- **部署者：** [验证器入口](../src/avernet_evolution/plugins/verifiers/ifeval/__init__.py)提供 `install_profile(base, *, genome, dataset, evidence, sandbox)`，追加 profile、用例及执行/评分方法，**不替换**已有 verifier；治理层也需允许这个已安装的 profile。`build_verifier(...)` 仍可用于独立实验，不是 `method_factory`。部署提供经过校验的固定数据、服务拥有的私有证据目录及[隔离沙箱](../src/avernet_evolution/plugins/verifiers/ifeval/kubernetes.py)。
- **模型与隐私：** 每次 Kubernetes rollout 在新的无工具 OpenClaw Job 内使用指定 revision 的 SOUL。沙箱不持模型密钥也不出网；控制面将引擎消息转给配置的模型，再由引擎确认会话结果。模型传输层须返回 `text`、`tokens` 及真实 `finish_reason`，截断或未明确正常终止不计为成功。只发送获准处理的数据。原始回答留在受保护的证据目录，不放进公共进度事件。按 token 记录使用量，策略预算不是评测费用上限。
- **只评测：** `eval-only/` Run 即使 `accept` 也属于 `not_promotable`；不能自动晋升，也不能通过人工授权 / Apply 交付，不更改 Bot 的 active。这个保护只约束该 Run。此实验没有新增评测注册 OpenAPI，不改变策略注册或日常部署的默认 profile。
