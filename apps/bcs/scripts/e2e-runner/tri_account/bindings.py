"""Bind trusted kit templates to the tri-account inventory, never to shell scripts."""
from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path
from urllib.parse import quote

from bcs_e2e.profile import origin, unique_keys
from bcs_e2e.friend_cli_profile import ROLE_AUTH, validate_friend_cli_profile
from tri_account_preprod_run import resolve_accounts, resolve_actor
from .catalog import KIT_SPECS

FRESH = 'same_account_two_role_fresh_friend_pair'
DYNAMIC = 'dynamic_zero_role_owner_isolation'
FIXED = {'A': ('a_driver', 'a_member', 'a_eng', 'a_qa', 'a_cs'),
         'B': ('b_peer',), 'C': ('c_third',)}


class Blocked(Exception):
    """Only constant, non-sensitive classifications may reach the report."""


def require(condition: object, reason: str = 'profile') -> None:
    if not condition:
        raise Blocked(reason)


def read_json(path: Path) -> dict:
    require(path.is_file() and not path.is_symlink(), 'missing_profile')
    result = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique_keys)
    require(isinstance(result, dict))
    return result


def inventory(profile: dict) -> tuple[dict, dict]:
    """Check ownership, unique live inventory entries and canonical credential references."""
    env = profile['environment']
    require(env['tier'] == 'preprod' and env['expected_bcs_env'] == 'pre', 'environment')
    for flag in ('never_delete_fixed_bots', 'never_delete_human_accounts',
                 'temp_bot_only_for_mutation_isolation', 'no_credentials_in_evidence'):
        require(profile['safety'][flag] is True, 'safety')
    for key in ('bcs_origin', 'browser_origin', 'bot_api_origin'):
        origin(env[key], 'preprod')
    require(profile['schema_version'] == 1 and set(profile['accounts']) == set(FIXED))
    require(len({a['user_id'] for a in profile['accounts'].values()}) == 3, 'owner')
    require(set(profile['actors']) == {name for names in FIXED.values() for name in names})
    for account in profile['accounts'].values():
        root = Path(account['account_dir']).expanduser()
        require(root.is_absolute() and not root.is_symlink(), 'account_path')
        for filename in ('cookie.txt', 'bot-tokens.env'):
            require((root / filename).is_file() and not (root / filename).is_symlink(), 'credential_file')
    accounts = resolve_accounts(profile)
    actors = {}
    for key, names in FIXED.items():
        account = accounts[key]
        rows = read_json(account['account_dir'] / 'bots.json')['bots']
        for name in names:
            actor = resolve_actor(accounts, profile['actors'], name)
            bot = actor['bot']
            require(actor['account_key'] == key, 'owner')
            matches = [r for r in rows if r['is_deleted'] == 0 and r['bcn_bot_id'] == bot['bot_id']]
            require(len(matches) == 1, 'inventory')
            row = matches[0]
            require(row['created_by'] == account['user_id'] and
                    bot['bot_id'].endswith(':' + account['user_id']), 'owner')
            require(row['canonical_token_env'] == bot['token_env'], 'credential_binding')
            require(row['name'] and row['name'] == row['bot_name'], 'fixture_names')
            for value in (bot['token'], account['cookie']):
                require(value and value.isascii() and value.isprintable(), 'credential_file')
            actors[name] = {**bot, 'name': row['name']}
    require(len({b['bot_id'] for b in actors.values()}) == len(actors), 'inventory')
    require(len({b['token'] for b in actors.values()}) == len(actors), 'credential_binding')
    require(len({a['cookie'] for a in accounts.values()}) == len(accounts), 'credential_binding')
    return accounts, actors


def kit_groups(profile: dict) -> dict[str, dict]:
    groups = {}
    for label, group in profile['case_groups'].items():
        roles = group['roles']
        if label == FRESH:
            require(group['accounts'] == ['C'] and roles == {'driver': 'c_third', 'member': 'c_temp'})
            require(profile['dynamic_actors']['c_temp']['account'] == 'C' and
                    profile['dynamic_actors']['c_temp']['created_per_run'] is True)
        elif label == DYNAMIC:
            require(set(group['accounts']) == set(FIXED) and roles == {
                'owner': 'a_driver', 'foreign_owner': 'b_peer', 'outsider': 'c_third'})
        else:
            require(group['accounts'] == ['A'] and roles.get('driver') == 'a_driver')
            require(set(roles.values()) <= set(FIXED['A']) and len(set(roles.values())) == len(roles))
        for kit in group['kits']:
            require(kit not in groups and kit in KIT_SPECS, 'catalog')
            require((label == FRESH) == (kit in FRESH_KITS), 'isolation')
            groups[kit] = dict(group, label=label)
    require(groups.keys() == KIT_SPECS.keys(), 'catalog')
    return groups


# Never let an edited group send a fresh-pair mutation to A's permanent actors.
FRESH_KITS = frozenset({'kit-friend', 'kit-edge-friend-conn', 'kit-edge-friend-requests',
                        'kit-edge-friend-mutation', 'kit-b19-private-friend-reject',
                        'kit-b6-owner-friend-roster', 'kit-b20-discover-branches'})


def _references(node, mapping: dict[str, str]):
    """Replace actor references once, including URL-encoded binding paths and role swaps."""
    if isinstance(node, dict):
        return {k: _references(v, mapping) for k, v in node.items()}
    if isinstance(node, list):
        return [_references(v, mapping) for v in node]
    if not isinstance(node, str) or not mapping:
        return node
    if node in mapping:
        return mapping[node]
    if not node.startswith('/'):
        return node
    encoded = {quote(k, safe=''): quote(v, safe='') for k, v in mapping.items()}
    substitutions = {**mapping, **encoded}
    pattern = '|'.join(re.escape(k) for k in sorted(substitutions, key=len, reverse=True))
    return re.sub(r'(?<![\w.-])(?:' + pattern + r')(?![\w.-])',
                  lambda match: substitutions[match[0]], node)


def bind(template: dict, profile: dict, group: dict, actors: dict) -> tuple[dict, int]:
    """Return a per-run snapshot. Keep the exact reviewed schema and route vocabulary."""
    data = deepcopy(template)
    env = profile['environment']
    require(data['environment']['tier'] == env['tier'] == 'preprod', 'environment')
    expected = env['expected_bcs_env']
    require(data['environment'].get('expected_bcs_env', expected) == expected, 'environment')
    allowed = origin(env['bcs_origin'], 'preprod')
    if 'origin' in data['entrypoint']:
        require(origin(data['entrypoint']['origin'], 'preprod') == allowed, 'origin')
    else:
        require('executor' in data and 'remote_validation' in data, 'origin')
    if 'browser_origin' in data:
        require(origin(data['browser_origin'], 'preprod') in
                {allowed, origin(env['browser_origin'], 'preprod')}, 'origin')
    label, roles = group['label'], group['roles']
    owner = profile['accounts']['C' if label == FRESH else 'A']['user_id']
    source = profile['accounts']['A']['user_id']
    if 'human' in data:
        require(data['human']['user_id'] in {source, owner}, 'owner')
        data['human']['user_id'] = owner
    for obj, field in ((data['environment'], 'id'), (data.get('policy', {}), 'fixture_pool')):
        if field in obj:
            obj[field] = obj[field].replace(source, owner)
    targets = data.get('actors', {})
    require((not targets) == (label == DYNAMIC), 'roles')
    require(set(targets) <= roles.keys(), 'roles')
    if label == FRESH:
        require(set(targets) == {'driver', 'member'}, 'roles')
        require(actors['c_temp']['account'] == 'C' and actors['c_temp']['bot_id'].split(':')[0]
                not in {actors[n]['bot_id'].split(':')[0] for names in FIXED.values() for n in names},
                'isolation')
        if 'visibility' in targets['driver']:
            targets['driver']['visibility'] = actors['c_third']['visibility_default']
    mapping = {}
    for role, target in targets.items():
        actor = actors[roles[role]]
        old_id = target['bot_id']
        require(old_id and old_id not in mapping, 'roles')
        if 'owner_id' in target:
            require(target['owner_id'] in {source, owner}, 'owner')
            target['owner_id'] = owner
        require(actor['bot_id'].endswith(':' + owner), 'owner')
        mapping[old_id] = target['bot_id'] = actor['bot_id']
    for key in ('route_bindings', 'edge_case_bindings'):
        if key in data:
            data[key] = _references(data[key], mapping)
    if 'takeover_bot_id' in data.get('fixture', {}):
        # A transfer target is not a generic member alias. Never silently retarget a transfer.
        require(data['fixture']['takeover_bot_id'] == actors['a_member']['bot_id'], 'owner')
    changed = 0
    if 'fixture_names' in data:
        names = {r: actors[roles[r]]['name'] for r in targets}
        require(len(set(names.values())) == len(names), 'fixture_names')
        changed = sum(data['fixture_names'].get(r) != name for r, name in names.items())
        data['fixture_names'] = names
        from bcs_e2e.operator_cli_profile import validate_operator_cli_profile
        validate_operator_cli_profile(data)
    if label == FRESH:
        require(source not in json.dumps(data), 'isolation')
        if 'visibility' in targets['driver']:
            validate_friend_cli_profile(data)
            # Upgrade reviewed Cookie-only templates in the private snapshot only.
            if data['auth']['kind'] == 'human-cookie':
                data['auth'].update(kind=ROLE_AUTH, driver_token_env='BCS_E2E_DRIVER_BOT_TOKEN',
                                    member_token_env='BCS_E2E_MEMBER_BOT_TOKEN')
                validate_friend_cli_profile(data)
        else:
            from bcs_e2e.profile import validate
            validate(data)
    return data, changed


def with_issued_member(provider, accounts, actors):
    """Bind an owner-issued credential to this lease, never to the reusable pool entry."""
    member = actors['c_temp']
    owner_id = accounts['C']['user_id']
    bot_id = member['bot_id']
    require(member['account'] == 'C' and bot_id.endswith(':' + owner_id), 'isolation')
    try:
        issued = provider(owner_id=owner_id, bot_id=bot_id)
    except Exception:
        raise Blocked('fresh_bot_token_unavailable') from None
    require(isinstance(issued, dict) and issued.get('bot_id') == bot_id
            and issued.get('owner_id') == owner_id, 'fresh_bot_token_binding')
    token = issued.get('token')
    require(isinstance(token, str) and token and token.isascii() and token.isprintable()
            and ' ' not in token, 'fresh_bot_token_required')
    require(all(token != actor.get('token') for actor in actors.values())
            and all(token != account['cookie'] for account in accounts.values()), 'fresh_bot_token_binding')
    return {**actors, 'c_temp': {**member, 'token': token}}


def credentials(data: dict, group: dict, accounts: dict, actors: dict) -> dict[str, str]:
    """Pass only the chosen kit's aliases to its child. Do not source load-env.sh."""
    roles = group['roles']
    driver = roles.get('driver') or roles['owner']
    account = accounts[actors[driver]['account']]
    values = {}

    def put(ref: str, value: str) -> None:
        require(re.fullmatch(r'BCS_E2E_[A-Z0-9_]+', ref) and value, 'credential_binding')
        require(values.get(ref, value) == value, 'credential_binding')
        values[ref] = value

    def auth_fields(auth: dict) -> None:
        for field, ref in auth.items():
            if field == 'profiles':
                for child in ref:
                    auth_fields(child)
            elif field == 'header_env':
                for header, key in ref.items():
                    require(header in ('Cookie', 'Authorization'), 'credential_binding')
                    put(key, account['cookie'] if header == 'Cookie' else actors[driver]['token'])
            elif field == 'cookie_env':
                put(ref, account['cookie'])
            elif field in ('driver_token_env', 'token_env', 'probe_bot_token_env'):
                put(ref, actors[driver]['token'])
            elif field.endswith('_token_env'):
                name = roles[field[:-len('_token_env')]]
                if name == 'c_temp':
                    require(actors[name].get('token'), 'fresh_bot_token_required')
                put(ref, actors[name]['token'])
            elif field == 'principal_signing_key_env':
                require(ref == 'BCS_E2E_PRINCIPAL_SIGNING_KEY_VALUE', 'credential_binding')
            else:
                require(field == 'kind', 'credential_binding')

    auth_fields(data['auth'])
    if 'credential_files' in data:
        require(data['credential_files'] == {
            'BCS_E2E_HUMAN_COOKIE': str(account['account_dir'] / 'cookie.txt'),
            'BCS_E2E_DRIVER_TOKEN': str(account['account_dir'] / 'bot-tokens.env')}, 'credential_file')
    if 'authority' in data:
        for field, role in [('target_user_id_env', 'foreign_owner'), ('mine_user_id_env', 'outsider')]:
            put(data['authority'][field], accounts[actors[roles[role]]['account']]['user_id'])
    return values
