"""An offline lead or initial workflow assignee may retire while its group survives."""
from urllib.parse import quote

from friend_surface import register_bot, req_json
from human_friend_group import PUBLIC, request


FIRST_WORKER = '''name: Registration check
participants:
  worker:
    required: true
runtime:
  kind: state_machine
  state_machine:
    version: 1
    nodes:
      first:
        kind: bot_task
        display_name: First worker
        assignee: {type: bot_binding, binding: worker}
        instruction: Review the session input.
        final_output: true
'''


def session_retirement(env, base):
    owner = env.browser()
    owner.login(base, user='launch-owner')
    mine = request(owner, base, 'GET', PUBLIC + '/bots/mine')
    human = next(row['bot_id'] for row in mine['items'] if row['kind'] == 'human')
    driver, _ = register_bot(owner, base, 'Launch Driver')
    worker, worker_token = register_bot(owner, base, 'Launch Worker')
    # Onboarding writes the worker's profile before it becomes the launch target.
    profile, _, _ = req_json(env.browser(), 'POST', base + '/bots/onboard',
        headers={'X-BCS-Bot-Token': worker_token},
        body={'name': 'Launch Worker', 'summary': 'Initial session reviewer'})
    assert profile['onboarded'] and profile['bot_uuid'] == worker
    for bot in (driver, worker):
        request(owner, base, 'PATCH', PUBLIC + '/bots/' + quote(bot, safe=''),
                {'visibility': 'public', 'user_visibility': 'public'})

    chat_group = request(owner, base, 'POST', PUBLIC + '/groups', {
        'group_kind': 'normal', 'name': 'Chat lead retirement', 'originator': human,
        'driver_bot_uuid': worker, 'participants': [{'actor_id': human, 'role': 'observer'}],
        'collaboration': {'strategy': 'chat'},
    }, 201)
    chat = '/groups/' + quote(chat_group['group_id'], safe='') + '/sessions'
    # Configure a workflow without starting it; its first Bot is not the driver.
    machine, _, _ = owner.request('POST', base + '/groups', 200,
        {'Origin': base, 'Content-Type': 'application/json'}, {
            'driver_bot': driver, 'originator': human, 'label': 'Worker retirement', 'group_strategy': 'state_machine',
            'participants': [{'bot_uuid': actor} for actor in (human, driver, worker)],
            'create_initial_session': False, 'collaboration_definition_yaml': FIRST_WORKER,
            'participant_bindings': {'worker': {'source': 'manual', 'bot_ids': [worker]}},
        })
    workflow = '/groups/' + quote(machine['id'], safe='') + '/sessions'
    # A registered driver does not need a live Bot connection to admit a chat.
    request(owner, base, 'POST', PUBLIC + chat, {}, 201)
    before = {path: request(owner, base, 'GET', PUBLIC + path)['total'] for path in (chat, workflow)}
    retired, _, _ = owner.request('DELETE', base + '/bots/' + quote(worker, safe=''), headers={'Origin': base})
    assert retired['left'] is True, 'owner must actually retire the Bot'
    for path, count in before.items():
        for _ in range(2):
            rejection = request(owner, base, 'POST', PUBLIC + path, {}, 404)
            assert rejection['data']['error_code'] == 'bot_not_found', rejection
        legacy, _, _ = owner.request('POST', base + path, 404, {'Origin': base, 'Content-Type': 'application/json'}, {})
        assert legacy['error'] == 'bot_not_found', legacy
        assert request(owner, base, 'GET', PUBLIC + path)['total'] == count, 'failed launch persisted a Session'
    stranger = env.browser()
    stranger.login(base, user='launch-outsider')
    denied = request(stranger, base, 'POST', PUBLIC + workflow, {}, 403)
    assert denied['data']['error_code'] == 'forbidden', denied
    absent = request(owner, base, 'POST', PUBLIC + '/groups/no-such-launch-group/sessions', {}, 404)
    assert absent['data']['error_code'] == 'group_not_found', absent
    return driver, worker


def after_memory_restart(env, base, driver, worker):
    # Local groups and authority edges are process-local. Registration alone
    # must not authorize deletion, nor may the retired worker reappear.
    owner = env.browser()
    owner.login(base, user='launch-owner')
    for bot, status in ((driver, 403), (worker, 404)):
        owner.request('DELETE', base + '/bots/' + quote(bot, safe=''), status, {'Origin': base})
