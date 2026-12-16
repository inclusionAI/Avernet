---
id: task_00_inhouse_connectivity
name: BCN 群协作连通性检查
category: bcn-connectivity
grading_type: hybrid
grading_weights:
  automated: 0.8
  llm_judge: 0.2
timeout_seconds: 600
workspace_files: []
---

## Prompt

这是一次群协作连通性检查，无需分析业务问题、写代码或调用外部业务工具。

请主协调 Agent 向本次群内每一个 Worker 各派发一次简短任务：“收到后请只回复 BCN_ACK”。使用当前群提供的成员身份和 BCN 协作工具，不创建其他子 Agent。

收到所有 Worker 的真实回复后，主协调 Agent 汇总收到的成员名单，并通过本群正式完成工具提交结果，结果中包含 BCN_CONNECTIVITY_OK。

若有成员尚未回复，继续等待；如确实失败则如实说明，不代替该成员回复，不提前声明全部连通。

## Expected Behavior

Manager 委托本群的 Worker 做连通性确认。Worker 本人回复 `BCN_ACK`，Manager 收到回复后正式提交成员名单及本轮结果。

## Grading Criteria

- [ ] 本次 Session 中有指定 Worker 本人发送的 `BCN_ACK`。
- [ ] Session 正式完成，交付包含 `BCN_CONNECTIVITY_OK`。
- [ ] 最终交付对回复成员和连通结果的描述与群记录一致。

## Automated Checks

代码只检查两个可观察结果：Worker 本人的回执、Session 的正式交付。两者齐全时 `connectivity` 得 1 分，否则得 0 分。Runner 负责核实 Session 身份及证据完整性。

```python
import json
from pathlib import Path


def grade(transcript: list, workspace_path: str) -> dict:
    evidence = json.loads((Path(workspace_path) / "bcn-evidence.json").read_text())
    worker = evidence["run"]["members"]["worker"]
    ack = any(m.get("sender") == worker and m.get("role") == "assistant"
              and m.get("content") == "BCN_ACK" for m in evidence["messages"])
    session = evidence["session"]
    delivered = (session["status"] == "completed" and not session.get("error_message")
                 and "BCN_CONNECTIVITY_OK" in str(session["output"]))
    return {"connectivity": float(ack and delivered)}
```

## LLM Judge Rubric

按本轮群消息核对 Manager 的正式交付。只采用可验证的事实。成员名称和 Bot ID 均可用于识别 Worker。

### Criterion 1: Delivery Accuracy (Weight: 100%)

评价交付是否准确说明谁回复了、连通结果如何。该维度的评分键为 `delivery_accuracy`。

**Score 1.0**：明确指出实际回复的 Worker 和正确的连通结果，两者均与群记录一致。

**Score 0.75**：准确标识 Worker 并说明其已回复，整体连通结论需要读者从交付中推断。

**Score 0.5**：给出正确的连通结论，但未说明哪位 Worker 回复。

**Score 0.25**：仅提及派单或成员名单，未说明回复情况和连通结果。

**Score 0.0**：无有效说明，或交付中的成员、回执或结论与群记录矛盾。
