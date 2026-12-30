# clawbench-bcn

支持本地和内部沙箱评测。以下为本地运行流程。命令行负责启动被测成员、提交任务、回收证据并执行代码评分。独立评测 Agent 根据归档材料生成详细报告，并在案例需要时提供模型评分。

- [案例目录与编写示例](../../../bench-case/bcn-bench-case/README.md)
- [独立评测 Agent 操作说明](SKILL.md)
- [BCS 命令迁移与兼容验证](references/lifecycle.md)

内部沙箱的 Solo、A2A、主从和对等群评测从 [Skill 的内部沙箱流程](SKILL.md#内部沙箱评测) 进入。在沙箱执行一次命令即可发题、回收会话并输出 result.json。内部连通性 Case 同时执行代码评分和 LLM Rubric；追加 `--report` 可从结果生成 Markdown 报告。

## 环境准备

以下命令均从 Avernet 仓库根目录执行。准备 Python 3、Node.js 22.19 或更高版本，以及可通过 PATH 调用的 OpenClaw。每次运行默认从 `~/.openclaw/openclaw.json` 读取模型配置，为本轮成员生成各自的配置文件。可通过 `--model-config <文件>` 指定其他模型配置。

```bash
BENCH=apps/evolverun/clawweb-skills/clawevolve-skills/clawbench-bcn/scripts/bench.py
CASES=apps/evolverun/bench-case/bcn-bench-case/local
python3 -m pip install -r apps/evolverun/clawweb-skills/clawevolve-skills/clawbench-bcn/requirements.txt
```

声明 `runtime.json` 的案例会先准备或复用业务依赖。准备脚本正常结束、失败、超时或被 Ctrl+C 中断后，运行器会清理本轮创建的准备进程组；只有确认组内无活动进程才报告清理成功，不按端口或进程名终止其他任务。

Solo 直接运行 OpenClaw，可跳过以下服务准备。其余三种策略需要已构建的 BCN 插件、健康的 Backend 和 BCS；首次使用时准备依赖：

```bash
./singlebox/singlebox.sh setup baas backend bcs
```

基础服务尚未运行时执行以下命令。BAAS 为 Backend 提供本地凭据。已有健康服务时直接复用，重新启动 Backend 可能重新初始化本地 SQLite 数据库。

```bash
./singlebox/singlebox.sh start baas backend bcs
```

Runner 负责本轮被测 Agent 的生命周期。基础服务由使用者管理；确认其他任务已结束后，可执行 `./singlebox/singlebox.sh stop bcs backend baas`。

## 选择策略并运行

| `--strategy` | 通信与交付方式 |
| --- | --- |
| `solo` | 单个 OpenClaw Agent 直接作答，使用单成员 Profile。 |
| `manager-worker`（默认） | Runner 将 Prompt 提交为群协作目标，管理者派工、汇总并正式收卷。 |
| `peer-to-peer` | 成员可用 `bcs_route` 直接交接，当前版本由入口成员在群内答复，Runner 独立收卷。 |
| `a2a` | 每位成员均可用 `bench_consult` 与本轮其他成员直聊。入口成员通过根 ChatRun 返回最终答复。 |

### 对等群如何收卷

自由群聊没有统一的任务结束信号。被测成员只需在群内协作和答复，无需安装评测 Skill 或主动结束 Session。

- **Local** 通过各成员的 OpenClaw Gateway 查询本轮会话。全员执行结束后，连续观察至少 10 秒，期间出现新活动则重新计时。状态不明时等到案例时限。只清理本次创建的成员和临时群。
- **Inhouse** 到达 `timeout_seconds` 后收卷，不终止远端 Bot 或群聊。Session 仍为 `running` 时也能评分。

`peer_close_reason` 为 `idle`（本地空闲）或 `window`（窗口到期）。以 `peer_cutoff_ms` 为界，入口成员最后一条非空群答复作为交付候选，跳过单独的 `NO_REPLY`。证据完整时，即使未作答也按案例规则评分。证据缺失或不稳定时跳过评分。

`delivery_seconds` 从发题算到交付候选答复，缺少候选或时间不可核实时为 `null`。答复是否满足任务要求仍由案例评分判断。`observation_seconds` 记录观察时长，`bench_seconds` 记录 Runner 耗时（Local 不含独立评测 Agent，Inhouse 包含本次评分，离线重评不计归档等待时间）。

Inhouse 离线重评仅支持使用采集时的 Runner 和原始 Case。跨版本对比请使用同一版本重新运行各组评测。

### A2A 的评测范围

- Local 评测基于 BCS 直聊的请求与响应。调用方等待 `bench_consult` 返回，支持 A → B → C 逐级咨询。入口 A 可以继续咨询其他成员，直到 A 返回最终答复。普通任务允许零次咨询。
- 咨询使用调用者自己的 Bot 身份，回复只返回给调用者。所有咨询共用 Case 的时间上限。若 A 正在等待 B，B 反向同步咨询 A 会被拒绝。多跳等待环同样受限。
- 根 ChatRun 只代表 Runner 发给 A 的请求。收卷时 Runner 关闭新的咨询入口，检查已登记的调用，并尝试取消仍在运行的调用。无法确认调用终态时跳过评分。
- Inhouse 当前验证两个 Bot 之间的一次直聊。两种环境都不验证入口答复后继续发生的异步协作，也不据此判断整个网络已空闲。跨策略得分反映各自执行方式下的任务表现，不能单独归因于通信协议。

### 本地运行示例

Local P2P 和 A2A 原样复制各成员的 `AGENTS.md`。如需指定交接顺序或交付格式，请在 Case 的 Prompt 或成员 Profile 中说明。

以下命令使用同一份报价选择题和同一个代码评分器。请在设置了上节 `BENCH`、`CASES` 的终端执行：

```bash
CASE="$CASES/task_03_quote_selection"
python3 "$BENCH" run --mode local --strategy solo --bench-dir "$CASE" --profile-dir "$CASE/profiles-solo"
python3 "$BENCH" run --mode local --strategy manager-worker --bench-dir "$CASE"
python3 "$BENCH" run --mode local --strategy peer-to-peer --bench-dir "$CASE"
python3 "$BENCH" run --mode local --strategy a2a --bench-dir "$CASE"
```

验证预置文件和 Skill，或验证三人逐级咨询，可分别执行以下命令。

```bash
python3 "$BENCH" run --mode local --strategy a2a --bench-dir "$CASES/task_06_workspace_connectivity"
python3 "$BENCH" run --mode local --strategy a2a --bench-dir "$CASES/task_19_a2a_chain"
```

默认 Profile 为案例下的 `profiles/`。添加 `--check` 仅校验案例与成员配置。使用 `--output-dir <目录>` 可更改运行输出父目录。

## 查看结果

默认运行目录为 `~/.cache/clawbench-bcn/runs/<run_id>/`。先查看 `result.json`，分别读取执行状态、评分状态和得分。

| 结果 | 含义 |
| --- | --- |
| `execution_status=completed` | P2P 表示评测窗口已收卷，业务是否成功看评分。其他策略表示已取得正式交付。 |
| `grading_status=completed` | 评分已完成，`score` 为正式得分，0 分也是有效结果。 |
| `grading_status=skipped` | 跳过评分，得分为空。检查执行状态、`evidence_complete`、`evidence_stable` 和 `cleanup`。例如，A2A 咨询缺少可确认的终态时，主任务可以已交付而评分跳过。 |
| `grading_status=awaiting_evaluation_agent` | 模型评分或混合评分案例在等待独立评测 Agent 提交评分。 |

`runner.log` 记录运行过程，`evidence/` 保存会话归档，`artifacts/final.md` 保存取得的正式答复。`report.md` 为结果摘要，`evaluation-request.json` 用于交接详细报告。自动评分案例可以同时显示“得分 1.0”和“等待生成报告”。

对于已归档的运行，退出码 `3` 表示执行已完成、报告待交接；`1` 表示被测执行未完成；`2` 表示环境错误或资源释放未确认。自动化调用方应读取 `result.json` 判断得分。对外分享前请检查报告和证据；运行目录下的模型配置及私有日志可能包含凭据。

## 评分与报告

| 案例评分类型 | 计算方式 |
| --- | --- |
| `automated` | 案例提供 Python 函数 `grade(transcript, workspace_path)`，返回各项分数。最终分取代码检查项平均值。 |
| `llm_judge` | 独立评测 Agent 依据 Rubric 或 Grading Criteria 给出维度分和总分。 |
| `hybrid` | 代码分与模型分按 `grading_weights` 加权，默认各占 50%。 |

评分器的 `workspace_path` 指向运行目录下的 `artifacts/`，可读取正式答复及评分阶段准备的 `bcn-evidence.json`。预置文件和业务 Skill 则放在成员 Profile 中，目录示例见[编写案例](../../../bench-case/bcn-bench-case/README.md#编写案例)。

将 `evaluation-request.json` 交给独立评测 Agent，按[报告提示词](prompts/report.md)生成报告，再执行：

```bash
python3 "$BENCH" finalize --run-dir "$RUN_DIR" --report "$REPORT_FILE"
```

其中 `RUN_DIR` 为本次运行目录，`REPORT_FILE` 为已生成的报告文件。若评分状态为 `awaiting_evaluation_agent`，另传 `--assessment <评分JSON文件>`，其中包含 `scores` 和 0 至 1 的 `total`。完成后可在运行目录查看 `analysis-report.md`。代码已评分或已跳过评分的案例只补全报告。

## 运行单元测试

```bash
python3 -m unittest discover -s apps/evolverun/clawweb-skills/clawevolve-skills/clawbench-bcn/tests -v
```
