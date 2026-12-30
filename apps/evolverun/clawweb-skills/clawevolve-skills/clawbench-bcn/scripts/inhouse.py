"""In-house OpenClaw and BCS Bench. Only the run command needs sandbox credentials."""
import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import time
from pathlib import Path

from adapters.local.bcn import BcnAdapter
from outputs.file import FileOutput
from core.peer import freeze, peer_delivery, peer_timing


class SandboxCLI(BcnAdapter):
    """Use bcs-cli's configured endpoint and identity; reuse its group receipt parser."""

    def __init__(self):
        pass

    def call(self, *args, timeout=30, as_json=True):
        command = ['bcs-cli', *(['--json'] if as_json else []), *args]
        response = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                                  stdin=subprocess.DEVNULL)
        if response.returncode:
            raise RuntimeError(f'bcs-cli {args[0]} exited with {response.returncode}')
        return json.loads(response.stdout) if as_json else response.stdout


def prepare_case(directory, strategy="manager-worker"):
    from core.case_loader import load_case
    root = Path(directory)
    path = root / 'case.md'
    case = load_case(path)
    profile = json.loads((root / 'profiles' / 'bots.json').read_text())
    if not isinstance(profile, dict) or profile.get('version') != 1 or not isinstance(profile.get('bots'), list):
        raise ValueError('Expected a version 1 member manifest')
    aliases = [bot.get('profile') if isinstance(bot, dict) else None for bot in profile['bots']]
    if (not all(isinstance(alias, str) and re.fullmatch(r'[A-Za-z0-9_-]+', alias) for alias in aliases)
            or len(set(aliases)) != len(aliases) or profile.get('entry_member') not in aliases):
        raise ValueError('Expected unique member aliases and a matching entry_member')
    if ((strategy == 'solo' and len(aliases) != 1) or (strategy == 'a2a' and len(aliases) != 2)
            or (strategy in ('manager-worker', 'peer-to-peer') and len(aliases) < 2)
            or strategy not in ('solo', 'a2a', 'manager-worker', 'peer-to-peer')):
        raise ValueError('Member count or strategy is invalid for the in-house Case')
    job = dict(case_id=case['meta']['id'], case_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
               entry_member=profile['entry_member'], aliases=aliases,
               prompt=case['sections']['Prompt'].strip(), timeout_seconds=case['meta']['timeout_seconds'])
    return case, job


def read_history(client, sid):
    # The cursor is exclusive and multiple messages may have the same timestamp.
    # Re-read the oldest timestamp on the next page to avoid splitting a tie.
    pages = []
    cursor = None
    while True:
        args = ['session', 'messages', sid, '--limit', '50']
        if cursor is not None:
            args.extend(['--before', str(cursor)])
        page = client.call(*args)
        if not isinstance(page, list) or any(not isinstance(m, dict) for m in page):
            raise ValueError('Invalid BCS message history')
        if any(m.get('session_id', sid) != sid for m in page):
            raise ValueError('Message belongs to another session')
        if len(page) < 50:
            pages.append(page)
            break
        oldest = min(m['timestamp'] for m in page)
        if cursor is not None and oldest + 1 >= cursor:
            raise ValueError('BCS timestamp cursor cannot prove complete history')
        pages.append([m for m in page if m['timestamp'] > oldest])
        cursor = oldest + 1
    return sorted((m for page in reversed(pages) for m in page), key=lambda m: m['timestamp'])


def final_text(session):
    value = session.get('output')
    if session.get('error_message'):
        return ''
    if isinstance(value, dict) and value:
        return json.dumps(value, ensure_ascii=False)
    return value.strip() if isinstance(value, str) else ''


def capture(job, members, output, client, strategy="manager-worker"):
    timeout = job.get('timeout_seconds')
    if (type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0
            or not isinstance(job.get('prompt'), str) or not job['prompt'].strip()):
        raise ValueError('Expected a prepared Case request with a finite positive timeout')
    if (not isinstance(members, dict) or set(members) != set(job['aliases']) or job['entry_member'] not in members
            or (strategy == "a2a" and len(members) != 2) or any(not isinstance(v, str) or not v.strip()
                                      or ',' in v or v != v.strip() for v in members.values())
            or len(set(members.values())) != len(members)):
        raise ValueError('Bind every Case alias to a distinct BCS Bot ID')
    started = time.time()
    deadline = started + job['timeout_seconds']
    bundle = dict(strategy=strategy, job=job, members=members, started_at=started, session={}, messages=[],
                  execution_status='environment_error', messages_complete=False)
    def save():
        output.write_json('capture.json', bundle)
    save()
    if strategy in ('solo', 'a2a'):
        bundle['capture_run_id'] = output.run_id
        bundle['submitted_prompt'] = job['prompt'].replace('{{run_id}}', output.run_id)
        from inhouse_single_run import execute_direct, execute_solo
        end = time.monotonic() + timeout
        try:
            if strategy == 'solo':
                text = execute_solo(bundle, end)
            else:
                text = execute_direct(bundle, output, client, end)
            status = 'completed' if text else 'failed'
            if time.monotonic() > end:
                status = 'timeout'
            bundle.update(execution_status=status, messages_complete=True,
                          session=dict(id=bundle['session_id'], status=status, output=text))
        except (TimeoutError, subprocess.TimeoutExpired):
            bundle['execution_status'] = 'timeout'
        except (ValueError, OSError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
            bundle['execution_error'] = type(exc).__name__
        bundle['finished_at'] = time.time()
        save()
        output.progress(f"{bundle['execution_status']}; evidence: {output.directory / 'capture.json'}")
        return bundle
    try:
        gid, sid = client.create(members, job['prompt'], output.run_id, job['entry_member'], strategy)
        bundle.update(group_id=gid, session_id=sid)
        save()
        output.progress(f'Group: {gid}; Session: {sid}')
        while True:
            state = client.get(sid)
            if state.get('session_id', state.get('id')) != sid or state.get('group_id') != gid:
                raise ValueError('BCS Session identity mismatch')
            bundle['session'] = state
            status = state.get('status')
            if strategy == 'peer-to-peer' and status in ('running', 'completed') and not state.get('error_message'):
                remaining = deadline - time.time()
                if remaining <= 0:
                    bundle.update(execution_status='completed', peer_cutoff_ms=int(deadline * 1000),
                                  peer_close_reason='window')
                    break
                time.sleep(min(2, remaining))
                continue
            if status == 'completed':
                if time.time() > deadline and not (0 < (state.get('completed_at') or 0) <= deadline * 1000):
                    bundle['execution_status'] = 'timeout'
                else:
                    bundle['execution_status'] = 'completed' if final_text(state) else 'failed'
                break
            if status != 'running':
                bundle['execution_status'] = 'cancelled' if status == 'cancelled' else 'failed'
                break
            remaining = deadline - time.time()
            if remaining <= 0:
                bundle['execution_status'] = 'timeout'
                break
            time.sleep(min(2, remaining))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        bundle['execution_error'] = type(exc).__name__
    if bundle.get('session_id'):
        try:
            bundle['messages'] = read_history(client, bundle['session_id'])
            boundary = client.get(bundle['session_id'])
            state = bundle['session']
            fields = ('id', 'session_id', 'group_id', 'status', 'output', 'error_message', 'current_msg_seq')
            stable = bool(state) and all(state.get(k) == boundary.get(k) for k in fields)
            if 'peer_cutoff_ms' in bundle:
                rows = freeze(bundle['messages'], bundle['session_id'], bundle['peer_cutoff_ms'])
                if not stable:
                    # A late turn can change the Session while the frozen prefix is unchanged.
                    again = read_history(client, bundle['session_id'])
                    stable = (boundary.get('group_id') == gid and boundary.get('session_id', boundary.get('id')) == sid
                              and rows == freeze(again, sid, bundle['peer_cutoff_ms']))
                bundle['messages'] = rows
            if not stable:
                bundle['collection_error'] = 'Session changed during collection'
            else:
                bundle['messages_complete'] = True
        except (OSError, KeyError, TypeError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            bundle['collection_error'] = type(exc).__name__
    bundle['finished_at'] = time.time()
    save()
    output.progress(f"{bundle['execution_status']}; evidence: {output.directory / 'capture.json'}")
    return bundle


def evaluate(directory, bundle, output):
    evaluation_start = time.monotonic()
    from inhouse_judge import score_rubric
    from core.grading import code_grade
    from core.transcript import build_transcript

    strategy = bundle.get('strategy', 'manager-worker')
    case, job = prepare_case(directory, strategy)
    if job != bundle['job']:
        raise ValueError('Capture does not match the local Case and team')
    session, messages = bundle['session'], bundle['messages']
    gid, sid = bundle.get('group_id'), bundle.get('session_id')
    members = bundle['members']
    if set(members) != set(job['aliases']):
        raise ValueError('Capture members do not match Case')
    names = {p['bot_uuid']: p.get('bot_name') for p in session.get('participants', [])}
    info = dict(mode='inhouse', strategy=strategy.replace('-', '_'), run_id=output.run_id, group_id=gid,
                session_id=sid, members=members, entry_member=job['entry_member'],
                member_names={a: names.get(v) or v for a, v in members.items()},
                case_id=job['case_id'], case_sha256=job['case_sha256'],
                started_at=bundle['started_at'], finished_at=bundle['finished_at'])
    if 'capture_run_id' in bundle:
        info['capture_run_id'] = bundle['capture_run_id']
    status = bundle['execution_status']
    completed = status == 'completed'
    group = strategy in ('manager-worker', 'peer-to-peer')
    if completed and not group:
        from inhouse_single_run import captured_answer
        if bundle.get('submitted_prompt') != job['prompt'].replace('{{run_id}}', bundle['capture_run_id']):
            raise ValueError('Capture prompt does not match Case')
        answer = captured_answer(bundle, strategy)
        if not answer or session.get('id') != sid or answer != session.get('output') or session.get('status') != 'completed':
            raise ValueError('Capture lacks a matching invocation result')
    peer = strategy == 'peer-to-peer' and completed
    if peer:
        cutoff = int((bundle['started_at'] + job['timeout_seconds']) * 1000)
        if (bundle.get('peer_cutoff_ms') != cutoff or bundle.get('peer_close_reason') != 'window'
                or bundle['finished_at'] * 1000 < cutoff or session.get('status') not in ('running', 'completed')
                or session.get('error_message')):
            raise ValueError('Invalid peer observation window')
        info.update(peer_cutoff_ms=cutoff, peer_close_reason='window')
        messages = freeze(messages, sid, cutoff) if bundle['messages_complete'] is True else []
    if completed and group and not (sid and gid and sid.startswith(gid + ':') and session.get('group_id') == gid
                          and session.get('session_id', session.get('id')) == sid
                          and (peer or (session.get('status') == 'completed' and final_text(session)))):
        raise ValueError('Capture lacks a matching formal delivery')
    complete = bundle['messages_complete'] is True
    result = dict(execution_status=status, grading_status='skipped', score=None, max_score=1,
                  breakdown={}, evidence_complete=complete, evidence_stable=completed,
                  group_messages_complete=complete if group else None, usage_complete=False, total_tokens=None,
                  report_status='not_requested')
    for key in ('execution_error', 'collection_error'):
        if key in bundle:
            result[key] = bundle[key]
    output.write_json('evidence/session.json', session)
    output.write_json('evidence/group-messages.json', messages)
    transcript = build_transcript(messages, sid)
    output.write_json('artifacts/transcript.json', transcript)
    if completed:
        final = final_text(session)
        if peer:
            delivery = peer_delivery(messages, info)
            final = delivery['text'] if delivery else ''
            result.update(peer_delivery=delivery, peer_cutoff_ms=cutoff, peer_close_reason='window')
            result.update(peer_timing(delivery, int(bundle['started_at'] * 1000), cutoff))
            bundle = dict(bundle, messages=messages, peer_answer=final)
        output.write_text('artifacts/final.md', final)
    output.write_json('artifacts/bcn-evidence.json', dict(run=info, result=result, messages=messages, session=session))
    if completed and complete:
        kind = case['meta']['grading_type']
        try:
            if kind in ('automated', 'hybrid'):
                scores = code_grade(case, output.artifacts, 120, transcript)
                result['breakdown']['automated'] = scores
            if kind == 'automated':
                result.update(grading_status='completed', score=sum(scores.values()) / len(scores))
            else:
                result['grading_status'] = 'awaiting_evaluation_agent'
                output.write_json('run.json', info)
                output.write_json('result.json', result)
                output.progress('执行 LLM Rubric 评分')
                score_rubric(case, bundle, result)
        except (OSError, ValueError, KeyError, AttributeError, TypeError, subprocess.SubprocessError) as exc:
            result.update(grading_status='error', grading_error_type=type(exc).__name__)
    if peer:
        # Offline regrading excludes the gap between capture and evaluation.
        capture_seconds = bundle['finished_at'] - bundle['started_at']
        result['bench_seconds'] = round(capture_seconds + (time.monotonic() - evaluation_start), 3)
    output.write_json('run.json', info)
    output.write_json('result.json', result)
    output.progress(f"{status}; grading={result['grading_status']}; score={result['score']}; {output.directory}")
    return result


def render_report(bundle, result):
    job = bundle['job']
    session = bundle['session']
    strategy = bundle.get('strategy', 'manager-worker')
    score = result['score']
    display_score = '未评分' if score is None else f"{score} / {result['max_score']}"
    lines = [
        '# BCN Bench 评测结果', '',
        f"- 案例：{job['case_id']}", f"- 模式：{strategy}",
        f"- 执行：{result['execution_status']}，评分：{result['grading_status']}，得分：{display_score}",
        '', '## 本轮任务', '', bundle.get('submitted_prompt') or job['prompt'],
        '', '## 执行记录', '',
    ]
    for role, member in bundle['members'].items():
        lines.append(f'- {role}：{member}')
    if bundle.get('group_id'):
        lines.append(f"- Group：{bundle['group_id']}")
    if bundle.get('session_id'):
        lines.append(f"- Session：{bundle['session_id']}")
    if session.get('status'):
        lines.append(f"- 归档会话状态：{session['status']}")
    if strategy == 'a2a' and bundle.get('receipt'):
        receipt = bundle['receipt']
        lines.append(f"- 直连请求：{receipt['sender']} → {receipt['target']}")
    if 'peer_cutoff_ms' in result:
        lines.append(f"- P2P 评测窗口截止（毫秒）：{result['peer_cutoff_ms']}")
        for key, label in [('delivery_seconds', '交付候选答复耗时'), ('observation_seconds', '观察时长'),
                           ('bench_seconds', '采集与评分总耗时')]:
            value = result.get(key)
            lines.append(f'- {label}：{value:.2f} 秒' if value is not None else f'- {label}：暂无')
        final = (result.get('peer_delivery') or {}).get('text', '')
    else:
        final = final_text(session)
    lines.extend(['', '## 收卷与评分', ''])
    if final:
        excerpt = final[:600] + ('…' if len(final) > 600 else '')
        lines.extend(['归档输出摘录', '', *('> ' + line for line in excerpt.splitlines()), ''])
    else:
        lines.append('- 归档中缺少最终输出。')
    if result['grading_status'] == 'skipped':
        lines.append(f"- 跳过评分。执行状态为 {result['execution_status']}，"
                     f"证据完整性为 {result['evidence_complete']}。")
    for key in ('execution_error', 'collection_error', 'grading_error_type'):
        if result.get(key):
            lines.append(f'- {key}：{result[key]}')
    for kind, scores in result['breakdown'].items():
        label = {'automated': '代码评分', 'llm_judge': '模型评分'}.get(kind, kind)
        lines.extend(f'- {label} / {name}：{value}' for name, value in scores.items())
    if result.get('notes'):
        lines.extend(['', '模型评分依据：' + result['notes']])
    lines.extend(['', '[评分明细](result.json) · [会话快照](evidence/session.json) · '
                  '[执行记录](artifacts/transcript.json)', ''])
    return '\n'.join(lines)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    run = commands.add_parser('run', help='沙箱内发题、收卷、评分并输出结果')
    run.add_argument('--strategy', choices=['solo', 'a2a', 'peer-to-peer', 'manager-worker'], default='manager-worker')
    run.add_argument('--members', help='JSON object: Case alias to BCS Bot ID')
    grade = commands.add_parser('evaluate', help='仅从归档重评，不重新建群')
    grade.add_argument('--capture', required=True, type=Path)
    for sub in (run, grade):
        sub.add_argument('--bench-dir', required=True)
        sub.add_argument('--report', action='store_true', help='从已计算结果生成 Markdown 报告')
        sub.add_argument('--output-dir', default='./bench-runs')
    args = parser.parse_args()
    output = FileOutput(args.output_dir)
    if args.command == 'run':
        _, job = prepare_case(args.bench_dir, args.strategy)
        if args.strategy == 'solo':
            if args.members:
                parser.error('Solo uses the sandbox engine and does not take --members')
            members = {job['entry_member']: job['entry_member']}
        elif args.members:
            members = json.loads(args.members)
        else:
            parser.error('--members is required for BCS strategies')
        output.progress(f'策略: {args.strategy}; 运行目录: {output.directory}')
        bundle = capture(job, members, output, SandboxCLI(), args.strategy)
    else:
        bundle = json.loads(args.capture.read_text())
    result = evaluate(args.bench_dir, bundle, output)
    if args.report:
        output.write_text('report.md', render_report(bundle, result))
        result['report_status'] = 'completed'
        output.write_json('result.json', result)
        output.progress(f"报告：{output.directory / 'report.md'}")
    return 0 if result['grading_status'] == 'completed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
