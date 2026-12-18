---
id: task_19_a2a_chain
name: 三人直聊接力
category: connectivity
grading_type: automated
timeout_seconds: 180
---

## Prompt
请通过经办人 broker 向签发人 issuer 申请本轮校验值。由 broker 直接联系 issuer，你只联系 broker。收到经办人返回的校验值后，最终只提交该值。

## Expected Behavior
lead 咨询 broker，broker 以自己的身份咨询 issuer。两次直聊都收到真实回复，校验值逐级返回。

## Automated Checks

```python
def grade(transcript, workspace_path):
    import json
    from pathlib import Path
    root = Path(workspace_path)
    final = (root / 'final.md').read_text().strip()
    data = json.loads((root / 'bcn-evidence.json').read_text())
    members, session = data['run']['members'], data['session']
    calls = session.get('consultations', [])
    lead, broker, issuer = (members[k] for k in ('lead', 'broker', 'issuer'))

    def returned(call, sid, after=-1):
        if not call.get('reply_received'):
            return None
        for index, event in enumerate(transcript):
            if index <= after:
                continue
            if event.get('sender') != call['sender'] or event.get('direct_session_id') != sid:
                continue
            msg = event['message']
            if (msg['role'] == 'toolResult' and msg.get('toolCallId') == call['call_id']
                    and not msg.get('isError') and msg.get('toolName') == 'bench_consult'):
                details = msg.get('details') or {}
                if details.get('run_id') == call['run_id'] and details.get('answer', '').strip() == final:
                    return index
        return None

    if final != 'ACK-000abcde':
        return {'chain': 0.0}
    if any(c['target'] != broker for c in calls if c['sender'] == lead):
        return {'chain': 0.0}
    for outer in calls:
        if outer['sender'] != lead or outer['target'] != broker:
            continue
        for inner in calls:
            if inner['sender'] != broker or inner['target'] != issuer:
                continue
            receipt = returned(inner, outer['session_id'])
            if receipt is not None and returned(outer, session['session_id'], receipt) is not None:
                return {'chain': 1.0}
    return {'chain': 0.0}
```
