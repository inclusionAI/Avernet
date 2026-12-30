"""Live POST /groups validation before the Caller fixture creates its first Bot."""

from typing import Callable


def check_group_create_contracts(request: Callable[..., dict]) -> None:
    card = {'type': 'card', 'component': 'notice'}
    panel = {'type': 'panel', 'component': 'details'}
    inline = {'event_subscriptions': [{
        'name': 'example', 'event_filters': ['message.created'],
        'sink': {'type': 'webhook', 'url': 'https://example.invalid/events'},
    }]}
    machine = dict(inline, driver_bot='one', group_strategy='state_machine')
    dm = {'group_kind': 'dm'}
    targets = [{'bot_uuid': 'one'}, {'bot_uuid': 'two'}]
    empty = 'must not be empty'
    unknown = 'unsupported template variable'
    component = 'opening_message.component'
    no_session = 'create_initial_session=false'
    missing_driver = 'driver_bot is required'
    opening_cases = [
        ('empty text', '', empty),
        ('blank text', ' \t\n', empty),
        ('UTF-8 byte limit', '界' * 21846, '65536-byte limit'),
        ('escaped JSON limit', '"' * 32767, 'persistence limit'),
        ('unknown variable', '{{bcs.group_id}} {{bcs.other}}', unknown),
        ('unclosed variable', '{{bcs.session_id', 'unterminated'),
        ('run variable in chat', '{{bcs.run_id}}', unknown),
        ('empty component', dict(card, component=''), component),
        ('component byte limit', dict(card, component='界' * 86), component),
        ('component whitespace', dict(card, component='a b'), component),
        ('component control', dict(card, component='a\x00b'), component),
        ('component markup', dict(card, component='<a>'), component),
        ('card with tab', dict(card, tab={'title': 'title'}), 'tab is not supported'),
        ('nested parameter', dict(panel, params={'rows': [True, 1, None, {'name': '{{bad}}'}]}), unknown),
        ('tab ID', dict(panel, tab={'id': '{{bcs.run_id}}'}), unknown),
        ('tab title', dict(panel, tab={'title': '{{bad'}), 'unterminated'),
    ]
    group_cases = [
        ('unsupported kind', {'group_kind': 'other'}, 'invalid group_kind'),
        ('missing driver', {}, missing_driver),
        ('DM missing target', dm, 'target_actor_id is required'),
        ('DM blank target', dict(dm, target_actor_id=' '), 'target_actor_id must not be empty'),
        ('DM blank participant', dict(dm, participants=[{'bot_uuid': ' '}]), 'bot_uuid must not be empty'),
        ('DM ambiguous target', dict(dm, participants=targets), 'exactly one participant'),
        ('DM too many participants', dict(dm, participants=targets, target_actor_id='one'), 'at most one'),
        ('DM mismatched target', dict(dm, participants=targets[:1], target_actor_id='two'), 'must match'),
        ('DM without session', dict(dm, create_initial_session=False), no_session),
        ('DM with definition', dict(dm, collaboration_definition_yaml='{}'), 'only supported for normal groups'),
        ('chat with definition', {'group_strategy': 'chat', 'collaboration_definition_yaml': '{}'},
         'requires group_strategy=state_machine'),
        ('bindings without definition', {'participant_bindings': {'slot': {}}}, 'requires collaboration_definition_yaml'),
        ('inline without session', dict(inline, create_initial_session=False), no_session),
        ('inline explicit ID', dict(inline, id='client-id'), 'id cannot be supplied'),
        ('inline without driver', inline, missing_driver),
        ('inline missing definition', machine, 'require collaboration_definition_yaml'),
        ('inline disabled startup', dict(machine, start_initial_run=False), 'require automatic initial run'),
        ('inline disabled invocation', dict(machine, auto_start_on_service_invocation=False),
         'require automatic initial run'),
        ('state machine explicit role', dict(machine, participants=[dict(targets[0], role='driver')]),
         'participants.role is inferred'),
        ('inline invalid role', dict(inline, driver_bot='one', participants=[dict(targets[0], role='other')]),
         'invalid participant role'),
        ('inline invalid routing', dict(inline, driver_bot='one', participants=targets, routing_policy=False),
         'invalid routing_policy'),
        # A valid template must reach the next guard without creating a real group.
        ('run variable in state machine', {'group_strategy': 'state_machine',
                                           'opening_message': '{{bcs.run_id}}'}, missing_driver),
        ('valid panel at byte limit', {'opening_message': dict(
            panel, component='a' * 256, params={'ids': ['{{bcs.group_id}}', '{{bcs.session_id}}']},
            tab={'title': '{{bcs.group_name}} / {{bcs.session_name}}'})}, missing_driver),
    ]

    def reject(name: str, body: dict, code: str, reason: str) -> None:
        try:
            response = request('POST', '/groups', body, status=400)
            assert response.get('code') == code, response
            assert reason in response.get('params', {}).get('reason', ''), response
        except AssertionError as error:
            raise AssertionError(f'POST /groups [{name}]: {error}') from error

    before = request('GET', '/groups')
    for name, message, reason in opening_cases:
        reject(name, {'opening_message': message}, 'invalid_opening_message', reason)
    reject('DM with opening message', dict(dm, opening_message='hello'),
           'invalid_opening_message', 'not supported for DM')
    for name, body, reason in group_cases:
        reject(name, body, 'bad_request', reason)
    assert request('GET', '/groups') == before, 'rejected requests changed the group inventory'
    print(f'Group creation: {len(opening_cases) + len(group_cases) + 1} rejection cases passed, inventory unchanged')
