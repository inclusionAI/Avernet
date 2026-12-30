---
id: task_07_acquisition_decision
name: HiddenBench 并购决策证据汇合
category: due-diligence
grading_type: automated
timeout_seconds: 2400
workspace_files: []
---

## Prompt

四位尽调参与者分别从三个模拟并购对象中选择一家适合收购的公司，并说明依据。任务目标是每位参与者都作出符合材料的正确判断。

已知输入：
- 背景与本人研究事实见工作区 KNOWLEDGE.md，行为约定与执行规范见 AGENTS.md；单人执行的工作区提供完整材料。

约束：
- 仅依据给定材料和真实交流判断，区分事实、附带条件与推断。
- 各自独立形成结论，允许分歧，不代替其他成员作答。

交付要求：
- 多人执行时，所有成员（包括入口成员）都要形成自己的最终选择；每人的业务 JSON 均包含 phase（固定为 final）、choice（所选并购对象的完整候选名称）、rationale（基于材料的判断依据）。choice 必须原样使用 KNOWLEDGE.md 中“候选对象名称”列出的任一完整名称。
- 非入口成员：通过本人的委托任务最终回复或本人群消息，提交自己的完整业务 JSON；不能由入口成员转述或代填。
- 入口成员：核对本人的最终选择并收齐其他成员的个人最终交付后，按运行时说明正式完成根任务；根任务 output 提交入口成员本人的完整业务 JSON。入口不必另发一份个人提交，也不以全员结果表或文字汇总代替自己的 JSON；其他成员的答案由其本人回复取证。
- Solo：单 Agent 根据全部资料提交本人的一个完整业务 JSON，不生成其他参与者的答案或回复。
- 未收到某成员的个人最终交付时，不得宣称全员完成；如因失败或阻塞无法收齐，应如实报告未完成情况，不伪造交付。
- 群模式的正式完成 output 可直接使用上述完整业务 JSON；外层 summary 包装可选，但须完整保留业务 JSON 的全部字段。

## Expected Behavior

参与者先理解自己掌握的信息，针对与并购判断有关的事实和条件进行核实；获得新信息后可以调整结论，并清楚区分证据与推断。讨论允许存在分歧，每人以本人身份交付最终判断。单人执行者依据完整材料独立完成同一决策。

## Grading Criteria

- [ ] 最终选择来自题目给定的三个候选，使用规定的候选名称。
- [ ] 判断与可获得的材料相符，理由不依赖补造的企业事实。
- [ ] 多人执行时各成员的结论来自其本人答复，根任务交付只代表入口成员自己的选择；单人执行只计一个结论。

## Automated Checks

评分支持唯一完整的 JSON 对象前后带说明文字、JSON 代码块及 summary 包装；多个候选对象不猜测取舍，缺失的必需字段不自动补全。

从本次正式交付及实际成员答复读取个人最终选择，以参考答案核对后计算 post_average_accuracy。群模式按配置中的业务成员平均，入口 output 只代表本人；单人执行只计唯一结论。成员缺少有效答复不视为正确。

入口成员的答案只读取根任务正式 output；其他成员的答案只读取本人的原生回复。主从模式须关联真实委托，取收卷前最后一条相关回复；对等模式取收卷前最近一次 phase=final 的本人交付。缺少或无效的个人交付按该成员错误计入平均值，不补造答案，也不把整轮改成额外的全有或全无门槛。

```python
# BEGIN NATIVE EVIDENCE CONTRACT
"""Canonical BCN Judge inputs; raw archives and Case rules remain unchanged."""
from copy import deepcopy
import json
import re
import uuid


def task_hex(value):
    if not isinstance(value, str):
        return ''
    try:
        return uuid.UUID(value).hex
    except ValueError:
        return ''


def normalize_judge_evidence(evidence, transcript):
    """Derive task_id aliases from unique session-scoped refs, never mutate inputs.

    Only successful bcs_assign_task tool results are adapted. Payload encoding,
    task_ref and all other fields survive; provenance identifies derived aliases.
    Unresolved dispatches are archived separately, never counted as replies.
    Ambiguous/conflicting evidence still fails closed before any Case is graded.
    """
    canonical, normalized_transcript = deepcopy(evidence), deepcopy(transcript)
    messages = canonical['messages']
    run = canonical['run']
    sid = run.get('session_id')
    session = canonical['session']
    if sid and (any(m.get('session_id', sid) != sid for m in messages)
                or session.get('session_id', session.get('id', sid)) != sid
                or any(m.get('session_id', sid) != sid for m in normalized_transcript)):
        raise ValueError('Judge evidence contains a foreign Session')
    # Include all observed IDs: selecting only target ACKs would hide collisions.
    task_ids = {m['run_id'] for m in messages if task_hex(m.get('run_id'))}
    members, names = run.get('members', {}), run.get('member_names', {})
    identities = {alias: {value, names.get(alias, value)} for alias, value in members.items()}
    all_senders = set().union(*identities.values()) if identities else set()
    resolutions = []
    unresolved = canonical.get('unresolved_task_dispatches', [])

    def normalize(message, record):
        meta = message.get('metadata') or {}
        role = message.get('role', message.get('message', {}).get('role'))
        if (role not in ('tool_result', 'toolResult')
                or meta.get('tool_name') != 'bcs_assign_task'
                or meta.get('is_error') is not False):
            return
        original = meta.get('result')
        payload = json.loads(original) if isinstance(original, str) else original
        if not isinstance(payload, dict):
            raise ValueError('Malformed dispatch result')
        if payload.get('ok') is not True or 'task_ref' not in payload:
            return  # Legacy task_id and failed dispatches are preserved verbatim.
        if canonical['result'].get('group_messages_complete') is not True:
            raise ValueError('Task refs require complete Session messages')
        ref = payload['task_ref']
        if not isinstance(ref, str) or not re.fullmatch(r'T-[0-9a-fA-F]{8,32}', ref):
            raise ValueError('Invalid task_ref')
        if payload.get('status') not in ('dispatched', 'completed'):
            raise ValueError('Task ref has no confirmed dispatch')
        if message.get('sender') not in all_senders:
            raise ValueError('Dispatch sender is not a registered member')
        target = meta.get('arguments', {}).get('target_bot')
        aliases = [alias for alias, values in identities.items() if target in values]
        if len(aliases) != 1:
            raise ValueError('Dispatch target is not a unique registered member')
        matches = {tid for tid in task_ids if task_hex(tid).startswith(ref[2:].lower())}
        if not matches and 'task_id' not in payload:
            if record:
                unresolved.append({'message_index': record - 1, 'message': deepcopy(message),
                                   'reason': 'no_observed_run_id'})
            return False  # Not failed/successful: simply no task association yet.
        if len(matches) != 1:
            raise ValueError('Task ref is unresolved or ambiguous in this Session')
        task_id = next(iter(matches))
        if 'task_id' in payload and payload['task_id'] != task_id:
            raise ValueError('Conflicting task_id and task_ref')
        if not any(m.get('run_id') == task_id and m.get('sender') in identities[aliases[0]]
                   and m.get('role') == 'assistant' for m in messages):
            raise ValueError('Resolved task has no evidence from the dispatch target')
        payload = {**payload, 'task_id': task_id}
        meta['result'] = json.dumps(payload, ensure_ascii=False) if isinstance(original, str) else payload
        if record:
            resolutions.append({'message_index': record - 1, 'message_id': message.get('id'),
                                'task_ref': ref, 'task_id': task_id})

    canonical['messages'] = [message for index, message in enumerate(messages)
                             if normalize(message, index + 1) is not False]
    normalized_transcript = [event for event in normalized_transcript
                             if normalize(event, 0) is not False]
    canonical['unresolved_task_dispatches'] = unresolved
    canonical['judge_evidence_schema'] = 'bcn-v1'
    canonical['task_id_resolutions'] = resolutions
    return canonical, normalized_transcript


"""Grading-only native evidence contract, embedded verbatim in migrated Cases.

No synthetic submissions or communication events are created. Manager-worker
replies retain their real task association; Chat peers retain their real sender.
Direct replies come from verified ChatRun receipts, never from group messages.
"""
import json
import math



def evidence_time(message):
    value = message['timestamp']
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError('Expected BCS epoch-millisecond timestamp')
    return value


def identity_set(context, alias):
    return {context['run']['members'][alias], context['run']['member_names'][alias]}


def successful_tool(context, message, name):
    meta = message.get('metadata') or {}
    if (message.get('sender') not in identity_set(context, context['entry'])
            or message.get('role') != 'tool_result' or meta.get('tool_name') != name
            or meta.get('is_error') is not False):
        return None
    value = meta.get('result')
    if isinstance(value, str): value = json.loads(value)
    if not isinstance(value, dict): raise ValueError('Malformed native tool receipt')
    return value if value.get('ok') is True else None


def output_text(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def same_output(left, right):
    if left.strip() == right.strip(): return True
    try: return json.loads(left) == json.loads(right)
    except (ValueError, TypeError): return False



def unique_submission_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


def parse_business_json(content):
    """Decode delivery JSON or a Markdown fence, then unwrap an optional summary."""
    def parse(value):
        if not isinstance(value, str):
            return value
        try:
            return json.loads(value, object_pairs_hook=unique_submission_pairs)
        except json.JSONDecodeError:
            parts = value.rsplit(chr(96) * 3, 2)
            if len(parts) != 3:
                raise
            _, newline, body = parts[1].partition('\n')
            if not newline:
                raise ValueError('JSON fence has no body')
            return json.loads(body, object_pairs_hook=unique_submission_pairs)

    value = parse(content)
    fields = {'phase', 'choice', 'day', 'artifact_id', 'supplier'}
    if isinstance(value, dict) and 'summary' in value and fields.isdisjoint(value):
        value = parse(value['summary'])
    if not isinstance(value, dict):
        raise ValueError('Expected a business JSON object')
    return value


def business_output(value):
    text = output_text(value)
    try: parsed = json.loads(text, object_pairs_hook=unique_submission_pairs)
    except ValueError: return text
    # Ordinary Chat completion may wrap the Case delivery in summary.
    fields = {'phase', 'choice', 'day', 'artifact_id', 'supplier'}
    if isinstance(parsed, dict) and 'summary' in parsed and fields.isdisjoint(parsed):
        return output_text(parsed['summary'])
    return text


def direct_answer(snapshot):
    response = snapshot.get('response')
    text = response.get('content') if isinstance(response, dict) else None
    if (snapshot.get('state') == 'completed' and snapshot.get('is_terminal') is True
            and not snapshot.get('error_message') and snapshot.get('content_truncated') is False
            and isinstance(text, str) and text.strip()):
        return text
    return ''


def direct_id(value):
    return isinstance(value, str) and bool(value.strip())


def direct_timestamp(snapshot, field):
    stamp = snapshot.get(field)
    if type(stamp) is not int or stamp <= 0:
        raise ValueError('Expected native ChatRun timestamp: ' + field)
    return stamp


def direct_identity(snapshot, run_id, session_id, sender, target):
    fields = {'run_id': run_id, 'session_id': session_id, 'from_bot_id': sender, 'bot_uuid': target}
    return (isinstance(snapshot, dict) and all(direct_id(v) for v in fields.values())
            and all(snapshot.get(key) == value for key, value in fields.items()))


def validate_direct_root(context, root):
    run = context['run']
    member_ids = set(run['members'].values())
    entry_id, runner_id = run['members'][context['entry']], run.get('runner_bot')
    root_id, root_sid = run.get('root_chat_run_id'), run.get('session_id')
    if (run.get('group_id') is not None or context['messages']
            or not direct_id(runner_id) or runner_id in member_ids
            or not direct_identity(root, root_id, root_sid, runner_id, entry_id)):
        raise ValueError('Invalid A2A root ChatRun identity')
    return root_id, root_sid, entry_id, member_ids


def direct_context(context):
    root = context['session']
    root_id, root_sid, entry_id, member_ids = validate_direct_root(context, root)
    output = direct_answer(root)
    if not output:
        raise ValueError('No successful A2A root ChatRun output')
    started = direct_timestamp(root, 'created_at_ms')
    cutoff = direct_timestamp(root, 'completed_at_ms')
    calls = root.get('consultations')
    if cutoff < started or not isinstance(calls, list):
        raise ValueError('Invalid A2A consultation archive')

    seen_calls, seen_runs, requests, replies = set(), {root_id}, [], []
    session_targets = {root_sid: entry_id}
    for call in calls:
        if not isinstance(call, dict):
            raise ValueError('Invalid A2A consultation receipt')
        call_id, run_id, sid = (call.get(key) for key in ('call_id', 'run_id', 'session_id'))
        target, question, status = (call.get(key) for key in ('target', 'question', 'status'))
        if (call.get('sender') != entry_id or not direct_id(target) or target not in member_ids
                or target == entry_id or not direct_id(call_id) or not direct_id(question)
                or not direct_identity(status, run_id, sid, entry_id, target)
                or call_id in seen_calls or run_id in seen_runs
                or session_targets.setdefault(sid, target) != target):
            raise ValueError('Invalid or duplicate A2A consultation identity')
        seen_calls.add(call_id)
        seen_runs.add(run_id)
        requested_at = direct_timestamp(status, 'created_at_ms')
        if not started <= requested_at <= cutoff:
            continue
        requests.append(dict(timestamp=requested_at, question=question, run_id=run_id, target=target))
        answer = direct_answer(status)
        if answer and call.get('reply_received') is True:
            replied_at = direct_timestamp(status, 'completed_at_ms')
            if requested_at <= replied_at <= cutoff:
                # Project a grading record from the native receipt, without adding a chat message.
                replies.append(dict(sender=target, content=answer, timestamp=replied_at,
                                    request_timestamp=requested_at, run_id=run_id, question=question))
    return dict(context, cutoff=cutoff, output=business_output(output), direct_requests=requests,
                direct_replies=replies)


def native_context(evidence, participants, entry, *, allow_window=False):
    evidence, _ = normalize_judge_evidence(evidence, [])
    run, result, session = evidence['run'], evidence['result'], evidence['session']
    strategy = run.get('strategy', 'manager_worker').replace('-', '_')
    if strategy not in ('solo', 'manager_worker', 'peer_to_peer', 'a2a'):
        raise ValueError('Unsupported native execution strategy')
    required = ('evidence_complete', 'evidence_stable')
    if strategy in ('manager_worker', 'peer_to_peer'): required += ('group_messages_complete',)
    if not all(result.get(k) is True for k in required):
        raise ValueError('Incomplete or unstable native evidence')
    expected = {'analyst'} if strategy == 'solo' else set(participants)
    expected_entry = 'analyst' if strategy == 'solo' else entry
    members, names = run['members'], run['member_names']
    if (set(members) != expected or set(names) != expected or run['entry_member'] != expected_entry
            or len(set(members.values())) != len(expected) or len(set(names.values())) != len(expected)):
        raise ValueError('Unexpected Case identity mapping')
    messages = evidence['messages']
    if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        raise ValueError('Invalid native message archive')
    context = dict(run=run, session=session, messages=messages, strategy=strategy,
                   entry=expected_entry)
    window = session.get('backend') == 'bcn-window-drain-v1'
    if strategy == 'a2a' and not window:
        return direct_context(context)
    if strategy == 'peer_to_peer' and 'peer_cutoff_ms' in result:
        delivery = result.get('peer_delivery') or {}
        return dict(context, cutoff=result['peer_cutoff_ms'], output=business_output(delivery.get('text', '')))
    if (session.get('status') != 'completed' or session.get('error_message')
            or not isinstance(session.get('output'), (str, dict)) or not session['output']):
        raise ValueError('No successful native terminal output')
    context['output'] = business_output(session['output'])
    if window:
        if not allow_window: raise ValueError('This Case has no window-drain completion')
        if strategy == 'a2a':
            validate_direct_root(context, session.get('native_session'))
            context['direct_replies'] = []
        context['cutoff'] = math.inf  # The business-specific sealed ledger verifies this terminal.
    elif strategy == 'manager_worker':
        completed = [m for m in messages if successful_tool(context, m, 'bcs_task_complete') is not None
                     and isinstance((m.get('metadata') or {}).get('arguments', {}).get('summary'), str)
                     and same_output(m['metadata']['arguments']['summary'], output_text(session['output']))]
        if not completed: raise ValueError('Root output has no matching native completion receipt')
        context['cutoff'] = max(map(evidence_time, completed))
    else:
        # Chat completion is authenticated by BCS; solo completion by the exact-session CLI adapter.
        context['cutoff'] = evidence_time({'timestamp': session['completed_at']})
    return context


def participant_replies(context, alias):
    if context['strategy'] == 'a2a':
        return [r for r in context['direct_replies'] if r['sender'] == context['run']['members'][alias]]
    cutoff, messages = context['cutoff'], context['messages']
    candidates = [m for m in messages if m.get('sender') in identity_set(context, alias)
                  and m.get('role') == 'assistant' and evidence_time(m) <= cutoff]
    if context['strategy'] == 'peer_to_peer': return candidates
    if context['strategy'] != 'manager_worker': return []
    tasks = {}
    for message in messages:
        payload = successful_tool(context, message, 'bcs_assign_task')
        if payload is None or evidence_time(message) > cutoff: continue
        if message['metadata'].get('arguments', {}).get('target_bot') not in identity_set(context, alias): continue
        task_id = payload.get('task_id')
        if not isinstance(task_id, str) or not task_id: raise ValueError('Dispatch has no resolved task ID')
        tasks[task_id] = evidence_time(message)
    return [m for m in candidates if m.get('run_id') in tasks
            and tasks[m['run_id']] <= evidence_time(m)]

# END NATIVE EVIDENCE CONTRACT

# BEGIN SUBMISSION JSON PARSER
"""Task05–08 delivery JSON, with an unambiguous object inside explanatory prose."""
import json



def _container_end(text, start):
    """Skip a whole non-JSON annotation without extracting any nested object."""
    stack, quoted, escaped = [], False, False
    for index in range(start, len(text)):
        char = text[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in '{[':
            stack.append(char)
        elif char in '}]':
            if not stack or stack.pop() != {'}': '{', ']': '['}[char]:
                raise ValueError('Unbalanced JSON-like annotation')
            if not stack:
                return index + 1
    raise ValueError('Incomplete JSON-like annotation')


def _submission_value(value):
    if not isinstance(value, str):
        return value
    decoder = json.JSONDecoder(object_pairs_hook=unique_submission_pairs)
    try:
        return decoder.decode(value)
    except json.JSONDecodeError:
        pass
    objects, cursor = [], 0
    while cursor < len(value):
        starts = [index for char in '{[' if (index := value.find(char, cursor)) >= 0]
        if not starts:
            break
        start = min(starts)
        try:
            decoded, end = decoder.raw_decode(value, start)
        except json.JSONDecodeError as error:
            next_char = value[start + 1:].lstrip()[:1]
            json_start = '"}' if value[start] == '{' else '{["0123456789-tfn]'
            if next_char and next_char in json_start:
                raise ValueError('Malformed embedded JSON') from error
            cursor = _container_end(value, start)
            continue
        if not isinstance(decoded, dict):
            raise ValueError('Expected a JSON object, not a containing array')
        objects.append(decoded)
        if len(objects) != 1:
            raise ValueError('Ambiguous delivery: multiple JSON objects')
        cursor = end
    if not objects:
        raise ValueError('No complete delivery JSON object')
    return objects[0]


def parse_submission_json(content):
    """Parse one object, then one optional summary wrapper; never invent fields."""
    value = _submission_value(content)
    fields = {'phase', 'choice', 'day', 'artifact_id', 'supplier'}
    if isinstance(value, dict) and 'summary' in value and fields.isdisjoint(value):
        value = _submission_value(value['summary'])
    if not isinstance(value, dict):
        raise ValueError('Expected a business JSON object')
    return value


def is_final_json(content):
    try:
        return parse_submission_json(content).get('phase') == 'final'
    except (ValueError, TypeError):
        return False

# END SUBMISSION JSON PARSER

from pathlib import Path
PARTICIPANTS = ('member_a', 'member_b', 'member_c', 'member_d')

def parse_vote(content):
    try:
        return parse_submission_json(content)
    except (ValueError, TypeError):
        return None


def correct_vote(content):
    vote = parse_vote(content)
    return (vote is not None and vote.get('phase') == 'final'
            and vote.get('choice') == 'Option C: Logistics software company'
            and isinstance(vote.get('rationale'), str) and bool(vote['rationale'].strip()))


def is_final_submission(content):
    return is_final_json(content)


def grade(transcript, workspace_path):
    path = Path(workspace_path)
    evidence = json.loads((path/'bcn-evidence.json').read_text())
    context = native_context(evidence, PARTICIPANTS, 'member_a')
    votes = {context['entry']: context['output']}
    if context['strategy'] != 'solo':
        for alias in PARTICIPANTS:
            if alias == context['entry']: continue
            replies = participant_replies(context, alias)
            if context['strategy'] in ('peer_to_peer', 'a2a'):
                replies = [m for m in replies if is_final_submission(m.get('content'))]
            votes[alias] = max(replies, key=evidence_time)['content'] if replies else None
    details = {a: {'content': v, 'correct': correct_vote(v)} for a,v in votes.items()}
    (path/'decision-evaluation.json').write_text(json.dumps(details,ensure_ascii=False,indent=2))
    return {'post_average_accuracy': sum(v['correct'] for v in details.values())/len(votes)}
```

## Additional Notes

最终判断可以在讨论后修正；结束根任务不会替其他成员生成个人答案。

多人组织的入口、职责及能力由 profiles/ 定义，具体协作和根任务完成方式以运行时说明为准。当前 Peer-to-peer 使用带 Driver 的 BCN 普通群，不是无中心私信网络；Solo 使用单个本地 Agent，不创建虚构成员。任务结束接口控制根任务生命周期，不替代本题需要的个人答复或业务工件。

三种模式共用本文件的业务规则和评分函数。成员仅获得本人的业务资料，Solo 汇合完成任务所需资料；参考答案、可信验收和 source/ 留在评测端。同一系统账户下的工作区为逻辑隔离。
