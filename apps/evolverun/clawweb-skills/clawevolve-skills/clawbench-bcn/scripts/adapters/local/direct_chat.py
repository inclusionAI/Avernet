"""BCS Direct receipts, shared by the local runner and its consultation tool."""
import fcntl
import hashlib
import json
import os
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from subprocess import TimeoutExpired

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


def terminal_path(directory, run_id):
    return directory / 'terminal-status' / (hashlib.sha256(run_id.encode()).hexdigest() + '.json')


def check_wait_cycle(directory, previous, sender, target):
    # Admission and terminal snapshot publication share the journal lock.
    waiting = {}
    for call in previous:
        if call.get('call_id') and not terminal_path(directory, call['run_id']).exists():
            waiting.setdefault(call['sender'], set()).add(call['target'])
    pending, seen = [target], set()
    while pending:
        bot = pending.pop()
        if bot == sender:
            raise ValueError('Consultation would create a wait cycle')
        if bot not in seen:
            seen.add(bot)
            pending.extend(waiting.get(bot, ()))


def submit(directory, client, sender, target, message, call_id=None, *, deadline=None):
    with locked(directory):
        if (directory / 'closed').exists():
            raise RuntimeError('Direct submissions closed')
        previous = [json.loads(item.read_text()) for item in directory.glob('*.json')]
        if any(not item.get('run_id') for item in previous):
            raise RuntimeError('An earlier submission has no confirmed receipt')
        if call_id:
            check_wait_cycle(directory, previous, sender, target)
        if deadline is not None and time.time() >= deadline:
            raise TimeoutError('Bench deadline exceeded')
        path = directory / (uuid.uuid4().hex + '.json')
        receipt = dict(sender=sender, target=target, call_id=call_id, question=message)
        save(path, receipt)  # Missing run_id means uncertain admission; never retry.
        args = ['chat', '--bot-uuid', target, '--message', message, '--detach']
        if call_id:
            # BCS can generate a session ID from a display name that its explicit-ID
            # validator rejects on reuse. Choose a short ASCII ID before the first call.
            scope = json.dumps([str(directory.resolve()), sender, target], ensure_ascii=True)
            session_id = 'bench-direct:' + hashlib.sha256(scope.encode()).hexdigest()
            args.extend(['--session-id', session_id])
        if deadline is None:
            ack = client.call(*args)
        else:
            ack = client.call(*args, timeout=max(.1, min(30, deadline - time.time())))
        if not (isinstance(ack, dict) and ack.get('submitted') is True and ack.get('bot_uuid') == target
                and all(isinstance(ack.get(k), str) and ack[k] for k in ('session_id', 'run_id'))
                and (not call_id or ack['session_id'] == session_id)):
            raise ValueError('Unconfirmed BCS chat admission')
        receipt.update(run_id=ack['run_id'], session_id=ack['session_id'])
        save(path, receipt)
        return receipt


def validate_status(receipt, data):
    if not isinstance(data, dict):
        raise ValueError('Invalid BCS chat status')
    for key, expected in [('run_id', receipt['run_id']), ('session_id', receipt['session_id']),
                          ('bot_uuid', receipt['target']), ('from_bot_id', receipt['sender'])]:
        if data.get(key) != expected:
            raise ValueError('Foreign BCS chat status: ' + key)
    return data


def is_settled(data):
    delivery = (data.get('delivery') or {}).get('status')
    return (data.get('is_terminal') is True and data.get('state') in ('completed', 'failed', 'cancelled')
            and delivery in (None, 'completed', 'failed', 'cancelled', 'expired',
                             'rejected_capacity', 'consumed', 'discarded_context'))


def status(directory, client, receipt, timeout=5):
    # Keep verified terminal status out of the submission journal. A missing
    # admission receipt must still block resubmission and clean shutdown.
    run_id = receipt['run_id']
    path = terminal_path(directory, run_id)

    def snapshot():
        data = validate_status(receipt, json.loads(path.read_text()))
        if not is_settled(data):
            raise ValueError('Saved BCS chat status is not settled')
        return data

    if path.exists():
        return snapshot()
    try:
        data = validate_status(receipt, client.call('chat-run', 'status', '--run-id', run_id, timeout=timeout))
    except (RuntimeError, TimeoutExpired):
        # Another status reader may have saved the terminal response while
        # the server was answering this request or evicting that run.
        if path.exists():
            return snapshot()
        raise
    if is_settled(data):
        with locked(directory):
            if path.exists():
                return snapshot()
            path.parent.mkdir(exist_ok=True)
            save(path, data)
    return data


def answer(data):
    response = data.get('response')
    text = response.get('content') if isinstance(response, dict) else None
    if (data.get('state') == 'completed' and data.get('is_terminal') is True
            and not data.get('error_message') and data.get('content_truncated') is False
            and isinstance(text, str) and text.strip()):
        return text
    return ''


def consult(directory, call_id, alias, question):
    settings = json.loads((directory / 'settings').read_text())
    profile = Path(os.environ['BOT_DATA_DIR'])
    sender = json.loads((profile / '.bcs/session.json').read_text())['bot_uuid']
    target = settings['members'].get(alias)
    if (not call_id or not target or not question.strip() or target == sender
            or sender not in settings['members'].values()):
        raise ValueError('Expected question and a teammate')
    if time.time() >= settings['deadline']:
        raise TimeoutError('Bench deadline exceeded')
    client = BcnAdapter(settings['binary'], settings['url'], os.environ)
    receipt = submit(directory, client, sender, target, question, call_id, deadline=settings['deadline'])
    while time.time() < settings['deadline']:
        data = status(directory, client, receipt)
        if data.get('is_terminal'):
            text = answer(data)
            if not text:
                raise RuntimeError('Consultation has no complete response')
            return {'run_id': receipt['run_id'], 'answer': text}
        time.sleep(.5)
    raise TimeoutError('Bench deadline exceeded')


if __name__ == '__main__':
    directory_path, operation, *args = sys.argv[1:]
    directory = Path(directory_path)
    if operation != 'consult' or len(args) != 3:
        raise ValueError('Expected consult with a call ID, teammate and question')
    print(json.dumps(consult(directory, *args), ensure_ascii=False))
