---
name: clawbench-bcn
description: 使用成套 Case/Profile 执行 BCN 群协作评测，归档真实群消息与成员证据、按单 Agent 模板进行代码或模型评分并生成成功或失败报告。支持 local 及内部沙箱四种执行策略，包括 BCN Bench 对等群 Driver 正式交卷，评测由独立 Agent 完成。
---

# BCN 群协作评测

被测群的 Driver 只执行下方交卷步骤。**独立评测 Agent** 负责运行与判分，不参与作答、不加入被测群、不代交。

## 对等群 Driver 交卷

仅当你是本轮评测的 Driver 且已完成协作时，使用自己的 Bot 身份提交原始 JSON 交付。普通群消息不能结束 Session。Local 按临时工作区 TOOLS.md 执行。

Inhouse 启动前，确认 Driver 可以执行同版 Skill 并只读访问本轮 capture.json。沿用原建群权限，发起方指定其他 Driver 时需已获 BCS 授权。Driver 在共享评测目录按当前根 Session ID 匹配对应的 bench-runs/<run_id>/capture.json，禁止按时间猜测或读取其他任务的答案。使用自定义输出目录时相应替换路径。

```bash
python3 skills/clawbench-bcn/scripts/bcs_lifecycle.py session complete "<根 Session ID>" \
  --capture "bench-runs/<run_id>/capture.json" --output @delivery.json
```

delivery.json 是 Driver 自行准备的交付文件，内容为合法 JSON，也可直接传 JSON 字面量。不要覆盖 Runner 的结果文件。无法确认身份、会话或回执时，保留失败信息，由 Runner 查询原会话，禁止代交。详见[迁移约定](references/lifecycle.md)。

## 内部沙箱评测

用户通过产品资源页上传并解压本版 Skill 和可信 Case。打包时从仓库 `apps/evolverun/bench-case/bcn-bench-case/inhouse/` 选取案例，将各案例目录直接放在包内 `bench-cases/` 下。以下命令从沙箱资源根目录执行，使用既有 Bot 身份及群好友关系。运行环境需要 Python 3、PyYAML、bcs-cli 和已配置模型的 OpenClaw CLI。原生 Singlebox 的动态 OpenClaw Profile 要求 `AGENTS.md`、`IDENTITY.md`、`KNOWLEDGE.md`，启动时将它们复制到成员工作区。当前 in-house Case 只需 `case.md` 和 `profiles/bots.json`。评测 Skill 用成员清单绑定角色和入口，未约定 Agent 主动读取 Case 附带的这三个文件，也不会把它们部署到已有 Bot。

```bash
python3 skills/clawbench-bcn/scripts/inhouse.py run \
  --bench-dir bench-cases/task_00_inhouse_connectivity \
  --members '{"manager":"<Manager Bot ID>","worker":"<Worker Bot ID>"}'
```

本例按代码检查（80%）和 LLM Rubric（20%）混合评分。评分器从当前 Session 核对派发、回复和正式交付，独立 OpenClaw Judge 核对交付描述与证据是否一致。结果写入 `bench-runs/<run_id>/result.json`，包含分项、模型依据及总分。模型判分失败时保留代码分项，总分留空。需要 Markdown 报告可在同一条命令追加 `--report`，直接从评分结果渲染。归档重评使用 `evaluate --bench-dir <原 Case 目录> --capture <capture.json>`，同样支持 `--report`。

### 沙箱连通性策略

从沙箱 workspace 执行。将下面的身份占位符替换为真实 Bot ID。A2A 使用当前 CLI 身份发私聊，两个 Bot 应已具备通信权限。对等群使用已有好友建群；Solo 只使用当前沙箱的模型，在临时目录执行 OpenClaw。

```bash
BENCH=skills/clawbench-bcn/scripts/inhouse.py
python3 "$BENCH" run --strategy solo --bench-dir bench-cases/task_01_inhouse_solo_connectivity --report
python3 "$BENCH" run --strategy a2a --bench-dir bench-cases/task_02_inhouse_a2a_connectivity --members '{"sender":"<当前 Bot ID>","receiver":"<好友 Bot ID>"}' --report
python3 "$BENCH" run --strategy peer-to-peer --bench-dir bench-cases/task_03_inhouse_peer_connectivity --members '{"driver":"<Driver Bot ID>","peer":"<同伴 Bot ID>"}' --report
```

Solo 与直接 A2A 使用本轮运行标识构造短回执。对等群 Case 查验群内请求、同伴生成的回执、Driver 的后续引用和 Session 正式交付。沙箱超时表示评测端停止等待，远端任务可能继续运行。归档重评沿用原 Case 与 capture，自动识别策略。

## 本地执行评测

1. 阅读选定评测资产中的 `case.md`。同目录的 `profiles/` 定义被测成员，Solo 可通过 `--profile-dir` 指定单成员配置。执行前检查 Python 评分代码；其执行环境不是安全沙箱。
2. 执行 `python3 scripts/bench.py run --mode local --bench-dir <评测资产目录>`，默认主从。可选 `--strategy solo|manager-worker|peer-to-peer|a2a` 和 `--profile-dir <Profile目录>`。可选参数为 `--model-config <openclaw.json>` 和 `--output-dir <输出目录>`；默认模型文件为 `~/.openclaw/openclaw.json`。详见[本地使用说明](references/local.md)。
3. A2A 直聊使用与群策略相同的基础服务。Runner 只向入口成员发题，所有成员均可通过 bench_consult 自主选择本轮其他成员进行直聊；以根 ChatRun 的最终答复收卷。群模式只检查并复用用户已启动的基础服务；Solo 直接运行隔离 OpenClaw，无需启动 BCS、Backend 或 BAAS。群模式的基础服务缺失时提示显式 setup/start baas backend bcs 并退出，不启动默认 Demo。服务就绪后启动隔离的被测 Agent，一次性提交协作目标，随后归档并清理本次拥有的资源。只向被测群投递 Case 的 Prompt，不投递评分标准。
4. 查看终端打印的运行目录。**即使退出码为 1 或 2，只要已有归档，也需要生成失败报告。** 退出码 3 表示执行已归档、等待你完成评估，不代表整个 Bench 已成功完成。

## 评估与报告

- 阅读 `evaluation-request.json`、`run.json`、`result.json`、`evidence/session.json`、`evidence/group-messages.json`、存在时的 `artifacts/final.md`，以及各成员归档的 JSONL。文件缺失应标记为证据缺口，不得编造结果。
- 长日志分段读取，并说明未覆盖的部分。不能抽样后声称已完整审阅。不要读取或上传运行时模型配置与凭据。
- 按 `prompts/report.md` 生成报告，包含执行结果、代码检查、真实委托与回复、带证据的失败原因、成本及证据缺口。即使超时且没有正式交付，也必须生成报告。
- `automated` 模式：保留代码评分，只补分析报告。`llm_judge` / `hybrid`：仅当 `grading_status=awaiting_evaluation_agent` 时，按 Case 的 `LLM Judge Rubric` 评分；缺失时采用 `Grading Criteria`。评估 JSON 返回 `scores`（各维度 0～1）、`total`（按 Rubric 权重计算的 0～1 总分）、`notes`（证据和扣分依据）。`total` 必填，不自动改成维度平均；hybrid 的代码/模型权重由程序汇总。
- 可选 `usage` 只记录评测方自身用量；`evidence_notes` 说明证据审阅范围。执行失败或跳过评分时不提交 scores/total，只生成分析报告。
- `artifacts/transcript.json` 是原模板消息列表，`artifacts/bcn-evidence.json` 保留群身份、正式终态和原始群消息。成员工具调用来自本次精确 Session 的原始日志，不从工具结果反推。
- 执行以下命令保存评测结果与报告；方括号表示可选参数，不要原样输入：

  ```bash
  python3 scripts/bench.py finalize --run-dir <运行目录> --report <报告.md> [--assessment <评估.json>]
  ```

  该脚本校验评分并保留执行事实。不要直接覆盖执行状态、代码检查结果或被测团队成本。

群模式以 BCS 正式收卷为准：根 Session 已完成、output 非空且无错误。主从由 Manager 调用 bcs_task_complete；对等群由 Driver 使用下述 Bench 入口交卷。Solo 使用本次 OpenClaw 直接运行终态和非空交付，并核对精确会话证据。看似最终答案的回复不等于正式完成；即使已有合理答案，超时仍然是超时，不进行质量评分。不能用 Manager 的转述替代 Worker 的真实回复。
