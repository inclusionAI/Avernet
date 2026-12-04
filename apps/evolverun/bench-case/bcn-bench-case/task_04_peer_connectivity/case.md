---
id: task_04_peer_connectivity
name: 对等群双向通信检查
category: bcn-connectivity
grading_type: automated
timeout_seconds: 180
workspace_files: []
---

## Prompt
入口成员使用 bcs_route 点名另一成员，请它读取本地知识，并以 BCN_PEER_ACK 回复且点名入口成员接下一轮。
入口成员收到真实回复后，以 BCN_PEER_OK 为交付完成本次 Session。
不创建额外 Agent，不代替其他成员回复。

## Expected Behavior
真实发生入口→成员→入口的双向路由，driver 随后完成 Session。

## Grading Criteria
- [ ] 两名成员都实际调用 bcs_route 并收到成功返回。
- [ ] 另一成员发出 BCN_PEER_ACK。
- [ ] 正式交付包含 BCN_PEER_OK。

## Automated Checks

```python
def grade(transcript, workspace_path):
    import json
    from pathlib import Path
    data = json.loads((Path(workspace_path) / 'bcn-evidence.json').read_text())
    if not data['result'].get('group_messages_complete'):
        raise ValueError('Incomplete group evidence')
    run = data['run']
    entry = run['entry_member']
    others = set(run['members']) - {entry}
    def identities(alias):
        return {run['members'][alias], run['member_names'][alias]}
    def routed(sender, receiver):
        for m in data['messages']:
            meta = m.get('metadata') or {}
            if m.get('sender') not in identities(sender) or m.get('role') != 'tool_result':
                continue
            if meta.get('tool_name') != 'bcs_route' or meta.get('is_error') is not False:
                continue
            result = meta.get('result') or {}
            if isinstance(result, str):
                result = json.loads(result)
            if result.get('ok') is not True or result.get('captured') is not True:
                continue
            resolved = result.get('resolved', [])
            if any(x.get('value') in identities(receiver) or x.get('bot_name') in identities(receiver) for x in resolved):
                yield m.get('timestamp', 0)
    route_calls, ack = True, True
    for other in others:
        outward, inward = list(routed(entry, other)), list(routed(other, entry))
        acknowledgements = [m.get('timestamp', 0) for m in data['messages']
                            if m.get('sender') in identities(other) and m.get('role') == 'assistant'
                            and 'BCN_PEER_ACK' in str(m.get('content', ''))]
        route_calls = route_calls and any(a <= b for a in outward for b in inward)
        ack = ack and any(a <= c for a in outward for c in acknowledgements)
    final = (Path(workspace_path) / 'final.md').read_text()
    return {'roundtrip': float(route_calls and ack), 'delivery': float('BCN_PEER_OK' in final)}
```
