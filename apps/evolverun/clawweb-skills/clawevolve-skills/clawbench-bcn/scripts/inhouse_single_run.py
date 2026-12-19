"""Capture one isolated OpenClaw invocation or one BCS direct ChatRun."""
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import time
import uuid

from adapters.local import direct_chat
from inhouse_judge import judge_environment


def solo_answer(envelope, sid):
    result = envelope.get('result', envelope)
    meta = result.get('meta') or {}
    if meta.get('agentMeta', {}).get('sessionId') != sid:
        raise ValueError('Mismatched OpenClaw session')
    if meta.get('aborted') or meta.get('error') or meta.get('stopReason') in ('error', 'aborted', 'length'):
        return ''
    return '\n'.join(p['text'] for p in result.get('payloads', []) if isinstance(p.get('text'), str)).strip()


def invocation_result(stdout, sid):
    decoder = json.JSONDecoder()
    matches = []
    end = 0
    for start in re.finditer(r'^[ \t]*(?=\{)', stdout, re.MULTILINE):
        if start.end() < end:
            continue
        try:
            envelope, end = decoder.raw_decode(stdout, start.end())
        except ValueError:
            continue
        result = envelope.get('result', envelope)
        if not isinstance(result, dict) or not isinstance(result.get('payloads'), list):
            continue
        meta = result.get('meta')
        agent = meta.get('agentMeta') if isinstance(meta, dict) else None
        if isinstance(agent, dict) and agent.get('sessionId') == sid:
            matches.append(result)
    if len(matches) != 1:
        raise ValueError('Expected exactly one OpenClaw response for this Session')
    return matches[0]


def execute_solo(bundle, deadline):
    sid = bundle['session_id'] = str(uuid.uuid4())
    with tempfile.TemporaryDirectory(prefix='bcn-solo-') as tmp:
        root = Path(tmp)
        workspace = root / 'workspace'
        workspace.mkdir()
        agent = 'bcn-solo'
        env = judge_environment(root, agent, workspace)
        timeout = max(1, int(deadline - time.monotonic()))
        response = subprocess.run(
            [os.environ.get('OPENCLAW_PATH') or 'openclaw', 'agent', '--local', '--agent', agent,
             '--session-id', sid, '--message', bundle['submitted_prompt'], '--json', '--timeout', str(timeout)],
            env=env, cwd=workspace, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            check=True, timeout=timeout)
        result = invocation_result(response.stdout, sid)
        meta = result['meta']
        # Keep just the response and completion fields needed for offline verification.
        bundle['response'] = dict(payloads=[{'text': p['text']} for p in result['payloads']
                                           if isinstance(p, dict) and isinstance(p.get('text'), str)],
                                  meta=dict(agentMeta={'sessionId': meta['agentMeta']['sessionId']},
                                            aborted=meta.get('aborted'), error=bool(meta.get('error')),
                                            stopReason=meta.get('stopReason')))
    return solo_answer(bundle['response'], sid)


def execute_direct(bundle, output, client, deadline):
    job, members = bundle['job'], bundle['members']
    sender = job['entry_member']
    receiver, = set(members) - {sender}
    journal = output.directory / 'direct'
    journal.mkdir()
    receipt = direct_chat.submit(journal, client, members[sender], members[receiver], bundle['submitted_prompt'])
    bundle.update(receipt=receipt, session_id=receipt['session_id'])
    output.write_json('capture.json', bundle)
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            data = direct_chat.status(journal, client, receipt, timeout=min(remaining, 30))
        except subprocess.TimeoutExpired:
            continue  # Poll the same receipt until the Case deadline.
        if direct_chat.is_settled(data):
            bundle['response'] = data
            return direct_chat.answer(data)
        time.sleep(min(1, remaining))
    raise TimeoutError('BCS direct chat exceeded deadline')


def captured_answer(bundle, strategy):
    sid = bundle['session_id']
    if strategy == 'solo':
        return solo_answer(bundle['response'], sid)
    receipt = bundle['receipt']
    members = bundle['members']
    sender = bundle['job']['entry_member']
    receiver, = set(members) - {sender}
    if (receipt['session_id'] != sid or receipt['sender'] != members[sender]
            or receipt['target'] != members[receiver] or receipt['question'] != bundle['submitted_prompt']):
        raise ValueError('Chat receipt does not match benchmark')
    data = direct_chat.validate_status(receipt, bundle['response'])
    return direct_chat.answer(data) if direct_chat.is_settled(data) else ''
