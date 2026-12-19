---
id: task_03_inhouse_peer_connectivity
name: In-house peer 连通性
category: bcn-connectivity
grading_type: hybrid
grading_weights:
  automated: 0.8
  llm_judge: 0.2
timeout_seconds: 600
workspace_files: []
---

## Prompt

1. Driver 点名 Peer，发送 BCN_PING。
2. Peer 独立生成八位字母数字串，拼成 BCN_ACK_<八位串>，点名回复 Driver。
3. Driver 在群内原样复述收到的回执，将同一回执提交为当前 Session 的最终输出，并结束该 Session。

## Expected Behavior

同一群会话先出现 Driver 请求，再出现同伴生成的回执，最后 Driver 引用该回执并正式交付。

## Grading Criteria

- [ ] 同一群会话先出现 Driver 请求，再出现同伴生成的回执，最后 Driver 引用该回执并正式交付。

## Automated Checks

```python
import json
import re
from pathlib import Path


def grade(transcript, workspace_path):
    data = json.loads((Path(workspace_path) / "bcn-evidence.json").read_text())
    members = data["run"]["members"]
    rows = data["messages"]
    final = str(data["session"].get("output", ""))
    completed = data["session"].get("completed_at") or 0
    requests = [m for m in rows if m.get("sender") == members["driver"]
                and m.get("role") == "assistant" and "BCN_PING" in str(m.get("content"))]
    for reply in rows:
        if reply.get("sender") != members["peer"] or reply.get("role") != "assistant":
            continue
        ack = re.search(r"\bBCN_ACK_[A-Za-z0-9]{8}\b", str(reply.get("content")))
        stamp = reply.get("timestamp") or 0
        if not ack or not any(0 < m.get("timestamp", 0) < stamp for m in requests):
            continue
        if any(m.get("role") == "assistant" and m.get("sender") != members["peer"]
               and m.get("timestamp", 0) <= stamp and ack[0] in str(m.get("content")) for m in rows):
            continue
        echoed = any(m.get("sender") == members["driver"] and m.get("role") == "assistant"
                     and stamp < m.get("timestamp", 0) <= completed
                     and ack[0] in str(m.get("content")) for m in rows)
        if ack[0] in final and completed > stamp and echoed:
            return {"connectivity": 1.0}
    return {"connectivity": 0.0}
```

## LLM Judge Rubric

### Criterion 1: Delivery Accuracy (Weight: 100%)

评分键为 delivery_accuracy。同伴首先给出具体回执，Driver 随后引用且正式交付同一回执得 1 分。Driver 预先给出回执、缺少同伴回复或交付不一致得 0 分。
