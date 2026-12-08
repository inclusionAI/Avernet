"""BCS Direct receipts, shared by the local runner and its consultation tool."""
import fcntl
import json
import os
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

if __package__:
    from .bcn import BcnAdapter
else:  # Launched by the isolated OpenClaw tool process.
    from bcn import BcnAdapter


def save(path, value):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False))
    tmp.replace(path)


@contextmanager
def locked(directory):
    with (directory / 'lock').open('a') as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        yield


def submit(directory, client, sender, target, message, call_id=None):
    with locked(directory):
        if (directory / 'closed').exists():
            raise RuntimeError('Direct submissions closed')
        previous = [json.loads(item.read_text()) for item in directory.glob('*.json')]
        if any(not item.get('run_id') for item in previous):
            raise RuntimeError('An earlier submission has no confirmed receipt')
        path = directory / (uuid.uuid4().hex + '.json')
        receipt = dict(sender=sender, target=target, call_id=call_id, question=message)
        save(path, receipt)  # Missing run_id means uncertain admission; never retry.
        args = ['chat', '--bot-uuid', target, '--message', message, '--detach']
        if call_id:
            for saved in previous:
                if saved.get('call_id') and saved['target'] == target and saved.get('session_id'):
                    args.extend(['--session-id', saved['session_id']])
                    break
        ack = client.call(*args)
        if not (ack.get('submitted') is True and ack.get('bot_uuid') == target
                and all(isinstance(ack.get(k), str) and ack[k] for k in ('session_id', 'run_id'))):
            raise ValueError('Unconfirmed BCS chat admission')
        receipt.update(run_id=ack['run_id'], session_id=ack['session_id'])
        save(path, receipt)
        return receipt


def status(client, receipt, timeout=5):
    data = client.call('chat-run', 'status', '--run-id', receipt['run_id'], timeout=timeout)
    for key, expected in [('run_id', receipt['run_id']), ('session_id', receipt['session_id']),
                          ('bot_uuid', receipt['target']), ('from_bot_id', receipt['sender'])]:
        if data.get(key) != expected:
            raise ValueError('Foreign BCS chat status: ' + key)
    return data


def answer(data):
    text = (data.get('response') or {}).get('content')
    if (data.get('state') == 'completed' and data.get('is_terminal') is True
            and not data.get('error_message') and data.get('content_truncated') is False
            and isinstance(text, str) and text.strip()):
        return text
    return ''


def consult(directory, call_id, alias, question):
    settings = json.loads((directory / 'settings').read_text())
    target = settings['peers'][alias]
    if not question.strip() or target == settings['entry']:
        raise ValueError('Expected question and a teammate')
    client = BcnAdapter(settings['binary'], settings['url'], os.environ)
    receipt = submit(directory, client, settings['entry'], target, question, call_id)
    while time.time() < settings['deadline']:
        data = status(client, receipt)
        if data.get('is_terminal'):
            text = answer(data)
            if not text:
                raise RuntimeError('Consultation has no complete response')
            return {'run_id': receipt['run_id'], 'answer': text}
        time.sleep(.5)
    raise TimeoutError('Bench deadline exceeded')


if __name__ == '__main__':
    print(json.dumps(consult(Path(os.environ['BENCH_DIRECT_DIR']), *sys.argv[1:]), ensure_ascii=False))
