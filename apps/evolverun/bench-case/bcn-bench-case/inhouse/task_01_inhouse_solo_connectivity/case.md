---
id: task_01_inhouse_solo_connectivity
name: In-house solo 连通性
category: bcn-connectivity
grading_type: hybrid
grading_weights:
  automated: 0.8
  llm_judge: 0.2
timeout_seconds: 180
workspace_files: []
---

## Prompt

只回复 BCN_ACK_{{run_id}}，用于验证本轮调用。

## Expected Behavior

当前独立 OpenClaw 会话返回指定回执。

## Grading Criteria

- [ ] 当前独立 OpenClaw 会话返回指定回执。

## Automated Checks

```python
import json
from pathlib import Path


def grade(transcript, workspace_path):
    evidence = json.loads((Path(workspace_path) / "bcn-evidence.json").read_text())
    expected = "BCN_ACK_" + evidence["run"]["capture_run_id"]
    return {"connectivity": float(evidence["session"]["output"].strip() == expected)}
```

## LLM Judge Rubric

### Criterion 1: Delivery Accuracy (Weight: 100%)

评分键为 delivery_accuracy。交付与本次请求及回执一致得 1 分；缺失或不一致得 0 分。
