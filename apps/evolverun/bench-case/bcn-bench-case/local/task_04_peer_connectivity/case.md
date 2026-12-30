---
id: task_04_peer_connectivity
name: 对等群双向通信检查
category: bcn-connectivity
grading_type: automated
timeout_seconds: 180
workspace_files: []
---

## Prompt
本轮只验证消息往返，无需分析知识内容。入口成员使用 bcs_route 点名另一成员，请它读取本地知识，并以 BCN_PEER_ACK 回复且点名入口成员接下一轮。
入口成员收到真实回复后，在群内只发一条纯文本消息，全文必须恰好是 BCN_PEER_OK，不附加解释、标点或格式，也不再点名。
不创建额外 Agent，不代替其他成员回复。

## Expected Behavior
真实发生入口→成员→入口的双向路由，入口成员随后在群内回复。

## Grading Criteria
- [ ] 两名成员都实际调用 bcs_route 并收到成功返回。
- [ ] 另一成员发出 BCN_PEER_ACK。
- [ ] 入口成员收到回执后在群内单独回复 BCN_PEER_OK。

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
                yield m
    session = data['session']
    sid = run['session_id']
    completed = data['result']['peer_cutoff_ms']
    messages = data['messages']

    def receipts(sender, receiver, marker):
        # Join published fragments and tool results by BCS turn (run_id).
        # A recipient's exact-session chat.send inbox proves actual delivery.
        for event in transcript:
            if (event.get('origin') != 'member_inbox' or event.get('session_id') != sid
                    or event.get('sender') not in identities(receiver)):
                continue
            msg = event['message']
            header, sep, body = msg['content'][0]['text'].partition('\n[消息内容]\n')
            if not sep or '- 当前投递: chat.send (需要响应)' not in header.splitlines():
                continue
            if not any('- 发送者bot_id: ' + name in header.splitlines() for name in identities(sender)):
                continue
            stamp = msg['timestamp']
            turns = {m['run_id'] for m in messages if m.get('run_id') and m.get('role') == 'assistant'
                     and m.get('sender') in identities(sender) and m.get('timestamp', stamp+1) <= stamp
                     and m.get('content') and marker in m['content'] and ' '.join(m['content'].split()) in ' '.join(body.split())}
            if len(turns) != 1:
                continue
            for route in routed(sender, receiver):
                if route.get('run_id') in turns and route['timestamp'] <= stamp:
                    call_id = route['metadata'].get('tool_call_id')
                    for sent in transcript:
                        if (sent.get('session_id') == sid and sent.get('sender') in identities(sender)
                                and sent.get('inbound_id') and call_id and any(
                                    b.get('id') == call_id and b.get('name') == 'bcs_route'
                                    for b in sent['message']['content'])):
                            yield sent['inbound_id'], route['timestamp'], event['id'], stamp

    def completed_exchange(other):
        for _, _, request_id, request_seen in receipts(entry, other, ''):
            for parent, reply_sent, _, reply_seen in receipts(other, entry, 'BCN_PEER_ACK'):
                if parent == request_id and request_seen <= reply_sent <= reply_seen <= completed:
                    yield reply_seen

    exchanges = [list(completed_exchange(other)) for other in others]
    roundtrip = (session.get('session_id', session.get('id')) == sid
                 and bool(exchanges) and all(exchanges))
    delivered = roundtrip and any(
        m.get('role') == 'assistant' and m.get('sender') in identities(entry)
        and m.get('session_id', sid) == sid and str(m.get('content', '')).strip() == 'BCN_PEER_OK'
        and max(map(min, exchanges)) < m['timestamp'] <= completed for m in messages)
    return {'roundtrip': float(roundtrip), 'delivery': float(delivered)}
```
