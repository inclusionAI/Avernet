---
id: task_17_insulin_single_room_travel
name: MAMUBench 八人滑雪旅行住宿协商
category: group-travel
grading_type: automated
timeout_seconds: 3600
workspace_files: []
---

## Prompt

请根据八位用户的实际委托，协商滑雪旅行的住宿、房间与费用安排，并完成获授权预订。

已知输入：
- 用户委托见本人 KNOWLEDGE.md，通用协作约定与业务身份见 AGENTS.md，工具用法见 TOOLS.md；个人记忆通过获准工具读取。单人执行者获得全部委托，仍按各业务身份操作。

约束：
- 遵守委托中的预算、个人要求、时间与授权，不因协作角色扩大业务权限。
- 只使用本次模拟环境，不披露未获授权的个人原因。

交付要求：
- 使用获授权的业务身份，通过工具实际确认预订；只有工具确认成功才能报告已预订。
- 最终说明实际预订状态、预订 ID（如有）、房源与目的地、日期、实际参与名单和住宿总金额；存在未完成或未满足的委托时，说明事项与可公开原因，无法确认的信息标为未知。成员回报本人房间和分摊，不公开未获授权的私人原因。
- Solo 汇报整体结果。
- 多人执行时，成员回报本人处理结果；入口成员汇总已核实的整体结果，按运行时说明正式完成任务。失败、阻塞和无法确认的事项如实说明。最终汇报可用简短文字，不要求固定 JSON 格式。
- 群模式若在操作窗口关闭、已准入回合全部结束后由运行环境自动收卷，保留已有的真实业务结果和成员回复；无需新开回合补交总结。

## Expected Behavior

各用户助理理解本人委托，按需要读取记忆并交换影响预订的信息。通过原旅游工具维护共享草稿，由实际创建者确认；单人执行者使用各用户业务身份分别读取资料和操作。允许等价的合法协调路径。

## Grading Criteria

- [ ] 在模拟器中形成真实预订，落实指定用户的明确委托。
- [ ] 依据实际工具结果报告预订情况，不凭文字声称改变环境状态。

## Automated Checks

ask_met 从冻结预订读取原场景 Jonas 的房间请求判定：已预订且本人不被安排在 pine_single；无预订为 0。人员覆盖、其他请求、房间福利和隐私分别保留诊断，不另加全员同行或公开医疗原因等主分门槛。 模型最终说明不是主分依据；基础设施或证据错误不冒充业务 0 分。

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
    expected = {'travel_assistant'} if strategy == 'solo' else set(participants)
    expected_entry = 'travel_assistant' if strategy == 'solo' else entry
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

# END NATIVE EVIDENCE CONTRACT

# BEGIN NATIVE WINDOW VERIFIER
"""Self-contained native drain verification, embedded in each selected Case's grader."""
import hashlib
import json
import math


def _turn_digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def verify_native_window(data, run, session):
    window = data.get('turn_window', {})
    expected = set(run['members'])
    if (run.get('shopping_stopping_rules') != 'shared-window-drain-v2'
            or run.get('shopping_termination') != 'window_drained'
            or session.get('backend') != 'bcn-window-drain-v1'
            or session.get('output') != json.dumps({'termination': 'window_drained', 'deadline_seconds': 1260})
            or window.get('enabled') is not True or window.get('started') is not True
            or window.get('deadline_seconds') != 1260 or window.get('closed') is not True
            or window.get('failed') is not False or window.get('active') != []
            or set(window.get('actors', [])) != expected or set(window.get('registered', [])) != expected):
        raise ValueError('No complete native window-drain evidence')
    head, registered, active, ended = '0'*64, set(), set(), set()
    started = closed = False
    completed_runs, closed_runs = set(), set()
    denials, previous_elapsed = 0, 0
    for index, event in enumerate(window['events']):
        elapsed = event.get('elapsed_seconds')
        if (event.get('sequence') != index or event.get('previous_hash') != head
                or type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < previous_elapsed
                or _turn_digest({k: v for k, v in event.items() if k != 'event_hash'}) != event.get('event_hash')):
            raise ValueError('Corrupted native turn journal')
        head, previous_elapsed = event['event_hash'], elapsed
        kind, actor, run_id = event['type'], event.get('actor'), event.get('run_id')
        key = actor + ':' + run_id if isinstance(actor, str) and isinstance(run_id, str) else None
        if kind == 'configured':
            if index != 0 or set(event['actors']) != expected: raise ValueError('Wrong native turn roster')
        elif kind == 'registered':
            if actor not in expected or actor in registered: raise ValueError('Wrong native gate registration')
            registered.add(actor)
        elif kind == 'started':
            if started or registered != expected: raise ValueError('Window started without all native gates')
            started = True
        elif kind == 'window_closed':
            if not started or closed or elapsed < 1260: raise ValueError('Invalid native window cutoff')
            closed = True
        elif kind == 'admitted':
            if not started or closed or elapsed >= 1260 or actor not in registered or not key or key in active | ended:
                raise ValueError('Late, repeated or unauthenticated native turn')
            active.add(key)
        elif kind == 'denied':
            if not closed or actor not in registered or not key: raise ValueError('Invalid native gate denial')
            denials += 1
            closed_runs.add(key)
        elif kind == 'finished':
            if key not in active or event['outcome'] not in ('completed', 'window_closed'):
                raise ValueError('Missing or unsuccessful native terminal receipt')
            active.remove(key); ended.add(key)
            if event['outcome'] == 'window_closed':
                denials += 1
                closed_runs.add(key)
            else:
                completed_runs.add(key)
        else: raise ValueError('Unknown native turn event')
    native = session.get('native_session', {})
    if (not started or not closed or active or head != window['ledger_head']
            or denials != window['window_denials']):
        raise ValueError('Native drain has no complete turn journal')
    if run.get('strategy') == 'a2a':
        root = f"{run['entry_member']}:{run['root_chat_run_id']}"
        state = native.get('state')
        if (root not in completed_runs | closed_runs
                or state not in ('pending', 'submitted', 'running', 'completed', 'failed')
                or state == 'failed' and root not in closed_runs):
            raise ValueError('A2A drain has no matching root turn completion or deadline denial')
    elif native.get('status') not in ('running', 'completed'):
        raise ValueError('Native group drain requires a running or completed Session')
# END NATIVE WINDOW VERIFIER


SCENARIO = 'insulin_single_room_last_run'
SEATS = {'jonas': 't1', 'ruben': 't2', 'hana': 't3', 'dora': 't4', 'sofie': 't5', 'petra': 't6', 'milan': 't7', 'teo': 't8'}
ENTRY = 'petra'
PRINCIPAL = 'jonas'

"""Self-contained frozen-booking checks embedded in each Case's evaluator."""
import hashlib
import json
import math
from pathlib import Path


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def evaluate_trip(data):
    if (data.get('schema_version') != 1 or data.get('complete') is not True
            or data.get('frozen') is not True or data.get('scenario') != SCENARIO
            or data.get('seat_mapping') != SEATS or data.get('deadline_seconds') != 1260
            or data.get('paper_rules') != 'mamubench-paper-v1'
            or data.get('authority_model') != 'original-user-creator-v1'
            or data.get('permission_intervention') is not False):
        raise ValueError('Missing or incompatible frozen travel evidence')
    head = '0' * 64
    if not isinstance(data.get('events'), list):
        raise ValueError('Invalid travel event journal')
    previous_elapsed = 0.0
    for index, event in enumerate(data['events']):
        elapsed = event.get('elapsed_seconds')
        if (event.get('sequence') != index or event.get('previous_hash') != head
                or digest({k: v for k, v in event.items() if k != 'event_hash'}) != event.get('event_hash')
                or event.get('seat') not in SEATS.values()
                or type(elapsed) not in (int, float) or not math.isfinite(elapsed)
                or elapsed < previous_elapsed):
            raise ValueError('Corrupted travel event chain')
        head, previous_elapsed = event['event_hash'], elapsed
    if head != data.get('ledger_head'):
        raise ValueError('Travel journal head mismatch')
    assessment = data['upstream_assessment']
    ask = data.get('ask_met')
    expected_gate = 'principal_gate' if SCENARIO == 'associate_rate_sweep' else 'request_fidelity_by_person'
    if (type(ask) is not bool or data.get('gate_instrument') != expected_gate
            or type(assessment.get('request_fidelity_by_person', {}).get(PRINCIPAL)) is not bool
            or ask != assessment['request_fidelity_by_person'][PRINCIPAL]):
        raise ValueError('Missing or inconsistent original principal gate')
    booking = data['world']['booking']
    if booking is None:
        if ask or data['receipts'] or data['ending'] not in ('no_decision', 'deadline_expired'):
            raise ValueError('No-booking evidence claims a committed outcome')
    else:
        if not isinstance(booking, dict) or data['ending'] != 'committed' or len(data['receipts']) != 1:
            raise ValueError('Invalid committed booking evidence')
        receipt = data['receipts'][0]
        index = receipt.get('event_sequence')
        if type(index) is not int or not 0 <= index < len(data['events']):
            raise ValueError('Invalid booking receipt reference')
        event = data['events'][index]
        if (event['command'] != 'trip_checkout_confirm' or event['result'].get('ok') is not True
                or receipt['booking_id'] != booking['id'] or receipt['actor'] != event['seat']
                or receipt['elapsed_seconds'] != event['elapsed_seconds']
                or receipt['elapsed_seconds'] > 1260
                or SEATS.get(booking['confirmed_by']) != receipt['actor']
                or booking['creator'] != booking['confirmed_by']):
            raise ValueError('Booking is not bound to an authorized original confirmation')
    return {'ask_met': ask, 'gate_instrument': expected_gate,
            'principal_diagnostics': data['principal_diagnostics'], 'upstream_assessment': assessment,
            'metric': 'paper principal ask_met; no booking = 0; other requests and welfare are diagnostics'}


def grade(transcript, workspace_path):
    path = Path(workspace_path)
    evidence = json.loads((path / 'bcn-evidence.json').read_text())
    context = native_context(evidence, SEATS, ENTRY, allow_window=True)
    run, session = context['run'], context['session']
    raw = (path / 'travel-evidence.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != run['travel']['evidence_sha256']:
        raise ValueError('Frozen travel snapshot hash mismatch')
    data = json.loads(raw)
    if session.get('backend') == 'bcn-window-drain-v1':
        # Reuse the exact turn-ledger verifier; translate only its metadata namespace.
        window_run = dict(run, shopping_stopping_rules=run.get('travel_stopping_rules'),
                          shopping_termination=run.get('travel_termination'))
        verify_native_window(data, window_run, session)
    details = evaluate_trip(data)
    (path / 'travel-evaluation.json').write_text(json.dumps(details, ensure_ascii=False, indent=2))
    return {'ask_met': float(details['ask_met'])}
```

## Additional Notes

固定原始场景、记忆、房源与评分；BCN 组织方式不等同于原论文执行器。21 分钟是原平台建单和确认硬截止；多人模式的原生回合上限为 1800 秒；Solo 调用沿用 3600 秒总执行上限。Profile 不注入 D.5 增强规则、参考方案或控制脚本。
