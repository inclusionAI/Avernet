"""Compile the tri-account inventory, GET-only preflight or run a gated kit round."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import sys

from tri_account_preprod_run import DEFAULT_PROFILE, refresh_account_cookies
from .bindings import (FRESH, FRESH_KITS, Blocked, bind, credentials, inventory, kit_groups,
                       read_json, require, with_issued_member)
from .catalog import KIT_SPECS
from .execute import ROOT, execute
from bcs_e2e.friend_cli_profile import FRIEND_CLI_PROFILE_CONTRACT, ROLE_AUTH
from .fresh import TempBotPool, cleanup_pair, fresh_lease, verify_baseline
from .issuer import owner_issuer
from .preflight import fixed_diff, gate, probe
from .order import EDGE, SHARED_ORDER, TRIO, schedule
from .operator_trio import owner_inventory, run_trio
from .edge_peers import run_peers


def write_json(path, obj):
    tmp = path.with_suffix('.tmp')
    with tmp.open('x', encoding='utf-8') as fp:
        os.fchmod(fp.fileno(), 0o600)
        json.dump(obj, fp, indent=2, ensure_ascii=False)
        fp.write('\n')
    tmp.replace(path)


def compile_kit(kit, group, profile, accounts, actors, snapshot):
    """Validate all parts before publishing any files. Never persist deferred roles."""
    spec = KIT_SPECS[kit]
    base = accounts['A']['account_dir'] / 'kits' / kit
    require(not base.is_symlink() and not base.parent.is_symlink(), 'profile_path')
    deferred = group['label'] == FRESH and 'c_temp' not in actors
    if deferred:
        actors = {**actors, 'c_temp': {'account': 'C', 'bot_id': 'unbound:' + accounts['C']['user_id']}}
    values, documents, changed = {}, {}, 0
    for filename in filter(None, (spec.profile, spec.station, spec.templates)):
        template = read_json(base / filename)
        data, count = bind(template, profile, group, actors)
        if kit != 'kit-session-cli-shared' and template.get('actors'):
            require(group['roles'].keys() == template['actors'].keys(), 'roles')
        if kit == 'kit-friend':
            require(data.get('contract') == FRIEND_CLI_PROFILE_CONTRACT
                    and data['auth']['kind'] == ROLE_AUTH, 'credential_binding')
            if deferred:
                continue  # No member exists yet. Do not resolve or stage any credentials.
        for key, value in credentials(data, group, accounts, actors).items():
            require(values.get(key, value) == value, 'credential_binding')
            values[key] = value
        documents[filename] = data
        changed += count
    if deferred:
        return None, {}, 0
    snapshot.mkdir(mode=0o700)
    for name, data in documents.items():
        write_json(snapshot / name, data)
    return documents[spec.profile], values, changed


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--profile', type=Path, default=DEFAULT_PROFILE)
    parser.add_argument('--state-dir', type=Path, help='new directory outside the checkout')
    parser.add_argument('--kit', action='append', choices=sorted([*KIT_SPECS, TRIO]))
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--plan', action='store_true', help='print ordered kit phases without loading credentials')
    parser.add_argument('--ordered-round', action='store_true', help='explicitly mix fixed and temporary kits')
    parser.add_argument('--authorize-station-peers', action='store_true', help='allow bounded station registrations for explicit Edge kits')
    modes.add_argument('--preflight', action='store_true', help='refresh credentials, then run read-only GET checks')
    modes.add_argument('--allow-write', action='store_true', help='refresh credentials, then run after preflight (requires confirmation)')
    parser.add_argument('--authorize-temp-bot', dest='authorize_temp_bot', action='store_true',
                        help='automate owner C approval for the temporary Bot; only with --allow-write on explicit fresh kits')
    parser.add_argument('--temp-credential-helper', type=Path,
                        help='absolute path of a private owner-authorized credential helper for kit-friend or the temporary trio')
    refresh = parser.add_mutually_exclusive_group()
    refresh.add_argument('--refresh-cookies', dest='refresh_cookies', action='store_true',
                         help='refresh all account Human Cookies before online checks (default)')
    refresh.add_argument('--no-refresh-cookies', dest='refresh_cookies', action='store_false',
                         help='use existing cookie.txt files; only for controlled diagnostics')
    parser.set_defaults(refresh_cookies=True)
    parser.add_argument('--run-id')
    parser.add_argument('--confirm-run-id')
    args = parser.parse_args(argv)
    check_confirmation(args)
    return args


def check_confirmation(args):
    kits = set(args.kit or ())
    require(args.plan or args.state_dir is not None, 'state_dir')
    require(not args.authorize_station_peers or (args.authorize_temp_bot and kits.intersection(EDGE)), 'confirmation')
    require(not args.ordered_round or (args.authorize_temp_bot and kits.intersection(FRESH_KITS | {TRIO})), 'confirmation')
    if args.temp_credential_helper is not None:
        require(args.authorize_temp_bot and kits.intersection({'kit-friend', TRIO}), 'confirmation')
    if args.allow_write:
        require(not args.preflight and re.fullmatch('[A-Za-z0-9][A-Za-z0-9_-]{0,39}', args.run_id or '')
                and args.run_id == args.confirm_run_id, 'confirmation')
        require(not args.authorize_temp_bot
                or (args.kit and len(set(args.kit)) == len(args.kit) and (args.ordered_round or kits <= FRESH_KITS | {TRIO})), 'confirmation')
    else:
        require(not args.authorize_temp_bot
                and args.run_id is None and args.confirm_run_id is None, 'confirmation')


def run_fresh_batch(args, rows, groups, profile, accounts, actors, root, checks, approve, issued_credential):
    batch = sorted((row for row in rows if row['category'] == 'fresh_setup'),
                   key=lambda row: SHARED_ORDER.index(row['kit']))
    if not batch:
        return
    evidence = {}
    try:
        # One pre-created temp Bot is leased sequentially by each shared kit.
        # The pool remains the sole cleanup owner, including a failed lease.
        with TempBotPool(profile, accounts, actors, root, approve,
                         authorize=args.authorize_temp_bot, evidence=evidence, size=1) as pool:
            for i, row in enumerate(batch, 1):
                with pool.lease() as (runner, scoped):
                    row['lease_index'] = i
                    kit = row['kit']
                    if i > 1:
                        verify_baseline(runner, accounts['C'], scoped['c_temp'])
                    spec = KIT_SPECS[kit]
                    snapshot = root / 'profiles' / kit
                    # Only the CLI binding needs the issued credential, never pair cleanup.
                    data, values, changed = compile_kit(
                        kit, groups[kit], profile, accounts,
                        with_issued_member(issued_credential, accounts, scoped) if kit == 'kit-friend' else scoped,
                        snapshot)
                    row.update(bound=True, changed_names=changed)
                    legacy = {**checks['legacy'], 'c_temp': {'count': 0, 'visibility': 'protected'}}
                    reason = gate(spec, groups[kit], data, {**checks, 'legacy': legacy})
                    require(not reason, reason or 'fresh_bot_baseline')
                    try:
                        result = execute(spec, snapshot, root / 'runs' / kit,
                                         f'{args.run_id}-{rows.index(row) + 1:02}', values)
                        row.update(result, executed=True)
                        require(result['status'] == 'PASS', 'prior_shared_kit_failed')
                    finally:
                        if kit == 'kit-friend':
                            row['pair_cleanup'] = 'unconfirmed'
                            cleanup_pair(runner, accounts['C'], scoped)
                            row['pair_cleanup'] = 'verified'
                    write_json(root / 'summary.json', rows)
    except (Exception, KeyboardInterrupt) as exc:
        for row in batch:
            if (row['status'] == 'RUNNING' or row.get('pair_cleanup') == 'unconfirmed'
                    or evidence.get('temp_cleanup') == 'unconfirmed'):
                if isinstance(exc, Blocked):
                    row.update(status='BLOCKED', category=str(exc))
                else:
                    row.update(status='ERROR', category='fresh_run')
        if isinstance(exc, KeyboardInterrupt):
            raise
    finally:
        for row in batch:
            row.update(evidence)
            print(row['kit'], row['status'], row['category'], row['step_pass'], row['steps'], flush=True)
        write_json(root / 'summary.json', rows)


def run_scoped(root, rows, row, action, *params):
    row.update(status='RUNNING', category='fresh_setup')
    write_json(root / 'summary.json', rows)
    try:
        action(*params)
    except Blocked as exc:
        row.update(status='BLOCKED', category=str(exc))
    except (Exception, KeyboardInterrupt) as exc:
        row.update(status='ERROR', category='fresh_run')
        if isinstance(exc, KeyboardInterrupt):
            raise
    finally:
        write_json(root / 'summary.json', rows)


def run(args, *, approve=None, issued_credential=None):
    """Owner automation admits a fresh batch; an approval callback is single-use."""
    check_confirmation(args)
    if args.temp_credential_helper is not None:
        require(issued_credential is None and approve is None, 'confirmation')
    if issued_credential is not None:
        require(args.allow_write and (args.authorize_temp_bot or approve is not None)
                and args.kit and set(args.kit).intersection({'kit-friend', TRIO}) and callable(issued_credential), 'confirmation')
    if approve is not None:
        require(args.allow_write and not args.authorize_temp_bot and callable(approve)
                and args.kit and len(args.kit) == 1 and args.kit[0] in FRESH_KITS, 'confirmation')
    profile = read_json(args.profile)
    groups = kit_groups(profile)
    ordered = list(schedule(groups, args.kit))
    if args.plan:
        print(json.dumps(ordered, indent=2))
        return 0
    standalone = args.kit == [TRIO]
    online = args.preflight or args.allow_write
    if online and (args.authorize_station_peers or TRIO in (args.kit or ())):
        require(args.profile.resolve() == DEFAULT_PROFILE.resolve(), 'origin')
    if online:
        # An alternate profile must never redirect credentials to another endpoint.
        require(profile['environment'] == read_json(DEFAULT_PROFILE)['environment'], 'origin')
    if args.temp_credential_helper is not None:
        require(args.profile.resolve() == DEFAULT_PROFILE.resolve(), 'origin')
        issued_credential = owner_issuer(args.temp_credential_helper, profile['environment']['expected_bcs_env'])
    if standalone and args.authorize_temp_bot:
        require(callable(issued_credential), 'fresh_bot_token_required')
    root = args.state_dir.absolute()
    require(not root.is_symlink() and not root.exists() and not root.resolve().is_relative_to(ROOT.parents[3]),
            'state_dir')
    if online and args.refresh_cookies:
        refresh_account_cookies({'accounts': {'C': profile['accounts']['C']}} if standalone else profile)
    accounts, actors = owner_inventory(profile) if standalone else inventory(profile)
    root.mkdir(mode=0o700)
    for folder in ('runs', 'profiles', 'leaves'):
        (root / folder).mkdir(mode=0o700)
    rows, plans = [], {}
    for item in ordered:
        kit = item['kit']
        row = dict(**item, status='BLOCKED', category='profile', executed=False,
                   bound=False, changed_names=0, steps=0, step_pass=0, codes=[])
        rows.append(row)
        if kit == TRIO:
            row.update(status='DEFERRED', category='fresh_bot_required')
            continue
        try:
            data, values, changed = compile_kit(kit, groups[kit], profile, accounts, actors,
                                                root / 'profiles' / kit)
            plans[kit] = (data, values)
            row.update(status='BOUND' if data else 'DEFERRED', category='ok' if data else 'fresh_bot_required',
                       bound=data is not None, changed_names=changed)
        except Blocked as exc:
            row['category'] = str(exc)
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            pass
    write_json(root / 'summary.json', rows)
    baseline = {} if args.allow_write and not standalone else None
    if online:
        if standalone:
            from tri_account_preprod_run import Runner
            runner = Runner(profile, accounts, allow_write=False, authorize_temp_bot=False,
                            evidence_dir=root, timeout=20)
            runner.live_temp_exclusions(accounts['C'], 3)
            checks = {'capacity': 'verified'}
        else:
            checks = probe(profile, accounts, actors, fixed=baseline)
        write_json(root / 'preflight.json', checks)
        if baseline is not None:
            initial = fixed_diff(baseline, baseline)
            if initial['unverified']:
                write_json(root / 'fixed-baseline.json', initial)
                for row in rows:
                    row.update(status='BLOCKED', category='fixed_baseline_unverified')
                write_json(root / 'summary.json', rows)
                print('BLOCKED: fixed_baseline_unverified', *initial['unverified'])
                return 2
        try:
            run_online(args, rows, groups, profile, accounts, actors, root, checks, approve, issued_credential, plans)
        finally:
            if baseline is not None:
                after = {}
                try:
                    probe(profile, accounts, actors, fixed=after)
                except Exception:
                    after.clear()
                diff = fixed_diff(baseline, after)
                write_json(root / 'postflight.json', diff)
                print('fixed_bot_baseline', diff['status'], *diff['changed'], *diff['unverified'])
        if baseline is not None and diff['status'] != 'PASS':
            return 2
    print('kits', len(rows), 'bound', sum(r['bound'] for r in rows),
          'executed', sum(r['executed'] for r in rows), dict(Counter(r['status'] for r in rows)))
    return 2 if any(r['status'] in ('BLOCKED', 'BLOCKED_INVENTORIED', 'ERROR', 'FAIL') for r in rows) else 0


def run_online(args, rows, groups, profile, accounts, actors, root, checks, approve, issued_credential, plans):
    shared_remaining = sum(row['phase'] == 'shared_pair' for row in rows)
    for i, row in enumerate(rows, 1):
        kit = row['kit']
        if any(r.get(key) == 'unconfirmed' for r in rows[:i-1]
               for key in ('temp_cleanup', 'station_cleanup', 'pair_cleanup', 'effects_cleanup')):
            row.update(status='BLOCKED', category='prior_cleanup_unconfirmed')
        elif kit == TRIO:
            if not args.authorize_temp_bot:
                row.update(status='BLOCKED', category='fresh_bot_required')
            elif args.kit != [TRIO] and checks['collaboration']['C']['category'] != 'ok':
                row.update(status='BLOCKED', category=checks['collaboration']['C']['category'])
            else:
                run_scoped(root, rows, row, run_trio, profile, accounts, actors, root, issued_credential, row)
        elif kit in plans:
            spec = KIT_SPECS[kit]
            data, values = plans[kit]
            reason = gate(spec, groups[kit], data, checks)
            authorized = reason == 'fresh_bot_required' and (approve is not None or args.authorize_temp_bot)
            if authorized and kit in EDGE and args.authorize_station_peers:
                run_scoped(root, rows, row, run_peers, profile, accounts, actors, root, row,
                           groups[kit], checks, f'{args.run_id}-{i:02}', compile_kit)
            elif authorized and kit not in SHARED_ORDER:
                row.update(status='BLOCKED', category='fresh_child_retains_bots')
            elif authorized and kit == 'kit-friend' and issued_credential is None:
                row.update(status='BLOCKED', category='fresh_bot_token_required')
            elif authorized:
                row.update(status='RUNNING', category='fresh_setup')
            elif reason or not data:
                row.update(status='BLOCKED', category=reason or 'fresh_bot_required')
            elif args.allow_write:
                row.update(status='RUNNING', category='pending')
                write_json(root / 'summary.json', rows)
                try:
                    result = execute(spec, root / 'profiles' / kit, root / 'runs' / kit,
                                     f'{args.run_id}-{i:02}', values)
                    row.update(result, executed=True)
                except Blocked as exc:
                    row.update(status='BLOCKED', category=str(exc))
                except OSError:
                    row.update(status='ERROR', category='runner_io', effects_cleanup='unconfirmed')
            else:
                row.update(status='READY')
        write_json(root / 'summary.json', rows)
        if row['status'] != 'RUNNING':
            print(kit, row['status'], row['category'], row['step_pass'], row['steps'], flush=True)
        if row['phase'] == 'shared_pair':
            shared_remaining -= 1
            if not shared_remaining:
                run_fresh_batch(args, rows, groups, profile, accounts, actors, root, checks, approve, issued_credential)


def main(argv=None):
    old = os.umask(0o077)
    try:
        return run(parse_args(argv))
    except Blocked as exc:
        print('BLOCKED:', str(exc), file=sys.stderr)
    except Exception as exc:
        print('BLOCKED: invalid input or runtime failure:', type(exc).__name__, file=sys.stderr)
    finally:
        os.umask(old)
    return 2


if __name__ == '__main__':
    sys.exit(main())
