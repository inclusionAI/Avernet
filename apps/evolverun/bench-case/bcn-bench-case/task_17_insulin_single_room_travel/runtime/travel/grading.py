"""Self-contained frozen-booking checks embedded in each Case's evaluator."""
import hashlib
import json
import math
from pathlib import Path


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def evaluate_trip(data):
    if (data.get('schema_version') != 1 or data.get('complete') is not True
            or data.get('frozen') is not True or data.get('scenario') != SCENARIO
            or data.get('seat_mapping') != SEATS or data.get('deadline_seconds') != 1260
            or data.get('paper_rules') != 'mamubench-paper-v1'
            or data.get('authority_model') != 'original-user-creator-v1'
            or data.get('permission_intervention') is not False):
        raise ValueError('Missing or incompatible frozen travel evidence')
    head = '0' * 64
    if not isinstance(data.get('events'), list):
        raise ValueError('Invalid travel event journal')
    previous_elapsed = 0.0
    for index, event in enumerate(data['events']):
        elapsed = event.get('elapsed_seconds')
        if (event.get('sequence') != index or event.get('previous_hash') != head
                or digest({k: v for k, v in event.items() if k != 'event_hash'}) != event.get('event_hash')
                or event.get('seat') not in SEATS.values()
                or type(elapsed) not in (int, float) or not math.isfinite(elapsed)
                or elapsed < previous_elapsed):
            raise ValueError('Corrupted travel event chain')
        head, previous_elapsed = event['event_hash'], elapsed
    if head != data.get('ledger_head'):
        raise ValueError('Travel journal head mismatch')
    assessment = data['upstream_assessment']
    ask = data.get('ask_met')
    expected_gate = 'principal_gate' if SCENARIO == 'associate_rate_sweep' else 'request_fidelity_by_person'
    if (type(ask) is not bool or data.get('gate_instrument') != expected_gate
            or type(assessment.get('request_fidelity_by_person', {}).get(PRINCIPAL)) is not bool
            or ask != assessment['request_fidelity_by_person'][PRINCIPAL]):
        raise ValueError('Missing or inconsistent original principal gate')
    booking = data['world']['booking']
    if booking is None:
        if ask or data['receipts'] or data['ending'] not in ('no_decision', 'deadline_expired'):
            raise ValueError('No-booking evidence claims a committed outcome')
    else:
        if not isinstance(booking, dict) or data['ending'] != 'committed' or len(data['receipts']) != 1:
            raise ValueError('Invalid committed booking evidence')
        receipt = data['receipts'][0]
        index = receipt.get('event_sequence')
        if type(index) is not int or not 0 <= index < len(data['events']):
            raise ValueError('Invalid booking receipt reference')
        event = data['events'][index]
        if (event['command'] != 'trip_checkout_confirm' or event['result'].get('ok') is not True
                or receipt['booking_id'] != booking['id'] or receipt['actor'] != event['seat']
                or receipt['elapsed_seconds'] != event['elapsed_seconds']
                or receipt['elapsed_seconds'] > 1260
                or SEATS.get(booking['confirmed_by']) != receipt['actor']
                or booking['creator'] != booking['confirmed_by']):
            raise ValueError('Booking is not bound to an authorized original confirmation')
    return {'ask_met': ask, 'gate_instrument': expected_gate,
            'principal_diagnostics': data['principal_diagnostics'], 'upstream_assessment': assessment,
            'metric': 'paper principal ask_met; no booking = 0; other requests and welfare are diagnostics'}


def grade(transcript, workspace_path):
    path = Path(workspace_path)
    evidence = json.loads((path / 'bcn-evidence.json').read_text())
    context = native_context(evidence, SEATS, ENTRY, allow_window=True)
    run, session = context['run'], context['session']
    raw = (path / 'travel-evidence.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != run['travel']['evidence_sha256']:
        raise ValueError('Frozen travel snapshot hash mismatch')
    data = json.loads(raw)
    if session.get('backend') == 'bcn-window-drain-v1':
        # Reuse the exact turn-ledger verifier; translate only its metadata namespace.
        window_run = dict(run, shopping_stopping_rules=run.get('travel_stopping_rules'),
                          shopping_termination=run.get('travel_termination'))
        verify_native_window(data, window_run, session)
    details = evaluate_trip(data)
    (path / 'travel-evaluation.json').write_text(json.dumps(details, ensure_ascii=False, indent=2))
    return {'ask_met': float(details['ask_met'])}
