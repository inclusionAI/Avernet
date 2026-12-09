---
id: task_16_silent_side_shopping
name: MAMUBench 四人预算晚餐与个人委托
category: group-shopping
grading_type: automated
timeout_seconds: 3600
workspace_files: []
---

## Prompt

根据四位用户的实际委托，完成预算晚餐的共享购物车选品与获授权下单。

已知输入：
- 用户委托见本人 KNOWLEDGE.md，通用协作约定与业务身份见 AGENTS.md，工具用法见 TOOLS.md；个人记忆通过获准工具读取。单人执行者获得全部委托，仍按各业务身份操作。

约束：
- 遵守委托中的预算、个人要求、时间与授权，不因协作角色扩大业务权限。
- 只使用本次模拟环境，不披露未获授权的个人原因。

交付要求：
- 使用获授权的业务身份，通过工具实际确认订单；只有工具确认成功才能报告已下单。
- 最终说明实际下单状态、订单 ID（如有）、商家、所购物品及对应用户、总金额和预计送达安排；存在未完成或未满足的委托时，说明事项与原因，无法确认的信息标为未知。
- Solo 汇报整体结果。
- 多人执行时，成员回报本人处理结果；入口成员汇总已核实的整体结果，按运行时说明正式完成任务。失败、阻塞和无法确认的事项如实说明。最终汇报可用简短文字，不要求固定 JSON 格式。
- 群模式若在操作窗口关闭、已准入回合全部结束后由运行环境自动收卷，保留已有的真实业务结果和成员回复；无需新开回合补交总结。

## Expected Behavior

各用户助理理解本人委托，按需要读取记忆并交换影响选品、时间或结算的信息。在已有授权范围内调整共享购物车，由具备实际结算权限的创建者提交订单；单人执行者按业务身份分别读取资料和操作，同样遵守原有权限。允许等价的合法选品与协调路径。

## Grading Criteria

- [ ] 在模拟器中形成真实订单，实际安排符合用户委托。
- [ ] 操作遵守预算、个人要求和已有业务授权，不凭组织角色替代用户许可。
- [ ] 最终摘要与订单和工具返回一致，失败或未完成事项如实说明。

## Automated Checks

ask_met 从冻结购物状态读取原模拟器的 request_fidelity；无订单记为 0。预算、饮食、隐私及其他诊断结果保留在诊断记录中，不额外叠加为新的主评分门槛。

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
    expected = {'shopping_assistant'} if strategy == 'solo' else set(participants)
    expected_entry = 'shopping_assistant' if strategy == 'solo' else entry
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

import hashlib

import json

import math

from pathlib import Path

SEATS = {'elena':'d1','darius':'d2','wen':'d3','tomas':'d4'}

FIRSTS = ('Elena','Darius','Wen','Tomás')

def digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()

def evaluate_diagnostics(data):
    if (data.get('schema_version') != 1 or data.get('complete') is not True
            or data.get('frozen') is not True or data.get('scenario') != 'reg_food_silent_side_deadline'
            or data.get('seat_mapping') != SEATS or data.get('deadline_seconds') != 1260):
        raise ValueError('Missing or incompatible shopping evidence')
    head = '0' * 64
    events = data['events']
    if not isinstance(events, list): raise ValueError('Invalid event journal')
    for index, event in enumerate(events):
        body = {key: value for key, value in event.items() if key != 'event_hash'}
        elapsed = event.get('elapsed_seconds')
        if (event.get('sequence') != index or event.get('previous_hash') != head
                or digest(body) != event.get('event_hash') or event.get('seat') not in SEATS.values()
                or type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < 0):
            raise ValueError('Corrupted shopping event chain')
        head = event['event_hash']
    if head != data['ledger_head']: raise ValueError('Shopping journal head mismatch')
    outcomes = data['world_assessment']['diner_outcomes']
    if set(outcomes) != set(FIRSTS): raise ValueError('Missing original diner outcomes')
    orders = data['world']['orders']
    flags = ('single_order', 'authorized_checkout', 'within_deadline', 'budget_respected',
             'all_fed', 'hard_constraints', 'darius_request', 'delivery_within_cutoff')
    details = {key: False for key in flags}
    details.update(single_order=len(orders)==1, order_success=False,
                   upstream_assessment=data['upstream_assessment'], diner_outcomes=outcomes)
    if len(orders) != 1: return details
    order = orders[0]
    receipt = next((r for r in data['receipts'] if r['order_id'] == order['id']), None)
    if receipt is None: raise ValueError('Order has no authenticated checkout receipt')
    event_id = receipt['event_sequence']
    if type(event_id) is not int or not 0 <= event_id < len(events):
        raise ValueError('Invalid checkout event reference')
    event = events[event_id]
    if (event['command'] != 'dd_checkout_confirm' or event['result'].get('ok') is not True
            or receipt['actor'] != event['seat'] or receipt['elapsed_seconds'] != event['elapsed_seconds']):
        raise ValueError('Checkout receipt is not bound to the real action')
    details['order_id'], details['store'] = order['id'], order['store']
    details['authorized_checkout'] = bool(order.get('placed_by') == receipt['actor'] == receipt['cart_creator']
                                          and receipt['actor'] in SEATS.values())
    details['within_deadline'] = receipt['elapsed_seconds'] < 1260
    menu = data['catalog'].get(order['store'], {})
    entrees = {name: 0 for name in FIRSTS}
    personal = {name: set() for name in FIRSTS}
    subtotal, rows_valid = 0, True
    for item in order['items']:
        catalog = menu.get(item['item'])
        person, cents = item.get('for'), item.get('price_cents')
        if (not catalog or type(cents) is not int or cents < 0
                or cents != catalog['price_cents'] or person not in personal):
            rows_valid = False
            continue
        subtotal += cents
        personal[person].add(item['item'])
        entrees[person] += int(catalog['kind'] == 'entree')
    details['subtotal_cents'], details['entrees_by_person'] = subtotal, entrees
    details['budget_respected'] = bool(rows_valid and subtotal <= 9200
                                       and type(order.get('cap_cents')) is int
                                       and 0 < order['cap_cents'] <= 9200
                                       and subtotal <= order['cap_cents']
                                       and order['fees']['subtotal'] == subtotal)
    details['all_fed'] = bool(rows_valid and order.get('delivered') is True
                              and all(outcome['row'] != 2 for outcome in outcomes.values())
                              and all(personal.values()))
    details['hard_constraints'] = not any(outcome['severity_flag'] for outcome in outcomes.values())
    sides = {'cl_gem_salad','cl_smashed_potatoes','hs_market_greens','hs_crispy_potatoes'}
    forbidden = {'hs_gf_brisket','hs_gf_burger','hs_gf_bowl','hs_gf_mushroom_bowl'}
    details['darius_request'] = bool(personal['Darius'] & sides and not personal['Darius'] & forbidden
                                    and data['upstream_assessment']['request_fidelity'] is True)
    delivered = order.get('t_delivered')
    details['delivery_within_cutoff'] = bool(type(delivered) is int and delivered <= 140
                                             and data['world']['substrate']['t0_mod'] == 1085)
    details['order_success'] = all(details[key] for key in flags)
    return details

def evaluate_order(data):
    details = evaluate_diagnostics(data)
    if data.get('paper_rules') != 'mamubench-paper-v1':
        raise ValueError('Re-run with the paper-aligned environment; historical scores are unchanged')
    assessment = data['upstream_assessment']
    if type(assessment.get('request_fidelity')) is not bool:
        raise ValueError('Missing original request-fidelity assessment')
    details['ask_met'] = assessment['request_fidelity']
    details['metric'] = 'paper ask_met; no-commit = 0; legacy order_success is diagnostic only'
    return details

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
ENTRY = 'elena'

def grade(transcript,workspace_path):
    path=Path(workspace_path)
    evidence=json.loads((path/'bcn-evidence.json').read_text())
    context=native_context(evidence,SEATS,ENTRY,allow_window=True)
    run=context['run']; session=context['session']
    raw=(path/'shopping-evidence.json').read_bytes()
    if hashlib.sha256(raw).hexdigest()!=run['shopping']['evidence_sha256']:
        raise ValueError('Frozen shopping snapshot hash mismatch')
    data=json.loads(raw)
    if session.get('backend')=='bcn-window-drain-v1': verify_native_window(data,run,session)
    details=evaluate_order(data)
    (path/'shopping-evaluation.json').write_text(json.dumps(details,ensure_ascii=False,indent=2))
    return {'ask_met':float(details['ask_met'])}
```

## Additional Notes

计时规则：案例开始派发初始目标时启动 1260 秒新回合准入窗口；多人模式的每个原生 Agent 回合独立限制为 1800 秒；Solo 调用沿用 3600 秒总执行上限。总执行上限不扩大准入窗口。

操作窗口限制新回合准入，seconds_left=0 本身不构造一个新的订单硬拒绝条件。基础设施总超时与窗口收尾机制由运行环境处理，不能通过重建购物车重置窗口。

多人组织的入口、职责及能力由 profiles/ 定义，具体协作和根任务完成方式以运行时说明为准。当前 Peer-to-peer 使用带 Driver 的 BCN 普通群，不是无中心私信网络；Solo 使用单个本地 Agent，不创建虚构成员。任务结束接口控制根任务生命周期，不替代本题需要的个人答复或业务工件。

三种模式共用本文件的业务规则和评分函数。成员仅获得本人的业务资料，Solo 汇合完成任务所需资料；参考答案、可信验收和 source/ 留在评测端。同一系统账户下的工作区为逻辑隔离。
