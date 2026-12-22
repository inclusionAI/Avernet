"""Independent C-only operator smoke. Never substitutes for a five-role receipt."""
import os
from pathlib import Path
import re

from bcs_e2e import operator_cli_runner as op
from bcs_e2e.profile import origin
from tri_account_preprod_run import DEFAULT_PROFILE, resolve_accounts
from .bindings import Blocked, read_json, require, with_issued_member
from .execute import CLI, digest
from .fresh import TempBotPool, cleanup_pair
from .fresh import verify_baseline as _verify_protected_baseline
from .pool import REASON_BASELINE, REASON_PENDING_BASELINE, member_of, page_rows

ROLES = ('driver', 'member', 'eng')
OMITTED = (op.OPERATOR_CLI_ONBOARD_DIRECT, op.OPERATOR_CLI_ONBOARD_READBACK)


def _verify_pair_baseline(runner, owner, actor):
    """Read-only pristine-pair check; never changes the caller's visibility."""
    member = member_of(owner, actor)
    try:
        require(not page_rows(runner.list_connections(member)), REASON_BASELINE)
        require(not page_rows(runner.list_pending(member)), REASON_PENDING_BASELINE)
    except Blocked:
        raise
    except Exception:
        raise Blocked(REASON_BASELINE) from None


def verify_baseline(runner, owner, actor, *, initial=False, preserve_visibility=False):
    """Keep the protected baseline strict; public-smoke checks stay read-only.

    The temporary trio deliberately sets its three Bots public for the CLI
    legs.  A pre-friend baseline check must therefore prove zero connections
    and pending requests without rewriting that visibility.  The default
    path remains the protected-baseline verifier used by final retirement.
    """
    if preserve_visibility:
        require(not initial, REASON_BASELINE)
        _verify_pair_baseline(runner, owner, actor)
        return
    _verify_protected_baseline(runner, owner, actor, initial=initial)


def owner_inventory(profile):
    """No A/B account, fixed role, or operator template is needed for this scenario."""
    for flag in ('never_delete_fixed_bots', 'never_delete_human_accounts',
                 'temp_bot_only_for_mutation_isolation', 'no_credentials_in_evidence'):
        require(profile['safety'][flag] is True, 'safety')
    spec = profile['accounts']['C']
    root = Path(spec['account_dir']).expanduser()
    require(root.is_absolute() and not root.is_symlink() and all(
        (root / f).is_file() and not (root / f).is_symlink()
        for f in ('bots.json', 'cookie.txt', 'bot-tokens.env')), 'account_path')
    owner = resolve_accounts({'accounts': {'C': spec}})['C']
    require(owner['cookie'].isascii() and owner['cookie'].isprintable(), 'credential_file')
    return {'C': owner}, {}


class TrioCli(op.OperatorCliRunner):
    actor_roles = ROLES
    discover_role = 'eng'
    operations = tuple(k for k in op.OPERATOR_CLI_CLI_OPERATIONS if k not in OMITTED)

    def __init__(self, team, owner, token, state_dir):
        self._owner, self._token = owner, token
        super().__init__(team, binary=CLI, binary_sha256=digest(CLI), state_dir=state_dir)

    def validate_profile(self, team):
        require(set(team) == set(ROLES) and self._owner['key'] == 'C', 'isolation')
        ids = [a['bot_id'] for a in team.values()]
        require(len(set(ids)) == 3 and all(a['account'] == 'C' for a in team.values())
                and all(re.fullmatch(r'[A-Za-z0-9_-]{1,128}:' + re.escape(self._owner['user_id']), i)
                        for i in ids), 'isolation')
        env = read_json(DEFAULT_PROFILE)['environment']
        expected = os.environ.get('BCS_E2E_PREPROD_ORIGIN')
        require(env['tier'] == 'preprod' and expected and env['bcs_origin'] == expected, 'origin')
        origin(expected, 'preprod')
        return {'actors': team, 'fixture_names': {}, 'environment': env,
                'entrypoint': {'origin': env['bcs_origin']},
                'policy': {'timeout_seconds': 30, 'max_response_bytes': 65536}}

    def _credentials(self, role, *, onboard_token=''):
        require(not onboard_token and role in (*ROLES, 'health'), 'isolation')
        if role == 'health':
            return 'none', '', ''
        if role == 'driver':
            return 'human_cookie_with_owned_driver_bot_token', self._token, self._owner['cookie']
        return 'human_cookie', '', self._owner['cookie']


def retire_effects(cli, runner, owner, team, touched, row):
    errors = []
    if row.get('current_operation') == op.OPERATOR_CLI_CREATE_GROUP and not cli.group_id:
        errors.append('unknown_group')
    if cli.group_id:
        try:
            runner.delete_owned_group(owner, cli.group_id, team['member']['bot_id'])
        except Exception:
            errors.append('group')
    for role in ROLES:
        try:
            runner.ensure_temp_protected(owner, team[role]['bot_id'].split(':')[0])
        except Exception:
            errors.append('visibility')
    for role in touched:
        try:
            cleanup_pair(runner, owner, {'c_third': team['driver'], 'c_temp': team[role]})
        except Exception:
            errors.append('pair')
    try:
        verify_baseline(runner, owner, team['driver'])
    except Exception:
        errors.append('baseline')
    row['effects_cleanup'] = 'unconfirmed' if errors else 'verified'
    require(not errors, 'trio_cleanup_unconfirmed')


def exercise(cli, runner, owner, team, row):
    touched = []
    targets = {op.OPERATOR_CLI_FRIEND_REQUEST_CHAT: 'member', op.OPERATOR_CLI_FRIEND_REQUEST_LIST: 'eng'}
    try:
        for actor in team.values():
            runner.set_bot_visibility_by_id(owner, actor['bot_id'], 'public')
        for operation in cli.operations:
            row['current_operation'] = operation
            kwargs = {}
            if operation == op.OPERATOR_CLI_GET:
                kwargs['target'] = team['member']['bot_id']
            if operation == op.OPERATOR_CLI_DISCOVER:
                kwargs['query'] = team['eng']['bot_id'].split(':')[0]
            if operation in targets:
                role = targets[operation]
                # Preserve the public smoke setup; only verify a pristine pair.
                verify_baseline(runner, owner, team[role], preserve_visibility=True)
                touched.append(role)
            result = cli.execute(operation, **kwargs)
            if operation in targets:
                require(result['data']['admission'] == 'ACCEPTED' and result['data']['request_id'],
                        'trio_pending_required')
            row['step_pass'] += 1
        row.pop('current_operation', None)
    finally:
        retire_effects(cli, runner, owner, team, touched, row)


def run_trio(profile, accounts, actors, root, provider, row):
    require(callable(provider), 'fresh_bot_token_required')
    digest(CLI)
    owner = accounts['C']
    row.update(steps=len(TrioCli.operations), omitted=list(OMITTED), grants_release_credit=False)
    state = root / 'runs' / row['kit']
    state.mkdir(mode=0o700)
    with TempBotPool(profile, accounts, actors, root, authorize=True, size=3, evidence=row) as pool:
        with pool.lease_team(ROLES) as (runner, team):
            bound = with_issued_member(provider, accounts, {**actors, 'c_temp': team['driver']})
            token = bound['c_temp']['token']
            require(token not in owner.get('tokens', {}).values(), 'fresh_bot_token_binding')
            cli = TrioCli(team, owner, token, state)
            row.update(bound=True, executed=True)
            exercise(cli, runner, owner, team, row)
    row.update(status='PASS', category='trio_smoke')
