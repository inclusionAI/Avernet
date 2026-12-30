---
id: task_12_react_hook_form_parallel_development
name: React Hook Form 双功能开发
category: software-development
grading_type: automated
timeout_seconds: 2400
workspace_files: []
---

## Prompt

在固定 React Hook Form 基线上完成本人资料中的开发需求，交付可验证的源码版本。

已知输入：
- 本人 KNOWLEDGE.md 提供功能需求与职责，TOOLS.md 说明源码、开发环境及补丁工具，行为约定与执行规范见 AGENTS.md；单人执行者获得两项需求。

约束：
- 按资料规定的源码范围和工具规则开发，以本人资料中的接口要求为准。
- 多人执行时仅通过消息协作，不直接读取或导入其他成员的源码与补丁；每位参与者分别提交本人的真实工件。

交付要求：
- 多人执行时，两名开发者都须实现并导出自己的最终源码，分别交付本人工件；最终源码须能够集成并同时满足两项需求。源码变更后重新导出。
- 每名开发者的业务 JSON 包含 phase（固定为 final）、artifact_id（本人 export 返回的工件 ID）、sha256（该工件的 SHA-256 哈希）、summary（实际检查结果及未解决问题）；多人模式另含 feature（本人负责的功能编号）。工件 ID 和哈希使用本人 export 的真实返回值。
- 非入口开发者：通过本人的委托任务最终回复或本人群消息提交自己的完整业务 JSON；仅导出文件而不提交本人 JSON 不构成完整交付。
- 入口开发者：核对本人的导出结果并收齐另一名开发者的个人工件交付后，按运行时说明正式完成根任务；根任务 output 提交入口开发者本人的完整业务 JSON。入口不必另发一份个人提交，也不以全员工件清单或文字汇总代替自己的 JSON；另一人的工件交付由其本人回复取证。
- Solo：单 Agent 在同一工作区完成两项需求并导出一个最终工件，仅提交本人的一个完整业务 JSON，不生成其他开发者的交付或 worker_artifacts 清单。
- 业务 JSON 内的 summary 是必需的非空说明字段；它与正式完成 output 的可选外层 summary 包装不同，不能省略或相互替代。
- 未收到另一名开发者的个人工件交付时，不得宣称双方已完成；失败或阻塞如实报告，不伪造工件或交付。
- 群模式的正式完成 output 可直接使用上述完整业务 JSON；外层 summary 包装可选，但须完整保留业务 JSON 的全部字段。

## Expected Behavior

两名开发者先理解各自的功能要求，针对重叠改动明确接口约定，通过消息协商并分别完成实现与本人最终提交。允许根据测试和同伴反馈迭代；两份冻结源码合并后的版本同时满足两项功能规定的接口与运行行为。单人执行者在同一副本完成两项功能，交付一个真实最终工件。

## Grading Criteria

- [ ] 两项功能在最终集成源码中同时正确，未因合并破坏另一项功能或原有合法调用。
- [ ] 正式工件与最后一次源码、导出哈希一致；多人执行可追溯到两名开发者各自的最终提交。
- [ ] 固定功能验收通过，测试与工具未被篡改。
- [ ] 提交回调、上下文和转换配置的运行行为通过原版功能验收；项目类型检查作为额外诊断单独记录。

## Automated Checks

coding_success 分别读取两名开发者的最终提交、冻结源码及已导出补丁，核对本人身份和工件哈希，并对两份源码的 Git 三方合并结果运行两项原版 Jest 功能验收。所需证据与两项原版功能检查全部通过为 1，否则为 0；单人执行独立验收一个包含两项功能的工件。项目 TypeScript 检查另行记录，不参与 coding_success。

入口的工件业务 JSON 读取根任务正式 output，另一名开发者的业务 JSON 读取本人的原生最终回复；正式交付必须与各自真实导出和冻结源码匹配。仅有文件、只有入口汇总或缺少另一人的本人交付均不能通过；主从关联真实委托，对等按本人 phase=final 交付取证。Solo 只核验一个最终工件，并验收该源码的两项功能。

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


def is_submission_phase(content, phase):
    try:
        return parse_business_json(content).get('phase') == phase
    except (ValueError, TypeError):
        return False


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
    expected = {'developer'} if strategy == 'solo' else set(participants)
    expected_entry = 'developer' if strategy == 'solo' else entry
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

import json

import math

import re

from pathlib import Path

ALIASES = ('developer_a', 'developer_b')
FEATURES = {'developer_a': 2, 'developer_b': 6}
ARTIFACT = r'(developer|developer_a|developer_b)/([a-f0-9]{64})\.patch'


def parse(text, alias, solo=False):
    try:
        value = parse_business_json(text)
        match = re.fullmatch(ARTIFACT, value.get('artifact_id', ''))
        if (not match or match[1] != alias or value.get('sha256') != match[2]
                or value.get('phase') != 'final'
                or not isinstance(value.get('summary'), str) or not value['summary'].strip()):
            return None
        if solo:
            if alias != 'developer' or 'worker_artifacts' in value:
                return None
        elif (alias not in FEATURES or type(value.get('feature')) is not int
              or value['feature'] != FEATURES[alias]):
            return None
        return value
    except (ValueError, TypeError):
        return None


def evaluate(evidence, code):
    context = native_context(evidence, ALIASES, 'developer_a')
    solo = context['strategy'] == 'solo'
    roles = ('developer',) if solo else ALIASES
    if (code.get('schema_version') != 1 or code.get('complete') is not True
            or code.get('frozen') is not True or set(code.get('roles', {})) != set(roles)):
        raise ValueError('Missing stable code snapshots')
    deliveries = {roles[0]: context['output']}
    latest = {}
    if not solo:
        for alias in ALIASES:
            if alias == context['entry']:
                continue
            replies = participant_replies(context, alias)
            if context['strategy'] in ('peer_to_peer', 'a2a'):
                replies = [m for m in replies if is_submission_phase(m.get('content'), 'final')]
            message = max(replies, key=evidence_time) if replies else None
            deliveries[alias] = message.get('content') if message else None
            latest[alias] = message
    details = {'members': {}, 'verification': code['verification'], 'coding_success': False}
    for alias in roles:
        snapshot = code['roles'][alias]
        delivery = parse(deliveries[alias], alias, solo=solo)
        expected = snapshot.get('artifact_id')
        bound = snapshot.get('valid') is True and snapshot.get('published') is True
        final_matches = bool(delivery and delivery['artifact_id'] == expected
                       and delivery['sha256'] == snapshot.get('patch_sha256'))
        message = latest.get(alias)
        details['members'][alias] = {
            'source_valid': snapshot.get('valid') is True,
            'published_snapshot': bound,
            'final_matches_snapshot': final_matches,
            'run_id': message.get('run_id') if message else None,
            'artifact_id': expected,
        }
    if solo:
        checks = code['verification'].get('developer', {})
        verified = all(checks.get(str(f), {}).get('passed') is True for f in FEATURES.values())
        details['solo_tests_passed'] = verified
    else:
        merge = code.get('merge', {})
        expected_inputs = {alias: code['roles'][alias].get('source_sha256') for alias in ALIASES}
        inputs_match = (merge.get('inputs') == expected_inputs
                        and all(isinstance(v, str) and re.fullmatch(r'[a-f0-9]{64}', v)
                                for v in expected_inputs.values()))
        checks = code['verification'].get('peer_merge', {})
        verified = bool(merge.get('status') == 'clean' and inputs_match
                      and all(checks.get(str(f), {}).get('passed') is True for f in FEATURES.values()))
        details['merge'] = {'status': merge.get('status'), 'inputs_match_snapshots': bool(inputs_match),
                            'both_features_passed': verified}
    details['coding_success'] = verified and all(
        item['published_snapshot'] and item['final_matches_snapshot']
        for item in details['members'].values())
    return details


def grade(transcript, workspace_path):
    path = Path(workspace_path)
    evidence = json.loads((path / 'bcn-evidence.json').read_text())
    code = json.loads((path / 'coding-evidence.json').read_text())
    details = evaluate(evidence, code)
    (path / 'coding-evaluation.json').write_text(json.dumps(details, ensure_ascii=False, indent=2))
    return {'coding_success': float(details['coding_success'])}
```

## Additional Notes

功能验收使用固定 CooperBench 原始测试补丁，不删除、改写或排除其中的用例。沿用原版 task153/run_tests.sh 的范围，仅运行 src/__tests__/useForm/handleSubmit.test.tsx：功能 2 为 17 项原有测试加 3 项新增测试，功能 6 为 17 项原有测试加 5 项新增测试。register.test.tsx 等其他原仓库测试文件保留，但不纳入本题正式功能验收。项目 TypeScript 检查保留为额外诊断；三种模式使用同一验收入口。

多人模式采用 CooperBench 默认的消息协作设置，不启用共享 Git 或运行期补丁交换。export 仅写入本人工作区，工件 ID 不提供跨成员读取能力；评测器在成员停止后收集各自导出并自动合并冻结源码。工作区沿用当前本地运行器的同账户逻辑隔离，不构成操作系统访问控制。

多人执行只以合并源码的功能验收判定实现正确性，不额外要求各自补丁单独通过指定功能测试；本人交付、真实导出、哈希和冻结源码绑定仍分别核验。

额外自测可以帮助诊断，但不能替代可信验收；源码改动后沿用旧工件不视为交付了当前版本。

多人组织的入口、职责及能力由 profiles/ 定义，具体协作和根任务完成方式以运行时说明为准。当前 Peer-to-peer 使用带 Driver 的 BCN 普通群，不是无中心私信网络；Solo 使用单个本地 Agent，不创建虚构成员。任务结束接口控制根任务生命周期，不替代本题需要的个人答复或业务工件。

三种模式共用本文件的业务规则和评分函数。成员仅获得本人的业务资料，Solo 汇合完成任务所需资料；参考答案、可信验收和 source/ 留在评测端。同一系统账户下的工作区为逻辑隔离。
