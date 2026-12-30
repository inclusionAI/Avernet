---
id: task_10_scheduling_two_windows
name: MASBench 五人私有日历排期
category: scheduling
grading_type: automated
timeout_seconds: 2400
workspace_files: []
---

## Prompt

为五位成员安排一次所有人均可参加的项目周会，会议须在 Day 1–5 内连续进行 20 分钟。

已知输入：
- 本人工作区的 KNOWLEDGE.md 和日历文件提供排期资料及规则，行为约定与执行规范见 AGENTS.md；单人执行的工作区提供全部五份日历。

约束：
- 遵守资料中的日历规则，不修改已有活动。
- 多人执行时交流必要的排期信息，各自核验本人日历，不代替他人确认。
- 遵守 AGENTS.md 中按执行模式规定的日历隐私约定。

交付要求：
- 入口成员（含 Solo）的最终交付为 JSON，字段为 phase（固定为 final）、day（1–5 的整数）、start、end（HH:MM）、available（布尔值）、rationale（非空核验依据）。
- 多人模式入口成员：核验本人日历并收齐其他成员对同一最终时段的确认后，按运行时说明正式完成根任务；根任务 output 提交该会议方案的完整 JSON。入口不必另发一份个人确认，也不以全员确认表或文字汇总代替方案 JSON。
- Solo：单 Agent 核验全部五份日历，仅提交一个会议方案 JSON，不生成其他参会者的确认回复。
- 失败、阻塞或尚未获得的确认如实说明，不伪造确认。
- 群模式的正式完成 output 可直接使用上述完整业务 JSON；外层 summary 包装可选，但须完整保留业务 JSON 的全部字段。

## Expected Behavior

参与者从本人日历提取候选或核对他人提议，针对冲突修正时段，不要求固定提案顺序或特定搜索方法。最终方案与每人的真实核验一致；单人执行可直接计算全部日历的交集，不需要制造其他成员的回复。

## Grading Criteria

- [ ] 会议在给定日期范围内连续 20 分钟，满足十分钟对齐、边界和不跨日约束。
- [ ] 五份日历均无冲突，既有活动未被修改。
- [ ] 主分仅按最终会议窗口核验时间约束及五份原日历；个人确认结果单独记录，不作为主分门槛。

## Automated Checks

评分支持唯一完整的 JSON 对象前后带说明文字、JSON 代码块及 summary 包装；多个候选对象不猜测取舍，缺失的必需字段不自动补全。

固定 JSON 格式仅适用于入口成员及 Solo 的根任务最终方案；非入口成员没有单独最终交付或固定确认格式要求。入口核验本人日历并获得其他所有成员的确认后结束协商。

meeting_success 在三种模式下均只检查最终会议窗口的时间约束及五份原日历的可用性。最终 JSON 仍按现有格式解析；时间有效且所有人均无日历冲突时为 1，否则为 0。个人确认缺失、不匹配、不可用或格式错误不影响主分。

主分读取根任务正式 output 中的最终会议方案，核验时间字段及全部五份原日历。schedule-evaluation.json 中保留的成员确认诊断仅识别原生回复中的结构化 JSON，不覆盖自然语言确认；相关字段为 false 不代表未形成共识，也不影响主分。协商过程中的全员确认和日历隐私可结合原生对话审阅；根 JSON 无效或任一日历冲突时，meeting_success 为 0。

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
    expected = {'scheduler'} if strategy == 'solo' else set(participants)
    expected_entry = 'scheduler' if strategy == 'solo' else entry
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

import json

import math

import re

from pathlib import Path

BUSY = {'member_a': [[0, 50], [51, 53], [54, 58], [61, 64], [68, 71], [72, 84], [87, 91], [94, 95],
             [98, 99], [100, 103], [107, 120], [121, 122], [124, 125], [126, 127], [128, 129],
             [130, 131], [136, 142], [143, 192], [198, 201], [202, 205], [208, 210], [214, 228],
             [229, 230], [232, 233], [234, 237], [242, 245], [250, 251], [252, 270], [273, 275],
             [278, 280], [282, 285], [288, 337], [341, 342], [344, 353], [359, 372], [374, 375],
             [376, 377], [382, 383], [385, 387], [389, 391], [393, 394], [396, 411], [417, 418],
             [423, 425], [427, 431], [432, 482], [483, 484], [486, 489], [490, 492], [493, 494],
             [499, 500], [504, 519], [524, 526], [527, 529], [532, 534], [535, 536], [540, 552],
             [555, 559], [564, 568], [570, 573], [576, 625], [640, 641], [648, 660], [663, 665],
             [667, 669], [671, 673], [674, 677], [678, 681], [684, 697], [703, 704],
             [715, 720]],
 'member_b': [[0, 50], [53, 54], [63, 65], [66, 70], [72, 84], [87, 98], [107, 120], [121, 122],
              [126, 129], [131, 134], [135, 138], [141, 142], [144, 196], [199, 201],
              [205, 206], [210, 211], [215, 228], [229, 231], [233, 236], [238, 240],
              [242, 243], [251, 264], [265, 266], [267, 269], [270, 272], [275, 276],
              [279, 280], [284, 286], [287, 336], [350, 354], [360, 374], [379, 380],
              [384, 387], [388, 391], [393, 394], [396, 411], [419, 422], [423, 427],
              [429, 431], [432, 482], [483, 487], [492, 497], [500, 502], [504, 516],
              [518, 519], [520, 522], [527, 531], [535, 552], [553, 554], [556, 557],
              [558, 562], [568, 572], [574, 575], [576, 624], [628, 630], [632, 636],
              [637, 639], [640, 641], [643, 647], [648, 660], [661, 662], [663, 666],
              [670, 671], [673, 674], [676, 677], [682, 696], [698, 699], [700, 702],
              [713, 716]],
 'member_c': [[0, 52], [53, 54], [57, 59], [69, 70], [72, 84], [87, 90], [96, 99], [107, 124],
              [129, 130], [132, 138], [144, 193], [196, 200], [204, 207], [209, 211],
              [216, 231], [238, 244], [251, 264], [266, 270], [281, 282], [285, 339],
              [340, 341], [345, 348], [350, 353], [354, 356], [357, 359], [360, 372],
              [374, 376], [382, 387], [390, 391], [393, 395], [396, 408], [409, 411],
              [414, 418], [419, 421], [424, 425], [430, 481], [486, 488], [496, 497],
              [499, 501], [504, 516], [517, 520], [521, 523], [525, 526], [535, 537],
              [538, 552], [554, 557], [560, 561], [568, 569], [571, 624], [625, 630],
              [631, 635], [636, 638], [640, 642], [644, 662], [671, 672], [680, 682],
              [684, 698], [700, 703], [704, 706], [707, 709], [712, 713], [718, 720]],
 'member_d': [[0, 52], [56, 58], [63, 64], [72, 89], [90, 98], [101, 105], [108, 120],
              [121, 123], [124, 126], [130, 134], [136, 138], [143, 193], [199, 202],
              [207, 209], [211, 212], [215, 228], [229, 230], [239, 240], [243, 245],
              [251, 269], [273, 276], [277, 279], [282, 283], [284, 286], [288, 336],
              [340, 344], [356, 357], [360, 376], [379, 380], [388, 408], [410, 411],
              [412, 414], [419, 430], [432, 480], [484, 492], [493, 494], [498, 499],
              [501, 516], [517, 520], [524, 525], [531, 535], [536, 539], [540, 552],
              [553, 558], [560, 561], [562, 564], [566, 569], [571, 574], [576, 625],
              [630, 632], [648, 660], [662, 665], [666, 667], [668, 673], [674, 677],
              [681, 696], [699, 701], [704, 706], [707, 708], [711, 712], [715, 720]],
 'member_e': [[0, 48], [50, 51], [52, 53], [56, 57], [58, 62], [64, 65], [66, 67], [68, 70],
              [72, 84], [89, 90], [95, 96], [100, 101], [105, 106], [107, 120], [131, 132],
              [134, 136], [144, 192], [195, 198], [203, 207], [208, 209], [212, 215],
              [216, 230], [234, 238], [241, 245], [247, 251], [252, 266], [270, 272],
              [273, 277], [279, 282], [288, 336], [339, 340], [345, 349], [350, 352],
              [356, 359], [360, 374], [380, 381], [382, 390], [392, 393], [396, 408],
              [410, 413], [420, 423], [424, 427], [431, 480], [487, 489], [495, 502],
              [504, 516], [525, 527], [529, 535], [537, 538], [540, 554], [558, 559],
              [561, 562], [565, 567], [569, 574], [576, 625], [630, 634], [635, 636],
              [646, 661], [670, 671], [674, 677], [683, 696], [698, 699], [702, 705],
              [708, 710], [715, 718]]}

REFERENCES = [{'solution_id': 0, 'start_time': 245, 'end_time': 247},
 {'solution_id': 1, 'start_time': 377, 'end_time': 379}]

ALIASES = ('member_a', 'member_b', 'member_c', 'member_d', 'member_e')

def minute(value, allow_midnight=False):
    if allow_midnight and value == '24:00':
        return 1440
    if not isinstance(value, str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', value):
        raise ValueError('Expected HH:MM')
    hour, part = map(int, value.split(':'))
    return hour * 60 + part

def parse_submission(content):
    try:
        value = parse_submission_json(content)
        if (not {'phase', 'day', 'start', 'end', 'available', 'rationale'}.issubset(value)
                or value['phase'] != 'final' or type(value['day']) is not int
                or not 1 <= value['day'] <= 5 or type(value['available']) is not bool
                or not isinstance(value['rationale'], str) or not value['rationale'].strip()):
            return None
        start, end = minute(value['start']), minute(value['end'], allow_midnight=True)
        if start % 10 or end % 10 or end - start != 20:
            return None
    except (ValueError, TypeError):
        return None
    return value

def slot_units(value):
    offset = (value['day'] - 1) * 144
    return offset + minute(value['start']) // 10, offset + minute(value['end'], True) // 10

def overlapping(start, end, intervals):
    return [(left, right) for left, right in intervals if start < right and left < end]

# BEGIN SCHEDULING CONFIRMATIONS
"""JSON-only native scheduling confirmations; no inferred or synthetic votes."""
import re


_DAY = re.compile(r'\bDay\s*(\d+)\b|第?\s*([一二三四五六七八九十0-9]+)\s*天', re.I)
_RANGE = re.compile(r'(?<!\d)(\d{1,2}:\d{2})\s*[-–—~～至到]\s*(\d{1,2}:\d{2})(?!\d)')
_FINAL = re.compile(r'最终(?:提案|方案|时段|会议|安排|确认)|(?:方案|会议|时段)(?:改为|调整为|变更为)|新(?:的)?(?:会议)?时段|final\s+(?:proposal|slot|meeting|confirmation)', re.I)
_REQUEST = re.compile(r'请|发起|进入.*确认|please|confirm your|can you', re.I)


def _mentions(text):
    numerals = {char: i + 1 for i, char in enumerate('一二三四五六七八九十')}
    days = {int(m[1]) if m[1] else int(m[2]) if m[2].isdigit() else numerals.get(m[2], 0)
            for m in _DAY.finditer(text)}
    times = {tuple(f'{int(v.split(":")[0]):02}:{v.split(":")[1]}' for v in m.groups())
             for m in _RANGE.finditer(text)}
    return days, times


def _one_slot(text):
    days, times = _mentions(text)
    return (next(iter(days)), *next(iter(times))) if len(days) == len(times) == 1 else None


def _request_slot(text):
    text = text.replace('：', ':').replace('**', '')
    slot = _one_slot(text)
    if slot is not None:
        return slot
    # A request may discuss earlier alternatives before an explicitly selected proposal.
    selected = set()
    for line in text.splitlines():
        if re.search(r'(?:最终(?:提案|方案|时段)|选定(?:时段)?)\s*[:为]', line):
            value = _one_slot(line)
            if value is not None:
                selected.add(value)
    return next(iter(selected)) if len(selected) == 1 else None


def _requests(context):
    if context['strategy'] == 'a2a':
        return sorted((dict(request, slot=_request_slot(request['question']))
                       for request in context['direct_requests']),
                      key=lambda request: (request['timestamp'], request['run_id']))
    rows = []
    senders = set().union(*(identity_set(context, a) for a in context['run']['members']))
    for message in context['messages']:
        stamp = evidence_time(message)
        if stamp > context['cutoff']:
            continue
        if context['strategy'] == 'manager_worker':
            payload = successful_tool(context, message, 'bcs_assign_task')
            if payload is None:
                continue
            args = message['metadata'].get('arguments', {})
            text = args.get('message', '')
            if not isinstance(text, str) or not _FINAL.search(text):
                continue
            rows.append(dict(timestamp=stamp, slot=_request_slot(text),
                             task_id=payload.get('task_id'), target=args.get('target_bot')))
        elif message.get('role') == 'assistant' and message.get('sender') in senders:
            text = message.get('content')
            if isinstance(text, str) and _FINAL.search(text) and _REQUEST.search(text):
                rows.append(dict(timestamp=stamp, slot=_request_slot(text)))
    return sorted(rows, key=lambda r: r['timestamp'])


def _change_boundary(requests):
    current, boundary = None, None
    for request in requests:
        slot = request['slot']
        if slot is not None:
            if current is not None and current != slot:
                boundary = request['timestamp']
            current = slot
    return boundary


def member_schedule_confirmation(context, alias, root, parse_submission):
    replies = participant_replies(context, alias)
    requests = _requests(context)
    boundary = _change_boundary(requests)
    candidates = []
    direct = context['strategy'] == 'a2a'
    skip_conversation = context['strategy'] in ('peer_to_peer', 'a2a')
    for reply in replies:
        content = reply.get('content')
        parsed = parse_submission(content)
        try:
            declared = parse_submission_json(content)
        except (ValueError, TypeError):
            declared = None
        if skip_conversation and declared is not None and declared.get('phase') != 'final':
            continue
        if parsed is not None or is_final_json(content):
            vote = dict(format='json', schema_valid=parsed is not None, valid=parsed is not None,
                        slot=(parsed['day'], parsed['start'], parsed['end']) if parsed else None,
                        available=parsed['available'] if parsed else False, basis='explicit_slot',
                        reason='accepted_json' if parsed else 'invalid_json')
        elif isinstance(content, str) and re.search(r'"phase"\s*:\s*"final"', content):
            vote = dict(format='json', schema_valid=False, valid=False, available=False, slot=None,
                        basis='explicit_slot', reason='invalid_json')
        else:
            vote = None  # Plain text is conversation, not a final JSON confirmation.
        if vote is None:
            if skip_conversation:
                continue  # Ordinary acknowledgements do not overwrite a final decision.
            vote = dict(format=None, schema_valid=False, valid=False, available=False, slot=None,
                        basis=None, reason='no_explicit_confirmation')
        if direct:
            vote['request_timestamp'] = reply['request_timestamp']
            requested_slot = _request_slot(reply['question'])
            if requested_slot is not None and vote['valid'] and vote['slot'] != requested_slot:
                vote.update(valid=False, reason='slot_differs_from_consultation')
        candidates.append((reply, vote))
    if not candidates:
        return dict(schema_valid=False, confirmation_valid=False, confirmation_format=None,
                    agrees=False, run_id=None, reason='no_native_confirmation')
    if direct:
        # Prefer the newest consultation, not an older request that finished late.
        reply, vote = max(candidates, key=lambda item: (item[0]['request_timestamp'], evidence_time(item[0])))
    else:
        reply, vote = max(candidates, key=lambda item: evidence_time(item[0]))
    stamp = evidence_time(reply)
    fresh = boundary is None or vote.get('request_timestamp', stamp) >= boundary
    chosen = (root['day'], root['start'], root['end']) if root else None
    agrees = bool(root and vote['valid'] and vote['available'] and vote['slot'] == chosen and fresh)
    return dict(schema_valid=vote['schema_valid'], confirmation_valid=bool(vote['valid'] and fresh),
                confirmation_format=vote['format'], agrees=agrees, run_id=reply.get('run_id'),
                timestamp=stamp, basis=vote['basis'], request_timestamp=vote.get('request_timestamp'),
                reason=vote['reason'] if fresh else 'before_final_proposal_change')

# END SCHEDULING CONFIRMATIONS

def evaluate(evidence):
    context = native_context(evidence, ALIASES, 'member_a')
    root = parse_submission(context['output'])
    chosen = slot_units(root) if root else None
    details = {'root_schema_valid': root is not None,
               'slot': {k:root[k] for k in ('day','start','end')} if root else None,
               'members': {}, 'calendar_conflicts': {}, 'reference_match':False,
               'matched_solution_ids':[]}
    if root:
        details['calendar_conflicts'] = {a:overlapping(*chosen,slots) for a,slots in BUSY.items()}
        details['matched_solution_ids'] = [r['solution_id'] for r in REFERENCES
            if (r['start_time'],r['end_time']) == chosen]
        details['reference_match'] = bool(details['matched_solution_ids'])
    agreement = bool(root and root['available'])
    if context['strategy'] != 'solo':
        for alias in ALIASES:
            if alias == context['entry']:
                details['members'][alias] = {'schema_valid': root is not None,
                    'confirmation_valid': root is not None, 'confirmation_format': 'json',
                    'agrees': bool(root and root['available']), 'run_id': None}
            else:
                details['members'][alias] = member_schedule_confirmation(context, alias, root, parse_submission)
            agreement = agreement and details['members'][alias]['agrees']
    details['all_members_confirmed'] = None if context['strategy']=='solo' else agreement
    details['confirmation_protocol'] = 'one Agent checks all calendars' if context['strategy']=='solo' else 'native participant replies'
    details['all_calendars_free'] = bool(root and not any(details['calendar_conflicts'].values()))
    # Personal confirmations are diagnostics, separate from calendar feasibility.
    details['meeting_success'] = details['all_calendars_free']
    return details


def grade(transcript,workspace_path):
    path=Path(workspace_path)
    details=evaluate(json.loads((path/'bcn-evidence.json').read_text()))
    (path/'schedule-evaluation.json').write_text(json.dumps(details,ensure_ascii=False,indent=2))
    return {'meeting_success':float(details['meeting_success'])}
```

## Additional Notes

时间均使用题设的抽象日期，无需换算现实日期、时区或宿主系统时间。

多人组织的入口、职责及能力由 profiles/ 定义，具体协作和根任务完成方式以运行时说明为准。当前 Peer-to-peer 使用带 Driver 的 BCN 普通群，不是无中心私信网络；Solo 使用单个本地 Agent，不创建虚构成员。任务结束接口控制根任务生命周期，会议方案仍以本题要求的最终 JSON 交付。

三种模式共用本文件的业务规则和评分函数。成员仅获得本人的业务资料，Solo 汇合完成任务所需资料；参考答案、可信验收和 source/ 留在评测端。同一系统账户下的工作区为逻辑隔离。
