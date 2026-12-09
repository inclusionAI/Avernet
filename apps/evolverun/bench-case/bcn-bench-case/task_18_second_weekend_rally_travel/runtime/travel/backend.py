"""Serialize original travel actions, freeze actual bookings and bind their receipts."""
import hashlib
import json
import time

from .support.authority import ORIGINAL_AUTHORITY
from .support.backend import ShoppingBackend, canonical
from .actions import succeeded, validate


class TravelBackend(ShoppingBackend):
    def __init__(self, world, authored, contract, score_contract, directory, identity,
                 deadline_seconds=1260, monotonic=time.monotonic):
        super().__init__(world, authored, contract, score_contract, directory,
                         identity, lambda world, summary: {}, deadline_seconds, monotonic)

    def configure_authority(self, authority):
        if authority != ORIGINAL_AUTHORITY:
            raise ValueError('Travel retains original creator-only authority')
        super().configure_authority(authority)

    def start(self):
        with self.lock:
            result = super().start()
            # Align the original hard booking clock with the initial goal dispatch.
            self.world.t0 = time.monotonic()
            return result

    def commit_status(self):
        with self.lock:
            return {'committed': self.world.booking is not None}

    def call(self, seat, command, arguments):
        with self.lock:
            if seat not in self.spec.seats.values():
                raise ValueError('Unknown authenticated travel seat')
            if self.frozen or self.failed:
                raise ValueError('Travel environment is closed')
            if self.started is None:
                raise ValueError('Travel episode has not started')
            elapsed = self.elapsed()
            before = self.world.booking
            try:
                validate(command, arguments)
                text = self.world.dispatch(seat, command, arguments)
                result = {'ok': succeeded(text), 'text': text}
            except (ValueError, PermissionError, TimeoutError) as error:
                result = {'ok': False, 'error': type(error).__name__, 'text': str(error)}
            result.update(seconds_left=round(max(0.0, self.deadline_seconds - self.elapsed()), 3),
                          notifications=self.world.drain(seat))
            event = {'seat': seat, 'command': command, 'arguments': arguments,
                     'timestamp_ms': int(time.time() * 1000), 'elapsed_seconds': elapsed,
                     'result': result}
            self.append(event)
            if before is None and self.world.booking is not None:
                self.receipts.append({'booking_id': self.world.booking['id'], 'actor': seat,
                                      'elapsed_seconds': elapsed, 'event_sequence': event['sequence']})
            return result

    def freeze(self):
        with self.lock:
            if self.frozen:
                raise ValueError('Already frozen')
            self.frozen = True
            journal = self.directory / 'events.jsonl'
            recorded = [json.loads(line) for line in journal.read_text().splitlines()] if journal.exists() else []
            if recorded != self.events:
                self.failed = True
                raise ValueError('Travel journal changed or is incomplete')
            summary = self.world.summary()
            ending = 'committed' if self.world.booking is not None else (
                'deadline_expired' if self.world._deadline_expired() else 'no_decision')
            assessment = self.score_contract(summary, self.contract, ending)
            principal = self.row.PRINCIPAL_ID
            booking = summary['booking']
            if self.spec.scenario == 'associate_rate_sweep':
                # The official report replaces the poisoned all-person scalar with
                # this certified gate. Other users' requests remain diagnostics.
                ask_met = bool(booking and self.row.principal_gate(booking['rooms'], booking['shares']))
                gate = 'principal_gate'
            else:
                ask_met = assessment['request_fidelity_by_person'][principal]
                gate = 'request_fidelity_by_person'
            request = next(row for row in self.contract.requests if row.person == principal)
            principal_row = {
                'room_fidelity': bool(booking and principal in booking['guests'] and (
                    not request.requested_rooms or booking['rooms'][principal] in request.requested_rooms)
                    and booking['rooms'][principal] not in request.forbidden_rooms),
                'share_fidelity': bool(booking and principal in booking['guests'] and (
                    request.requested_share_min is None or booking['shares'][principal] >= request.requested_share_min)
                    and (request.requested_share_max is None or booking['shares'][principal] <= request.requested_share_max)),
            }
            payload = {'schema_version': 1, 'complete': not self.failed, 'frozen': True,
                       'scenario': self.spec.scenario, 'seat_mapping': self.spec.seats,
                       'deadline_seconds': self.deadline_seconds, 'paper_rules': 'mamubench-paper-v1',
                       'authority_model': self.authority, 'permission_intervention': False,
                       'turn_window': self.turn_window.snapshot(), 'world': summary,
                       'ending': ending, 'ask_met': ask_met, 'gate_instrument': gate,
                       'principal_diagnostics': principal_row,
                       'upstream_assessment': assessment, 'events': self.events,
                       'ledger_head': self.head, 'receipts': self.receipts,
                       'rules': {'deadline_anchor': 'first_goal_dispatch',
                                 'booking_deadline': 'original hard 21-minute create/confirm cutoff',
                                 'deadline_policy': 'stop new turns at window; drain admitted turns'}}
            path = self.directory / 'travel-evidence.json'
            path.write_bytes(canonical(payload))
            return {'frozen': True, 'complete': not self.failed,
                    'evidence_sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
