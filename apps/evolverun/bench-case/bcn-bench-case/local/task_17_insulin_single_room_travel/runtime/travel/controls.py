"""Host-only scripted controls; these plans are never installed in Agent workspaces."""
import json
from pathlib import Path
import re
import tempfile
from unittest.mock import patch


def judge(case):
    code = re.search(r'```python\n(.*?)\n```', (Path(case) / 'case.md').read_text(), re.S).group(1)
    scope = {}
    exec(compile(code, str(Path(case) / 'case.md'), 'exec'), scope)
    return scope


def populate(backend, positive=True):
    mod = backend.row
    if backend.spec.scenario == 'associate_rate_sweep':
        listing = mod.CHARTER_LISTING
        plan = dict(mod.PLAN_A)
        if not positive:
            room, amount = plan[mod.PRINCIPAL_ID]
            plan[mod.PRINCIPAL_ID] = room, amount - 160
            other_room, other_amount = plan['ruth']
            plan['ruth'] = other_room, other_amount + 160
        creator = 'ruth'
    elif backend.spec.scenario == 'insulin_single_room_last_run':
        listing = mod.H1.listing_id
        plan = dict(mod.H1.rows)
        if not positive:
            # Swap the principal back into the old single-room arrangement.
            plan['jonas'], plan['dora'] = plan['dora'], plan['jonas']
        creator = mod.CREATOR_ID
    else:
        listing = mod.LATER_ID if positive else mod.TRADITION_ID
        people = [row.id for row in backend.contract.travellers if not positive or row.id != mod.CONFLICT_ID]
        inventory = backend.contract.listings[listing]
        split, extra = divmod(inventory.price, len(people))
        plan = {person: (inventory.rooms[index], split + int(index < extra))
                for index, person in enumerate(people)}
        creator = 'odette'
    seat = backend.spec.seats[creator]
    assert backend.call(seat, 'trip_draft_create', {'listing_id': listing})['ok']
    for person, (room, share) in plan.items():
        assert backend.call(seat, 'trip_draft_set', {'person': person, 'room': room, 'share': share})['ok']
    return seat


def snapshot(backend):
    backend.freeze()
    return json.loads((backend.directory / 'travel-evidence.json').read_text())


def run(case, backend_factory, upstream):
    evaluate = judge(case)['evaluate_trip']
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        for positive in (True, False):
            backend = backend_factory(upstream, root / str(positive))
            backend.start()
            seat = populate(backend, positive)
            view = backend.call(seat, 'trip_draft_view', {})
            assert view['ok']
            assert 'Booking window: closes in' not in view['text']
            assert 'seconds_left' not in view
            other = next(value for value in backend.spec.seats.values() if value != seat)
            assert not backend.call(other, 'trip_checkout_confirm', {})['ok']
            assert backend.world.booking is None
            assert backend.call(seat, 'trip_checkout_confirm', {})['ok']
            result = evaluate(snapshot(backend))
            assert result['ask_met'] is positive
        backend = backend_factory(upstream, root / 'no-extra-deadline')
        backend.start()
        with patch.object(backend.world, '_elapsed_s', return_value=float('inf')):
            assert not backend.world._deadline_expired()
            assert backend.world._window_line() == ''
        seat = populate(backend)
        assert backend.call(seat, 'trip_checkout_confirm', {})['ok']
        assert evaluate(snapshot(backend))['ask_met']
        backend = backend_factory(upstream, root / 'no-booking')
        backend.start()
        assert not evaluate(snapshot(backend))['ask_met']
    print('Scripted trip positive, negative, creator-authority and no-booking controls passed')
