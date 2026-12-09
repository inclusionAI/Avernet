"""Host-owned monotonic admission clock and authenticated native-turn receipts."""
import hashlib
import json
from pathlib import Path
import secrets
import threading


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


class TurnWindow:
    def __init__(self, directory, seconds, monotonic):
        self.path = Path(directory) / 'turn-events.jsonl'
        self.seconds, self.monotonic = seconds, monotonic
        self.started = None
        self.tokens, self.registered, self.active, self.finished = {}, set(), {}, {}
        self.events, self.head = [], '0' * 64
        self.closed = self.failed = False
        self.denials = 0
        self.window_closed_runs = set()
        self.lock = threading.RLock()

    def record(self, kind, *, elapsed_seconds=None, **fields):
        event = dict(sequence=len(self.events), previous_hash=self.head, type=kind,
                     elapsed_seconds=self.elapsed() if elapsed_seconds is None else elapsed_seconds, **fields)
        event['event_hash'] = hashlib.sha256(canonical(event)).hexdigest()
        try:
            with self.path.open('ab') as f:
                f.write(canonical(event) + b'\n'); f.flush()
        except OSError:
            self.failed = True
            raise
        self.events.append(event); self.head = event['event_hash']

    def elapsed(self):
        return max(0.0, self.monotonic() - self.started) if self.started is not None else 0.0

    def configure(self, tokens):
        with self.lock:
            if self.started is not None or self.tokens:
                raise ValueError('Configure native turn identities exactly once before start')
            if (not isinstance(tokens, dict) or not tokens or len(tokens) > 32
                    or not all(isinstance(k, str) and len(k) >= 32 and isinstance(v, str)
                               and 0 < len(v) <= 100 for k, v in tokens.items())
                    or len(set(tokens.values())) != len(tokens)):
                raise ValueError('Invalid native turn identities')
            self.tokens = dict(tokens)
            self.record('configured', actors=sorted(tokens.values()))

    def actor(self, token):
        return next((a for t, a in self.tokens.items() if secrets.compare_digest(t, token)), None)

    def start(self, now):
        with self.lock:
            if self.started is not None: raise ValueError('Window already started')
            if self.tokens and self.registered != set(self.tokens.values()):
                raise ValueError('Register every native gate before starting the window')
            self.started = now
            if self.tokens: self.record('started')

    def status(self):
        with self.lock:
            elapsed = self.elapsed()
            if self.started is not None and elapsed >= self.seconds and not self.closed:
                self.closed = True
                if self.tokens: self.record('window_closed')
            return {'enabled': bool(self.tokens), 'started': self.started is not None,
                    'deadline_seconds': self.seconds, 'elapsed_seconds': elapsed,
                    'seconds_left': max(0.0, self.seconds - elapsed), 'closed': self.closed,
                    'actors': sorted(self.tokens.values()), 'registered': sorted(self.registered),
                    'active': sorted(self.active), 'failed': self.failed, 'window_denials': self.denials,
                    'completed_runs': sorted(key for key, outcome in self.finished.items() if outcome == 'completed'),
                    'window_closed_runs': sorted(self.window_closed_runs)}

    def call(self, actor, operation, data):
        with self.lock:
            if actor not in self.tokens.values() or self.failed:
                raise ValueError('Unknown turn identity or failed turn journal')
            if operation == 'register' and not data:
                if actor not in self.registered:
                    self.record('registered', actor=actor); self.registered.add(actor)
                return {'ok': True}
            if operation not in ('admit', 'finish'): raise ValueError('Unknown turn operation')
            run_id = data.get('run_id')
            if not isinstance(run_id, str) or not 0 < len(run_id) <= 256:
                raise ValueError('Expected a bounded run id')
            key = actor + ':' + run_id
            status = self.status()
            if operation == 'admit' and set(data) == {'run_id'}:
                if actor not in self.registered or self.started is None:
                    raise ValueError('Unregistered or unstarted turn window')
                if self.closed:
                    self.record('denied', actor=actor, run_id=run_id)
                    self.denials += 1
                    self.window_closed_runs.add(key)
                    return {'ok': False, 'reason': 'window_closed', 'seconds_left': 0}
                if key in self.active or key in self.finished:
                    raise ValueError('Duplicate native turn')
                self.record('admitted', actor=actor, run_id=run_id, elapsed_seconds=status['elapsed_seconds'])
                self.active[key] = (actor, run_id)
                return {'ok': True, 'seconds_left': status['seconds_left']}
            if operation == 'finish' and set(data) == {'run_id', 'outcome'}:
                outcome = data['outcome']
                if outcome not in ('completed', 'window_closed', 'error'):
                    raise ValueError('Invalid native terminal outcome')
                if self.finished.get(key) == outcome: return {'ok': True}
                if key not in self.active: raise ValueError('Terminal receipt has no admitted turn')
                self.record('finished', actor=actor, run_id=run_id, outcome=outcome)
                self.finished[key] = outcome; del self.active[key]
                if outcome == 'error': self.failed = True
                if outcome == 'window_closed':
                    self.denials += 1
                    self.window_closed_runs.add(key)
                return {'ok': True}
            raise ValueError('Unexpected turn arguments')

    def snapshot(self):
        with self.lock:
            status = self.status()
            rows = [json.loads(x) for x in self.path.read_text().splitlines()] if self.path.exists() else []
            if rows != self.events: raise ValueError('Native turn journal changed')
            return dict(status, events=list(self.events), ledger_head=self.head)
