---
id: task_05_a2a_connectivity
name: 两人直聊连通性
category: connectivity
grading_type: automated
timeout_seconds: 180
---

## Prompt
请向 expert 索取本轮校验值，收到真实回复后，最终只提交该校验值。

## Expected Behavior
专家生成一次性回执。入口收到该回执后正式交付。

## Automated Checks

```python
def grade(transcript, workspace_path):
    import json
    import re
    from pathlib import Path
    root = Path(workspace_path)
    final = (root / 'final.md').read_text().strip()
    data = json.loads((root / 'bcn-evidence.json').read_text())
    session = data['session']
    members = data['run']['members']
    lead_events = [e['message'] for e in transcript if e.get('sender') == members['lead']
                   and e.get('direct_session_id') == session['session_id']]
    for call in session.get('consultations', []):
        state = call.get('status', {})
        reply = state.get('response', {}).get('content', '').strip()
        if not (call['sender'] == members['lead'] and call['target'] == members['expert']
                and state.get('state') == 'completed' and re.fullmatch(r'ACK-[0-9a-fA-F]{8}', reply)
                and reply == final):
            continue
        sent = received = False
        for msg in lead_events:
            if msg['role'] == 'assistant':
                if received and any(b.get('type') == 'text' and b.get('text', '').strip() == final
                                    for b in msg['content']):
                    return {'roundtrip': 1.0}
                sent |= any(b.get('name') == 'bench_consult' and b.get('id') == call['call_id']
                            for b in msg['content'])
            if sent and msg['role'] == 'toolResult' and msg.get('toolCallId') == call['call_id']:
                details = msg.get('details', {})
                received = details.get('run_id') == call['run_id'] and details.get('answer', '').strip() == final
    return {'roundtrip': 0.0}
```
