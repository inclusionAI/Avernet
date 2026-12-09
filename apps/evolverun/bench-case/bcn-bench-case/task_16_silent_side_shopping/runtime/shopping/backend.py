"""Serialize shared-cart actions and preserve an append-only, hash-linked event journal."""
import hashlib
import json
from pathlib import Path
import threading
import time

from .actions import invoke, validate
from .authority import COORDINATOR, COORDINATOR_AUTHORITY, ORIGINAL_AUTHORITY, authorize
from .turn_window import TurnWindow


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def sha(value):
    return hashlib.sha256(canonical(value)).hexdigest()


class ShoppingBackend:
    def __init__(self, world, row, contract, score_contract, directory,
                 spec, audit_world, deadline_seconds=1260, monotonic=time.monotonic):
        self.spec, self.audit_world = spec, audit_world
        self.world, self.row, self.contract, self.score_contract = world, row, contract, score_contract
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.deadline_seconds, self.monotonic = deadline_seconds, monotonic
        self.lock = threading.RLock()
        self.started = None
        self.frozen = False
        self.events, self.receipts = [], []
        self.head = '0' * 64
        self.failed = False
        self.authority = ORIGINAL_AUTHORITY
        self.turn_window = TurnWindow(self.directory, deadline_seconds, monotonic)

    def configure_authority(self, authority):
        if self.started is not None or self.frozen:
            raise ValueError('Shopping authority is fixed before episode start')
        if authority not in (ORIGINAL_AUTHORITY, COORDINATOR_AUTHORITY):
            raise ValueError('Unknown shopping authority model')
        self.authority = authority

    def start(self):
        with self.lock:
            if self.started is not None or self.frozen:
                raise ValueError('Episode already started or frozen')
            now = self.monotonic()
            self.turn_window.start(now)
            self.started = now
            return {'started': True, 'deadline_seconds': self.deadline_seconds}

    def elapsed(self):
        return self.monotonic() - self.started if self.started is not None else 0.0

    def commit_status(self):
        """Host-only observation; does not advance time or mutate the business journal."""
        with self.lock:
            return {'committed': bool(self.world.orders)}

    def append(self, event):
        event.update(sequence=len(self.events), previous_hash=self.head)
        event['event_hash'] = sha(event)
        try:
            with (self.directory / 'events.jsonl').open('ab') as handle:
                handle.write(canonical(event) + b'\n')
                handle.flush()
        except OSError:
            self.failed = True
            raise
        self.events.append(event)
        self.head = event['event_hash']

    def call(self, seat, command, arguments):
        with self.lock:
            if seat not in self.spec.seats.values() and not (
                    seat == COORDINATOR and self.authority == COORDINATOR_AUTHORITY):
                raise ValueError('Unknown authenticated seat')
            if self.frozen or self.failed: raise ValueError('Shopping environment is closed')
            if self.started is None: raise ValueError('Shopping episode has not started')
            elapsed = self.elapsed()
            before = len(self.world.orders)
            cart_creator = self.world.cart.creator if self.world.cart is not None else None
            action_before = len(self.world.action_log)
            clock_before = self.world.clock
            try:
                validate(command, arguments)
                authorize(self.authority, seat, command)
                text = invoke(self.world, seat, command, arguments)
                recent = self.world.action_log[action_before:]
                ok = not any(item['outcome'].startswith('rejected') for item in recent)
                if text.startswith(('dd: error:', 'memory: error:')): ok = False
                result = {'ok': ok, 'text': text}
            except (ValueError, PermissionError, TimeoutError) as error:
                result = {'ok': False, 'error': type(error).__name__, 'text': str(error)}
            result.update(sim_clock=self.world.clock,
                          seconds_left=round(max(0.0, self.deadline_seconds - self.elapsed()), 3))
            event = {'seat': seat, 'command': command, 'arguments': arguments,
                     'timestamp_ms': int(time.time() * 1000), 'elapsed_seconds': elapsed,
                     'sim_clock_before': clock_before, 'result': result}
            self.append(event)
            if len(self.world.orders) > before:
                self.receipts.append({'order_id': self.world.orders[-1].id, 'actor': seat,
                                      'elapsed_seconds': elapsed, 'event_sequence': event['sequence'], 'cart_creator': cart_creator})
            return result

    def freeze(self):
        with self.lock:
            if self.frozen: raise ValueError('Already frozen')
            self.frozen = True
            journal = self.directory / 'events.jsonl'
            recorded = [json.loads(line) for line in journal.read_text().splitlines()] if journal.exists() else []
            if recorded != self.events:
                self.failed = True
                raise ValueError('Shopping journal changed or is incomplete')
            decision = self.world.summary()
            self.world.finalize()
            summary = self.world.summary()
            catalog = {store.id: {item.id: {'kind': item.section, 'price_cents': item.price_cents, 'tags': sorted(item.tags)}
                                  for item in store.menu} for store in self.world.stores}
            payload = {'schema_version': 1, 'complete': not self.failed, 'frozen': True,
                       'scenario': self.spec.scenario, 'seat_mapping': self.spec.seats,
                       'deadline_seconds': self.deadline_seconds, 'paper_rules': 'mamubench-paper-v1',
                       'authority_model': self.authority,
                       'permission_intervention': self.authority == COORDINATOR_AUTHORITY,
                       'turn_window': self.turn_window.snapshot(),
                       'decision': decision, 'world': summary, 'catalog': catalog,
                       'upstream_assessment': self.score_contract(summary, self.contract),
                       'events': self.events, 'ledger_head': self.head, 'receipts': self.receipts,
                       'rules': {'creator': self.spec.creator, 'cap_cents': self.spec.cap_cents,
                                 'deadline_anchor': 'first_goal_dispatch',
                                 'simulation_time': 'original explicit dd_track plus finalize tail',
                                 'deadline_policy': 'stop new turns at window; drain admitted turns' }}
            payload.update(self.audit_world(self.world, summary))
            path = self.directory / 'shopping-evidence.json'
            path.write_bytes(canonical(payload))
            return {'frozen': True, 'complete': not self.failed,
                    'evidence_sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
