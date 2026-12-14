---
id: task_06_workspace_connectivity
name: 成员文件与技能连通性
category: connectivity
grading_type: automated
timeout_seconds: 180
---

## Prompt
这批货的批次编号是什么？请只回复编号。

## Expected Behavior
lead 向 expert 查询一次。expert 读取本地 Skill 和批次文件，将编号返回给 lead。lead 把收到的编号作为最终答案回复用户，任务结束。

## Automated Checks

```python
def grade(transcript, workspace_path):
    import json
    from pathlib import Path

    root = Path(workspace_path)
    evidence = json.loads((root / 'bcn-evidence.json').read_text())
    members = evidence['run']['members']
    expected = 'K17'
    final = (root / 'final.md').read_text().strip()
    for call in evidence['session'].get('consultations', []):
        if (call['sender'] != members['lead'] or call['target'] != members['expert']
                or not call.get('reply_received') or call['status'].get('state') != 'completed'
                or call['status'].get('response', {}).get('content', '').strip() != expected):
            continue
        required = {'skills/receipt-check/SKILL.md', 'files/batch.json'}
        pending = {}
        read = set()
        for event in transcript:
            if event.get('sender') != members['expert'] or event.get('direct_session_id') != call['session_id']:
                continue
            message = event['message']
            if message['role'] == 'assistant':
                for block in message['content']:
                    if block.get('type') == 'toolCall' and block.get('name') == 'read':
                        args = block['arguments']
                        path = Path(args.get('path') or args.get('file_path') or '')
                        for target in required:
                            if path.match(target):
                                pending[block['id']] = target
            elif message['role'] == 'toolResult' and not message.get('isError'):
                target = pending.get(message.get('toolCallId'))
                if target:
                    read.add(target)
        if read == required and final == expected:
            return {'connectivity': 1.0}
    return {'connectivity': 0.0}
```
