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
