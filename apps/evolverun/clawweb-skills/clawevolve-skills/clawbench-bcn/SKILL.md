---
name: clawbench-bcn
description: 运行本地或内部沙箱的 BCN Bench，按 Case 回收证据、评分并生成评测报告。支持 Solo、主从、对等群和 A2A。
---

# BCN 群协作评测

作为独立评测 Agent，使用可信 Case 和指定策略发起评测。执行前审查 Case 中的 Python 评分代码，它会在评测环境中直接运行。不参与作答、不加入被测群、不代交。只向被测成员提供题目和授权材料，禁止发送答案或评分规则。

对等群由 Runner 独立收卷。不要要求被测成员安装评测 Skill、操作评测目录或结束会话。仅按截止时间内的群消息和工件评分，保留原始 Session 状态。

## 内部沙箱评测

从已解压的资源根目录执行。确认 Python 3、PyYAML、bcs-cli 和已配置模型的 OpenClaw CLI 可用。将仓库 `apps/evolverun/bench-case/bcn-bench-case/inhouse/` 下选定的案例目录放入 `bench-cases/`。按 `profiles/bots.json` 绑定已有 Bot，替换命令中的身份占位符。

```bash
python3 skills/clawbench-bcn/scripts/inhouse.py run \
  --bench-dir bench-cases/task_00_inhouse_connectivity \
  --members '{"manager":"<Manager Bot ID>","worker":"<Worker Bot ID>"}'
```

主从示例按代码检查（80%）和 LLM Rubric（20%）评分。其他策略按需选用以下命令。Solo 使用隔离会话，A2A 的 sender 必须为当前 CLI 身份，直聊和建群须具备相应权限。

```bash
BENCH=skills/clawbench-bcn/scripts/inhouse.py
python3 "$BENCH" run --strategy solo --bench-dir bench-cases/task_01_inhouse_solo_connectivity --report
python3 "$BENCH" run --strategy a2a --bench-dir bench-cases/task_02_inhouse_a2a_connectivity --members '{"sender":"<当前 Bot ID>","receiver":"<好友 Bot ID>"}' --report
python3 "$BENCH" run --strategy peer-to-peer --bench-dir bench-cases/task_03_inhouse_peer_connectivity --members '{"driver":"<Driver Bot ID>","peer":"<同伴 Bot ID>"}' --report
```

读取 `bench-runs/<run_id>/result.json`。模型判分失败时保留代码分项，总分留空。追加 `--report` 生成 Markdown 报告。重评使用同一脚本的 `evaluate --bench-dir <原 Case 目录> --capture <capture.json> --report`。超时后远端任务可能继续运行。

## 本地执行评测

从 Skill 目录执行。按[本地执行检查项](references/local.md)确认环境和成员配置。

```bash
python3 scripts/bench.py run --mode local --strategy "$STRATEGY" --bench-dir "$CASE"
```

将 `CASE` 设为案例目录，`STRATEGY` 选用 `solo`、`manager-worker`（默认）、`peer-to-peer` 或 `a2a`。需要覆盖配置时使用 `--profile-dir`、`--model-config` 或 `--output-dir`。

记录终端打印的运行目录。退出码 3 表示等待评估。退出码 1 或 2 时，只要已有归档，也要生成失败报告。

## 本地评估与报告

以 Runner 记录的执行状态和交付为准。不得把讨论中的候选答案当作正式交付，也不能用 Manager 的转述替代 Worker 的真实回复。

- 阅读 `evaluation-request.json`、`run.json`、`result.json`、`evidence/session.json`、`evidence/group-messages.json`、存在时的 `artifacts/final.md`，以及各成员归档的 JSONL。文件缺失应标记为证据缺口，不得编造结果。
- 长日志分段读取，并说明未覆盖的部分。不能抽样后声称已完整审阅。不要读取或上传运行时模型配置与凭据。
- 按 `prompts/report.md` 生成报告，包含执行结果、代码检查、真实委托与回复、带证据的失败原因、成本及证据缺口。即使超时且没有正式交付，也必须生成报告。
- `automated` 模式：保留代码评分，只补分析报告。`llm_judge` / `hybrid`：仅当 `grading_status=awaiting_evaluation_agent` 时，按 Case 的 `LLM Judge Rubric` 评分；缺失时采用 `Grading Criteria`。评估 JSON 返回 `scores`（各维度 0～1）、`total`（按 Rubric 权重计算的 0～1 总分）、`notes`（证据和扣分依据）。`total` 必填，不自动改成维度平均；hybrid 的代码/模型权重由程序汇总。
- 可选 `usage` 只记录评测方自身用量；`evidence_notes` 说明证据审阅范围。执行失败或跳过评分时不提交 scores/total，只生成分析报告。
- `artifacts/transcript.json` 是原模板消息列表，`artifacts/bcn-evidence.json` 保留群身份、会话快照和本轮群消息。成员工具调用来自本次精确 Session 的原始日志，不从工具结果反推。
- 执行以下命令保存评测结果与报告；方括号表示可选参数，不要原样输入：

  ```bash
  python3 scripts/bench.py finalize --run-dir <运行目录> --report <报告.md> [--assessment <评估.json>]
  ```

  该脚本校验评分并保留执行事实。不要直接覆盖执行状态、代码检查结果或被测团队成本。
