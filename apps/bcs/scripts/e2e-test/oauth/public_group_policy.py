"""Owner consent, public Group admission and recovery on isolated BCS servers."""
import sqlite3
from contextlib import closing
from urllib.parse import quote

from friend_surface import bot_headers, login_user, req_json
from human_friend_group import PUBLIC, register_bot, request

USAGE = 'allow_public_workflow_usage'


def policy_path(bot):
    return PUBLIC + '/bots/' + quote(bot, safe='') + '/policy'


def set_usage(owner, base, bot, value):
    path = policy_path(bot)
    saved = request(owner, base, 'PATCH', path, {USAGE: value})
    assert saved == {'bot_id': bot, USAGE: value}
    assert request(owner, base, 'GET', path) == saved


def assert_blocked(error, bot):
    assert error['code'] == 40900
    assert error['data'] == {'error_code': 'non_public_participant',
                             'details': {'blocking_bot_ids': [bot]}}


def public_group_policy(env, base):
    owner, other = env.browser(), env.browser()
    owner.login(base, user='policy-owner')
    other.login(base, user='policy-outsider')
    mine = request(owner, base, 'GET', PUBLIC + '/bots/mine')
    human = next(row['bot_id'] for row in mine['items'] if row['kind'] == 'human')
    driver, worker, new = [register_bot(owner, base, 'Policy ' + role, 'public')
                           for role in ('Driver', 'Worker', 'Invitee')]
    set_usage(owner, base, driver, True)
    set_usage(owner, base, worker, False)
    set_usage(owner, base, new, False)
    for method, body in [('GET', None), ('PATCH', {USAGE: True})]:
        denied = request(other, base, method, policy_path(worker), body, 403)
        assert denied['data'] == {'error_code': 'forbidden'}
    for target, status, code in [(human, 400, 'invalid_bot_kind'), ('missing', 404, 'bot_not_found')]:
        error = request(owner, base, 'GET', policy_path(target), expected=status)
        assert error['data']['error_code'] == code
    for body in [{}, {USAGE: 'true'}, {USAGE: True, 'extra': 1}]:
        error = request(owner, base, 'PATCH', policy_path(worker), body, 400)
        assert error['data']['error_code'] == 'invalid_request'
    assert request(owner, base, 'GET', policy_path(worker))[USAGE] is False

    group = request(owner, base, 'POST', PUBLIC + '/groups', {
        'group_kind': 'normal', 'name': 'Owner consent', 'originator': human,
        'driver_bot_uuid': driver, 'participants': [{'actor_id': human, 'role': 'observer'},
                                                   {'actor_id': worker, 'role': 'consultant'}],
        'collaboration': {'strategy': 'chat'},
    }, 201)
    path = PUBLIC + '/groups/' + quote(group['group_id'], safe='')
    publish = {'visibility': 'public'}
    assert_blocked(request(owner, base, 'PATCH', path, publish, 409), worker)
    assert request(owner, base, 'GET', path)['visibility'] == 'private'
    set_usage(owner, base, worker, True)
    assert request(owner, base, 'PATCH', path, publish)['visibility'] == 'public'
    set_usage(owner, base, worker, False)
    assert request(owner, base, 'PATCH', path, publish)['visibility'] == 'public'
    add = path + '/participants'
    assert_blocked(request(owner, base, 'POST', add, {'actor_id': new}, 409), new)
    set_usage(owner, base, new, True)
    request(owner, base, 'POST', add, {'actor_id': new})
    roster = request(owner, base, 'GET', path)['participants']
    assert {row['actor_id'] for row in roster} == {driver, worker, new, human}
    assert request(owner, base, 'PATCH', path, {'visibility': 'private'})['visibility'] == 'private'
    assert_blocked(request(owner, base, 'PATCH', path, publish, 409), worker)


def provider_policy_reset(env, base):
    owner, uid = login_user(env, base, 'policy-provider-owner')
    provider, _, _ = req_json(owner, 'POST', base + '/providers', headers={'Origin': base}, body={
        'name': 'Consent provider', 'protocol_version': '2.0', 'auth': {'mode': 'static_bearer'},
        'webhook_url': 'https://example.test/policy-provider',
    })
    headers = bot_headers(provider['provider_admin_token'])
    url = base + '/providers/' + provider['provider_id'] + '/bots'

    def register():
        result, _, _ = req_json(env.browser(), 'POST', url, headers=headers, body={
            'provider_bot_ref': 'stable', 'name': 'Consent', 'owners': [uid],
        })
        return result['bot_uuid']

    bot = register()
    initial = request(owner, base, 'GET', policy_path(bot))[USAGE]
    assert isinstance(initial, bool)
    set_usage(owner, base, bot, not initial)
    retired, _, _ = req_json(env.browser(), 'DELETE', url + '/stable', headers=headers)
    assert retired['deleted'] and retired['bot_uuid'] == bot
    assert request(owner, base, 'GET', policy_path(bot), expected=404)['data']['error_code'] == 'bot_not_found'
    assert register() == bot
    assert request(owner, base, 'GET', policy_path(bot))[USAGE] is initial


def upgrade_policy(env):
    """Model a pre-policy database with a partially completed backfill."""
    config, root, base = env.config()
    with env.server(config, root, base):
        owner = env.browser()
        owner.login(base, user='upgrade-owner')
        public, private, closed = [register_bot(owner, base, 'Upgrade ' + role, visibility)
                                   for role, visibility in [('A', 'public'), ('B', 'private'), ('C', 'public')]]
        set_usage(owner, base, closed, False)

    # Build only the historical input, offline in this scenario's temporary DB.
    # Startup must fill the two missing rows without overwriting Owner consent.
    with closing(sqlite3.connect(root / 'bcs.db')) as db, db:
        removed = db.execute("DELETE FROM permission_profiles WHERE name='bot_policy' AND bot_id IN (?,?)",
                             (public, private))
        assert removed.rowcount == 2
    with env.server(config, root, base):
        owner = env.browser()
        owner.login(base, user='upgrade-owner')
        for bot, expected in [(public, True), (private, False), (closed, False)]:
            assert request(owner, base, 'GET', policy_path(bot))[USAGE] is expected
        recover_missing_policy(env, owner, base, root, public, closed)


def recover_missing_policy(env, owner, base, root, driver, worker):
    """Inject loss in the disposable SQLite fixture; only the Owner can repair it."""
    mine = request(owner, base, 'GET', PUBLIC + '/bots/mine')
    human = next(row['bot_id'] for row in mine['items'] if row['kind'] == 'human')
    group = request(owner, base, 'POST', PUBLIC + '/groups', {
        'group_kind': 'normal', 'name': 'Recovery', 'originator': human,
        'driver_bot_uuid': driver, 'participants': [{'actor_id': worker, 'role': 'consultant'}],
        'collaboration': {'strategy': 'chat'},
    }, 201)
    path = PUBLIC + '/groups/' + quote(group['group_id'], safe='')
    publish = {'visibility': 'public'}
    with closing(sqlite3.connect(root / 'bcs.db')) as db, db:
        assert db.execute("DELETE FROM permission_profiles WHERE name='bot_policy' AND bot_id IN (?,?)",
                          (driver, worker)).rowcount == 2
    other = env.browser()
    other.login(base, user='upgrade-stranger')
    request(other, base, 'GET', policy_path(driver), expected=403)
    blocked = request(owner, base, 'PATCH', path, publish, 409)
    assert blocked['data']['details']['blocking_bot_ids'] == sorted([driver, worker])
    with closing(sqlite3.connect(root / 'bcs.db')) as db:
        assert db.execute("SELECT COUNT(*) FROM permission_profiles WHERE name='bot_policy' AND bot_id IN (?,?)",
                          (driver, worker)).fetchone() == (0,)
    # PATCH before GET must override public visibility, while the other
    # registration can be initialized from visibility by its first Owner GET.
    set_usage(owner, base, worker, False)
    assert request(owner, base, 'GET', policy_path(driver))[USAGE] is True
    assert_blocked(request(owner, base, 'PATCH', path, publish, 409), worker)
    set_usage(owner, base, worker, True)

    # Deterministically invalidate the policy between pre-read and commit.
    # Both the visibility write and this in-transaction loss must roll back.
    with closing(sqlite3.connect(root / 'bcs.db')) as db, db:
        db.execute("""CREATE TRIGGER lose_policy AFTER UPDATE OF visibility ON bcs_groups
                      WHEN NEW.visibility = 'public'
                      BEGIN DELETE FROM permission_profiles
                            WHERE name='bot_policy' AND bot_id=NEW.driver_bot AND env=NEW.env;
                      END""")
    try:
        conflict = request(owner, base, 'PATCH', path, publish, 409)
        assert conflict['data'] == {'error_code': 'conflict'}
        unchanged = request(owner, base, 'GET', path)
        assert unchanged['visibility'] == 'private' and unchanged['version'] == group['version']
        with closing(sqlite3.connect(root / 'bcs.db')) as db:
            assert db.execute("SELECT COUNT(*) FROM permission_profiles WHERE name='bot_policy' AND bot_id=?",
                              (driver,)).fetchone() == (1,)
    finally:
        with closing(sqlite3.connect(root / 'bcs.db')) as db, db:
            db.execute('DROP TRIGGER lose_policy')
    assert request(owner, base, 'PATCH', path, publish)['visibility'] == 'public'
