"""Synthetic tri-account fixtures, without real inventory or network access."""
import json
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tri_account.__main__ import compile_kit, main, parse_args, run
from tri_account.bindings import FIXED, FRESH, Blocked, bind, credentials, inventory, kit_groups, with_issued_member
from tri_account.catalog import KIT_SPECS
from tri_account.execute import child_env
from tri_account_preprod_run import refresh_account_cookies
from tri_account.fresh import cleanup_pair, fresh_member
from tri_account.preflight import gate, probe


def issued(**identity):
    return dict(identity, token='issued-for-test-only')


class TriAccountTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.p = {'schema_version': 1, 'accounts': {}, 'actors': {}, 'safety': {key: True for key in (
            'never_delete_fixed_bots', 'never_delete_human_accounts',
            'temp_bot_only_for_mutation_isolation', 'no_credentials_in_evidence')},
            'environment': {'tier': 'preprod', 'expected_bcs_env': 'pre',
                            'browser_origin': 'https://browser.invalid', 'bcs_origin': 'https://pre.invalid',
                            'bot_api_origin': 'https://pre.invalid'}}
        for key, names in FIXED.items():
            root = self.root / key
            root.mkdir()
            uid = 'user-' + key
            self.p['accounts'][key] = {'user_id': uid, 'account_dir': str(root)}
            rows, lines = [], []
            for name in names:
                bot_id = name + ':' + uid
                ref = 'TOKEN_' + name.upper()
                self.p['actors'][name] = {'bot_id': bot_id, 'account': key, 'token_env': ref,
                                          'visibility_default': 'private'}
                rows.append(dict(is_deleted=0, bcn_bot_id=bot_id, canonical_token_env=ref,
                                 created_by=uid, name=name, bot_name=name))
                lines.append(f'export {ref}=secret-{name}')
            (root / 'cookie.txt').write_text('session-' + key)
            (root / 'bot-tokens.env').write_text('\n'.join(lines))
            (root / 'bots.json').write_text(json.dumps({'bots': rows}))
        self.accounts, self.actors = inventory(self.p)
        self.p['scenarios'] = {'temp_bot_friend_add_remove': {'owner': 'C'}}
        self.group = {'label': 'pair', 'accounts': ['A'], 'roles': {'driver': 'a_driver', 'member': 'a_member'}}
        self.template = {'entrypoint': {'origin': 'https://pre.invalid'}, 'environment': {'tier': 'preprod'},
                         'auth': {'cookie_env': 'BCS_E2E_COOKIE', 'member_token_env': 'BCS_E2E_MEMBER'},
                         'human': {'user_id': 'user-A'}, 'actors': {
                             'driver': {'bot_id': 'a_member:user-A', 'owner_id': 'user-A'},
                             'member': {'bot_id': 'a_driver:user-A', 'owner_id': 'user-A'}},
                         'edge_case_bindings': {'path': '/a_member%3Auser-A/a_driver:user-A'}}

    def test_inventory_cross_owner_and_credential_rejected(self):
        actor = self.p['actors']['a_driver']
        actor['token_env'] = self.p['actors']['a_member']['token_env']
        with self.assertRaisesRegex(Blocked, 'credential_binding'):
            inventory(self.p)
        actor.update(self.p['actors']['b_peer'])
        with self.assertRaisesRegex(Blocked, 'owner'):
            inventory(self.p)

    def test_swap_atomic_and_isolate_environment(self):
        d, n = bind(self.template, self.p, self.group, self.actors)
        self.assertEqual(n, 0)
        self.assertEqual(d['edge_case_bindings']['path'], '/a_driver%3Auser-A/a_member:user-A')
        self.assertEqual(self.template['actors']['driver']['bot_id'], 'a_member:user-A')
        mapped = credentials(d, self.group, self.accounts, self.actors)
        self.assertEqual(mapped, {'BCS_E2E_COOKIE': 'session-A', 'BCS_E2E_MEMBER': 'secret-a_member'})
        with patch.dict(os.environ, {'BCS_E2E_OTHER': 'session-C', 'BCS_E2E_COOKIE': 'session-B'}):
            env = child_env(mapped)
            self.assertNotIn('BCS_E2E_OTHER', env)
            self.assertEqual(env['BCS_E2E_COOKIE'], 'session-A')
        d['auth']['member_token_env'] = 'BCS_E2E_COOKIE'
        with self.assertRaisesRegex(Blocked, 'credential_binding'):
            credentials(d, self.group, self.accounts, self.actors)

    def test_names_use_inventory_not_template(self):
        self.template['fixture_names'] = {'driver': 'old', 'member': 'old'}
        with patch('bcs_e2e.operator_cli_profile.validate_operator_cli_profile') as validator:
            d, changed = bind(self.template, self.p, self.group, self.actors)
            validator.assert_called_once_with(d)
        self.assertEqual(d['fixture_names'], self.group['roles'])
        self.assertEqual(changed, 2)

    def test_wrong_endpoint_and_fixed_temp_fail_closed(self):
        self.template['entrypoint']['origin'] = 'https://other.invalid'
        with self.assertRaisesRegex(Blocked, 'origin'):
            bind(self.template, self.p, self.group, self.actors)
        self.template['entrypoint']['origin'] = 'https://pre.invalid'
        self.actors['c_temp'] = self.actors['c_third']
        group = {'label': FRESH, 'roles': {'driver': 'c_third', 'member': 'c_temp'}}
        with self.assertRaisesRegex(Blocked, 'isolation'):
            bind(self.template, self.p, group, self.actors)
        self.p['case_groups'] = {'bad': dict(self.group, kits=['kit-friend'])}
        with self.assertRaisesRegex(Blocked, 'isolation'):
            kit_groups(self.p)

    def test_preflight_classifies_without_disclosing_headers(self):
        def get(url, h):
            if 'friend-connections?' in url:
                self.assertNotIn('Authorization', h)
                return 503, {'data': {'error_code': 'auth_dependency_unavailable'}}
            if url.endswith('/friends'):
                return 200, {'success': True, 'data': []}
            name = h['Authorization'].split('-')[-1]
            return 200, {'success': True, 'data': {'bot_uuid': name, 'visibility': 'protected'}}
        checks = probe(self.p, self.accounts, self.actors, get)
        self.assertNotIn('secret', str(checks))
        self.assertNotIn('session-', str(checks))
        self.assertEqual(len(checks['legacy']), 7)
        for kit, reason in [('kit-draft-delivery', None), ('kit-edge-admission', None),
                            ('kit-network-status', 'auth_dependency_unavailable'),
                            ('kit-webhook-subscription', 'external_receiver_and_signing_key')]:
            self.assertEqual(gate(KIT_SPECS[kit], self.group, self.template, checks), reason)
        fresh = {'label': FRESH, 'roles': {'driver': 'c_third', 'member': 'c_temp'}}
        self.assertEqual(gate(KIT_SPECS['kit-friend'], fresh, None, checks), 'auth_dependency_unavailable')
        checks['collaboration']['C']['category'] = 'ok'
        self.assertEqual(gate(KIT_SPECS['kit-friend'], fresh, None, checks), 'fresh_bot_required')
        self.template['actors']['driver']['visibility'] = 'public'
        self.assertEqual(gate(KIT_SPECS['kit-channel-cli'], self.group, self.template, checks),
                         'visibility_precondition')
        self.group['roles'].update(engineering='a_member', qa='a_qa')
        self.assertEqual(gate(KIT_SPECS['kit-collaboration-team'], self.group, self.template, checks),
                         'friend_precondition')

    def test_preflight_accepts_public_v1_collaboration_envelope(self):
        def get(url, headers):
            if 'friend-connections?' in url:
                self.assertNotIn('Authorization', headers)
                return 200, {
                    'code': 20000, 'message': 'ok', 'request_id': 'r' * 36,
                    'data': {'items': [], 'page': 1, 'page_size': 100, 'total': 0},
                    'traceId': 'trace-value',
                }
            if url.endswith('/friends'):
                return 200, {'success': True, 'data': []}
            name = headers['Authorization'].split('-')[-1]
            return 200, {'success': True, 'data': {'bot_uuid': name, 'visibility': 'protected'}}

        checks = probe(self.p, self.accounts, self.actors, get)
        self.assertEqual(checks['collaboration'], {
            'A': {'code': 200, 'category': 'ok', 'envelope': 'public-v1'},
            'B': {'code': 200, 'category': 'ok', 'envelope': 'public-v1'},
            'C': {'code': 200, 'category': 'ok', 'envelope': 'public-v1'},
        })

    def test_preflight_collaboration_shape_matrix_and_disclosure(self):
        def probe_with(doc, code=200):
            def get(url, headers):
                if 'friend-connections?' in url:
                    return code, doc
                if url.endswith('/friends'):
                    return 200, {'success': True, 'data': []}
                name = headers['Authorization'].split('-')[-1]
                return 200, {'success': True,
                             'data': {'bot_uuid': name, 'visibility': 'protected'}}
            return probe(self.p, self.accounts, self.actors, get)

        public = {'code': 20000, 'message': 'ok', 'request_id': 'r' * 36,
                  'data': {'items': [], 'page': 1, 'page_size': 100, 'total': 0}}
        with_friend_row = {'items': [{'actor': {'actor_type': 'bot', 'id': 'friend-bounded'}}],
                           'page': 1, 'page_size': 100, 'total': 1}
        station = {'success': True, 'data': {'items': [], 'total': 0}}
        rows = [
            ('public-ok', public, 'public-v1', 'ok'),
            ('public-ok-bounded-row', {**public, 'data': with_friend_row}, 'public-v1', 'ok'),
            ('station-success-ok', station, 'station-success', 'ok'),
            ('public-code-drift', {**public, 'code': 20001}, None, 'unexpected_response'),
            ('public-request-id-empty', {**public, 'request_id': ''}, None, 'unexpected_response'),
            ('public-message-drift', {**public, 'message': 20000}, None, 'unexpected_response'),
            ('public-data-missing', {k: v for k, v in public.items() if k != 'data'}, None,
             'unexpected_response'),
            ('public-items-not-list', {**public, 'data': {**public['data'], 'items': {}}}, None,
             'unexpected_response'),
            ('public-items-over-bounded', {**public, 'data': {
                **public['data'],
                'items': [{'i': index} for index in range(101)], 'total': 101}}, None,
             'unexpected_response'),
            ('public-page-zero', {**public, 'data': {**public['data'], 'page': 0}}, None,
             'unexpected_response'),
            ('public-page-string', {**public, 'data': {**public['data'], 'page': '1'}}, None,
             'unexpected_response'),
            ('public-total-negative', {**public, 'data': {**public['data'], 'total': -1}}, None,
             'unexpected_response'),
            ('public-total-below-rows', {**public, 'data': {
                **public['data'],
                'items': [{'i': 0}, {'i': 1}], 'total': 1}}, None, 'unexpected_response'),
            ('public-page-size-negative', {**public, 'data': {
                **public['data'], 'page_size': -1}}, None, 'unexpected_response'),
            ('public-page-size-over-max', {**public, 'data': {
                **public['data'], 'page_size': 101}}, None, 'unexpected_response'),
            ('public-page-size-below-rows', {**public, 'data': {
                **public['data'], 'items': [{'i': 0}], 'page_size': 0, 'total': 1}}, None,
             'unexpected_response'),
            ('station-page-wrong-type', {**station, 'data': {
                **station['data'], 'page': '1'}}, None, 'unexpected_response'),
            ('station-total-negative', {**station, 'data': {
                **station['data'], 'total': -1}}, None, 'unexpected_response'),
            ('station-items-not-list', {**station, 'data': {
                **station['data'], 'items': {}}}, None, 'unexpected_response'),
            ('nonconforming-empty-body', {}, None, 'unexpected_response'),
            ('public-503-signature', {'data': {
                'error_code': 'auth_dependency_unavailable'}}, None,
             'auth_dependency_unavailable'),
        ]
        for label, doc, envelope, category in rows:
            with self.subTest(label=label), self.subTest(code=200 if '503' not in label else 503):
                checks = probe_with(doc, 503 if '503' in label else 200)
                row = checks['collaboration']['A']
                self.assertEqual(row['category'], category, label)
                self.assertEqual(row['envelope'], envelope, label)
                self.assertEqual(row['code'], 503 if '503' in label else 200, label)
        for key in ('B', 'C'):
            self.assertEqual(checks['collaboration'][key]['category'],
                             'auth_dependency_unavailable')

        leak_doc = {'code': 20000, 'message': 'ok', 'request_id': 'session-shape-leak',
                    'data': {'items': [{'actor': {'id': 'secret-leak'}}],
                             'page': 1, 'page_size': 100, 'total': 1}}
        checks = probe_with(leak_doc)
        rendered = str(checks)
        self.assertNotIn('secret-leak', rendered)
        self.assertNotIn('session-shape-leak', rendered)
        self.assertNotIn('friend-bounded', rendered)
        self.assertEqual(checks['legacy']['a_driver']['count'], 0)

    def test_fresh_baseline_accepts_both_native_envelopes(self):
        documents = (
            {'code': 20000, 'message': 'ok', 'request_id': 'r' * 36,
             'data': {'items': [], 'page': 1, 'page_size': 20, 'total': 0}},
            {'success': True, 'data': {'items': [], 'total': 0}},
        )
        for listing in documents:
            with patch('tri_account.fresh.Runner') as factory:
                runner = factory.return_value
                self.fake_fresh(runner)
                runner.list_connections.return_value = listing
                with self.assertRaises(RuntimeError):
                    with fresh_member(self.p, self.accounts, self.actors, self.root,
                                      lambda url: True) as scoped:
                        self.assertEqual(scoped['c_temp']['bot_id'], 'brand-new:user-C')
                        raise RuntimeError('baseline accepted')
                runner.list_connections.assert_called_once()
                runner.delete_temp_bot.assert_called_once_with(self.accounts['C'], 'brand-new')
        for bad in (
                {'code': 20000, 'message': 'ok', 'request_id': 'r' * 36,
                 'data': {'items': [], 'page': 0, 'page_size': 20, 'total': 0}},
                {'success': True, 'data': {'items': [], 'total': 1}},
                {'success': True},
                {},
        ):
            with patch('tri_account.fresh.Runner') as factory:
                runner = factory.return_value
                self.fake_fresh(runner)
                runner.list_connections.return_value = bad
                with self.assertRaisesRegex(Blocked, 'fresh_bot_baseline'):
                    with fresh_member(self.p, self.accounts, self.actors, self.root,
                                      lambda url: True):
                        self.fail('drifted listing must block the fresh baseline')
                runner.delete_temp_bot.assert_called_once_with(self.accounts['C'], 'brand-new')

    def test_online_refresh_is_default_and_can_be_disabled(self):
        self.assertTrue(parse_args(['--state-dir', str(self.root / 'state')]).refresh_cookies)
        self.assertFalse(parse_args(['--state-dir', str(self.root / 'state'),
                                     '--no-refresh-cookies']).refresh_cookies)

    @patch('tri_account_preprod_run.subprocess.run')
    def test_refresh_account_cookies_runs_each_account_script_without_output(self, run):
        run.return_value.returncode = 0
        for key in ('A', 'B', 'C'):
            script = Path(self.p['accounts'][key]['account_dir']) / 'regenerate-cookie-token.sh'
            script.write_text('#!/bin/sh\nexit 0\n')
            script.chmod(0o700)

        refresh_account_cookies(self.p, timeout=7)

        self.assertEqual(run.call_count, 3)
        for call in run.call_args_list:
            args, kwargs = call
            self.assertEqual(args[0], [str(Path(kwargs['cwd']) / 'regenerate-cookie-token.sh')])
            self.assertIs(kwargs['stdin'], __import__('subprocess').DEVNULL)
            self.assertIs(kwargs['stdout'], __import__('subprocess').DEVNULL)
            self.assertIs(kwargs['stderr'], __import__('subprocess').DEVNULL)
            self.assertEqual(kwargs['timeout'], 7)

    def fake_fresh(self, runner):
        runner.create_temp_bot.return_value = ('brand-new', 'https://approval.invalid', {})
        runner.list_connections.return_value = {'success': True, 'data': {'items': [], 'total': 0}}
        runner.list_pending.return_value = runner.list_connections.return_value
        runner.list_bot_groups.return_value = []

    @patch('tri_account.fresh.Runner')
    def test_fresh_cleanup_after_denial_and_runner_error(self, factory):
        runner = factory.return_value
        self.fake_fresh(runner)
        for accepted, error in [(False, Blocked), (True, RuntimeError)]:
            runner.reset_mock()
            with self.assertRaises(error):
                with fresh_member(self.p, self.accounts, self.actors, self.root, lambda url: accepted) as scoped:
                    self.assertEqual(scoped['c_temp']['bot_id'], 'brand-new:user-C')
                    self.assertNotIn('c_temp', self.actors)
                    raise RuntimeError('child failed')
            self.assertEqual(runner.wait_temp_bot_issued.called, accepted)
            runner.delete_temp_bot.assert_called_once_with(self.accounts['C'], 'brand-new')
            runner.authorize_temp_bot.assert_not_called()

    @patch('tri_account.fresh.Runner')
    def test_fresh_never_deletes_known_or_ambiguous_ids(self, factory):
        runner = factory.return_value
        for bot in ('c_third', 'a_driver', 'other:user-A', ''):
            runner.create_temp_bot.return_value = (bot, 'https://approval.invalid', {})
            with self.assertRaisesRegex(Blocked, 'fresh_identity_unconfirmed'):
                with fresh_member(self.p, self.accounts, self.actors, self.root, lambda url: True):
                    self.fail('invalid fixture was yielded')
        runner.delete_temp_bot.assert_not_called()
        runner.ensure_temp_protected.assert_not_called()

    @patch('tri_account.fresh.Runner')
    def test_fresh_write_gate_and_cleanup_override(self, factory):
        kit = 'kit-friend'
        runner = factory.return_value
        self.fake_fresh(runner)
        runner.delete_temp_bot.side_effect = RuntimeError('sensitive')
        group = {'label': FRESH, 'roles': {'driver': 'c_third', 'member': 'c_temp'}}
        src = self.root / 'inventory.json'
        src.write_text(json.dumps(self.p))
        checks = {'legacy': {'c_third': {'visibility': 'private', 'friends': []}},
                  'collaboration': {'C': {}}}
        with patch('tri_account.__main__.DEFAULT_PROFILE', src), \
                patch('tri_account.__main__.kit_groups', return_value={kit: group}), \
                patch('tri_account.__main__.probe', return_value=checks), \
                patch('tri_account.__main__.fixed_diff', return_value={'status': 'PASS', 'unverified': [], 'changed': {}}), \
                patch('tri_account.__main__.compile_kit', side_effect=[(None, {}, 0)] * 4 + [
                    ({'actors': {'member': {'visibility': 'protected'}}}, {}, 0)]), \
                patch('tri_account.__main__.execute', return_value={'status': 'PASS'}) as child:
            for api, callback, reason in [('auth_dependency_unavailable', True, 'auth_dependency_unavailable'),
                                          ('ok', False, 'fresh_bot_required'),
                                          ('ok', True, 'fresh_bot_token_required'),
                                          ('ok', True, 'fresh_cleanup_unconfirmed')]:
                state = self.root / reason
                checks['collaboration']['C']['category'] = api
                args = parse_args(['--profile', str(src), '--state-dir', str(state), '--kit', kit,
                                   '--allow-write', '--no-refresh-cookies', '--run-id', 'example',
                                   '--confirm-run-id', 'example'])
                self.assertEqual(run(args, approve=(lambda url: True) if callback else None,
                                     issued_credential=issued if reason == 'fresh_cleanup_unconfirmed' else None), 2)
                row, = json.loads((state / 'summary.json').read_text())
                self.assertEqual((row['status'], row['category']), ('BLOCKED', reason))
                if reason != 'fresh_cleanup_unconfirmed':
                    factory.assert_not_called()
                    child.assert_not_called()
        child.assert_called_once()
        runner.delete_temp_bot.assert_called_once_with(self.accounts['C'], 'brand-new')

    def test_cli_temp_bot_authorize_needs_unique_fresh_write_kits(self):
        """Auto-authorization is limited to an explicit fresh batch."""
        fresh = 'kit-friend'
        argv = ['--profile', str(self.root / 'inventory.json'),
                '--state-dir', str(self.root / 'state'), '--kit', fresh,
                '--allow-write', '--authorize-temp-bot', '--no-refresh-cookies',
                '--run-id', 'example', '--confirm-run-id', 'example']
        args = parse_args(argv)
        self.assertTrue(args.authorize_temp_bot)

        missing_write = [part for part in argv if part != '--allow-write']
        with self.assertRaisesRegex(Blocked, 'confirmation'):
            parse_args(missing_write)
        no_kit = [part for part in argv if part != fresh and part != '--kit']
        with self.assertRaisesRegex(Blocked, 'confirmation'):
            parse_args(no_kit)
        with self.assertRaisesRegex(Blocked, 'confirmation'):
            parse_args(argv + ['--kit', 'kit-network-status'])
        with self.assertRaisesRegex(Blocked, 'confirmation'):
            parse_args(argv + ['--kit', fresh])

    @patch('tri_account.fresh.Runner')
    def test_cli_fresh_execution_and_resource_boundary(self, factory):
        src = self.root / 'inventory.json'
        src.write_text(json.dumps(self.p))
        group = {'label': FRESH, 'roles': {'driver': 'c_third', 'member': 'c_temp'}}
        runner = factory.return_value
        self.fake_fresh(runner)
        for kit, expected in [('kit-edge-friend-conn', 'pass'),
                              ('kit-edge-friend-requests', 'child_blocked'),
                              ('kit-edge-friend-mutation', 'fresh_child_retains_bots'),
                              ('kit-b19-private-friend-reject', 'fresh_child_retains_bots'),
                              ('kit-b6-owner-friend-roster', 'fresh_child_retains_bots')]:
            factory.reset_mock()
            state = self.root / kit
            checks = {'legacy': {'c_third': {'visibility': 'private', 'friends': []}},
                      'collaboration': {'C': {'category': 'ok'}}}
            with self.subTest(kit=kit), patch('tri_account.__main__.DEFAULT_PROFILE', src), \
                    patch('tri_account.__main__.kit_groups', return_value={kit: group}), \
                    patch('tri_account.__main__.refresh_account_cookies') as refresh, \
                    patch('tri_account.__main__.probe', return_value=checks), \
                patch('tri_account.__main__.fixed_diff', return_value={'status': 'PASS', 'unverified': [], 'changed': {}}), \
                    patch('tri_account.__main__.compile_kit', side_effect=[(None, {}, 0),
                          ({'actors': {'member': {'visibility': 'protected'}}}, {}, 0)]), \
                    patch('tri_account.__main__.execute', return_value={'status': 'PASS', 'category': 'pass'}) as child:
                if expected == 'child_blocked':
                    child.side_effect = Blocked('child_blocked')
                rc = main(['--profile', str(src), '--state-dir', str(state), '--kit', kit,
                           '--allow-write', '--authorize-temp-bot', '--run-id', 'example', '--confirm-run-id', 'example'])
                refresh.assert_called_once_with(self.p)
                row, = json.loads((state / 'summary.json').read_text())
                self.assertEqual(rc, 0 if expected == 'pass' else 2)
                self.assertEqual(row['category'], expected)
                if expected == 'fresh_child_retains_bots':
                    factory.assert_not_called()
                    child.assert_not_called()
                else:
                    runner.authorize_temp_bot.assert_called_once()
                    child.assert_called_once()
                    runner.delete_temp_bot.assert_called_once()
                    self.assertEqual(row['temp_cleanup'], 'deleted')

    @patch('tri_account.fresh.Runner')
    def test_shared_fresh_batch_order_isolation_and_cleanup(self, factory):
        src = self.root / 'inventory.json'
        src.write_text(json.dumps(self.p))
        group = {'label': FRESH, 'roles': {'driver': 'c_third', 'member': 'c_temp'}}
        kits = ['kit-edge-friend-conn', 'kit-edge-friend-requests', 'kit-friend']
        checks = {'legacy': {'c_third': {'visibility': 'private', 'friends': []}},
                  'collaboration': {'C': {'category': 'ok'}}}
        for mode in ('ok', 'pending', 'cleanup', 'child_error', 'no_provider', 'provider_error'):
            runner = factory.return_value
            runner.reset_mock(side_effect=True)
            self.fake_fresh(runner)
            if mode == 'pending':
                runner.list_pending.side_effect = [runner.list_pending.return_value,
                    {'success': True, 'data': {'items': [{}], 'total': 1}}]
            if mode == 'cleanup':
                runner.delete_temp_bot.side_effect = RuntimeError('not for publication')
            state = self.root / mode
            with self.subTest(mode=mode), patch('tri_account.__main__.DEFAULT_PROFILE', src), \
                    patch('tri_account.__main__.kit_groups', return_value=dict.fromkeys(kits, group)), \
                    patch('tri_account.__main__.refresh_account_cookies') as refresh, \
                    patch('tri_account.__main__.probe', return_value=checks), \
                patch('tri_account.__main__.fixed_diff', return_value={'status': 'PASS', 'unverified': [], 'changed': {}}), \
                    patch('tri_account.__main__.compile_kit', side_effect=[(None, {}, 0)]*3 + [
                        ({'actors': {'member': {'visibility': 'protected'}}}, {}, 0)]*3) as bind_kit, \
                    patch('tri_account.__main__.execute', return_value={'status': 'PASS', 'category': 'pass'}) as child:
                if mode == 'child_error':
                    child.side_effect = RuntimeError('not for publication')
                argv = (['--profile', str(src), '--state-dir', str(state), '--allow-write',
                           '--authorize-temp-bot', '--run-id', 'example', '--confirm-run-id', 'example']
                          + [part for kit in reversed(kits) for part in ('--kit', kit)])
                def provider(**identity):
                    if mode == 'provider_error':
                        raise RuntimeError('not for publication')
                    return issued(**identity)
                rc = main(argv) if mode == 'no_provider' else run(parse_args(argv), issued_credential=provider)
                refresh.assert_called_once()
                runner.create_temp_bot.assert_called_once()
                runner.authorize_temp_bot.assert_called_once()
                runner.delete_temp_bot.assert_called_once()
                self.assertNotIn('c_temp', checks['legacy'])
                self.assertEqual(rc, 0 if mode == 'ok' else 2)
                order = [call.args[2].name for call in child.call_args_list]
                count = {'pending': 1, 'child_error': 1, 'no_provider': 2, 'provider_error': 2}.get(mode, 3)
                self.assertEqual(order, kits[:count])
                self.assertEqual(len({call.args[3] for call in child.call_args_list}), len(order))
                self.assertEqual({c.args[4]['c_temp']['bot_id'] for c in bind_kit.call_args_list[3:]},
                                 {'brand-new:user-C'})
                rows = json.loads((state / 'summary.json').read_text())
                self.assertNotIn('not for publication', json.dumps(rows))
                self.assertNotIn('issued-for-test-only', json.dumps(rows))
                if mode == 'no_provider':
                    self.assertNotIn('temp_cleanup', rows[-1])
                self.assertEqual({r['temp_cleanup'] for r in rows if 'temp_cleanup' in r},
                                 {'unconfirmed' if mode == 'cleanup' else 'deleted'})
                expected = {'ok': ['pass']*3, 'pending': ['pass'] + ['fresh_pending_baseline']*2,
                            'cleanup': ['fresh_cleanup_unconfirmed']*3, 'child_error': ['fresh_run']*3,
                            'no_provider': ['pass']*2 + ['fresh_bot_token_required'],
                            'provider_error': ['pass']*2 + ['fresh_bot_token_unavailable']}
                self.assertEqual([r['category'] for r in rows], expected[mode])

    @patch('tri_account.fresh.Runner')
    def test_pair_cleanup_checks_both_directions_and_rereads_pending(self, factory):
        runner = factory.return_value
        self.fake_fresh(runner)
        empty = runner.list_pending.return_value
        driver = self.actors['c_third']
        temp = {'bot_id': 'brand-new:user-C', 'account': 'C'}
        scoped = {**self.actors, 'c_temp': temp}
        source = {'type': 'bot', 'id': driver['bot_id']}
        target = {'type': 'bot', 'id': temp['bot_id']}

        def page(*items):
            return {'success': True, 'data': {'items': list(items), 'total': len(items)}}

        pending = {'from_actor': source, 'to_actor': target, 'status': 'pending', 'request_id': 'one'}
        reverse = {**pending, 'from_actor': target, 'to_actor': source, 'request_id': 'two'}
        runner.list_pending.side_effect = [page(pending, reverse), empty, empty, empty]
        runner.list_connections.side_effect = [page({'actor': source}), empty, empty]
        cleanup_pair(runner, self.accounts['C'], scoped)
        caller, member = runner.revoke_friendship.call_args.args
        self.assertEqual((caller['bot'], member['bot']), (driver, temp))
        runner.decide_friend_request.assert_called_once_with(member, 'one', 'reject')
        self.assertEqual(runner.list_connections.call_args.args, (caller,))

        runner.list_pending.side_effect = None
        runner.list_connections.side_effect = [page({'actor': source}), empty, page({'actor': target})]
        with self.assertRaisesRegex(Blocked, 'fresh_pair_cleanup_unconfirmed'):
            cleanup_pair(runner, self.accounts['C'], scoped)
        runner.reset_mock()
        runner.list_pending.return_value = page({**pending, 'to_actor': {'type': 'bot', 'id': 'other'}})
        with self.assertRaisesRegex(Blocked, 'fresh_pair_cleanup_unconfirmed'):
            cleanup_pair(runner, self.accounts['C'], scoped)
        runner.decide_friend_request.assert_not_called()
        runner.revoke_friendship.assert_not_called()

    def test_friend_binary_override_is_rejected(self):
        for option in ('--friend-cli-binary', '--friend-cli-sha256'):
            with self.assertRaises(SystemExit):
                parse_args(['--state-dir', str(self.root / 'state'), option, 'custom'])

    def friend_template(self):
        from test_friend_cli_runner import profile_value
        group = {'label': FRESH, 'roles': {'driver': 'c_third', 'member': 'c_temp'}}
        kit = 'kit-friend'
        template = profile_value(gateway=True)
        template['entrypoint']['origin'] = self.p['environment']['bcs_origin']
        template['human']['user_id'] = 'user-A'
        for actor in template['actors'].values():
            actor['owner_id'] = 'user-A'
        base = self.root / 'A' / 'kits' / kit
        base.mkdir(parents=True)
        (base / 'profile.json').write_text(json.dumps(template))
        return kit, group, template, base

    def test_fresh_member_token_binding_and_snapshot(self):
        kit, group, template, base = self.friend_template()
        snapshot = self.root / 'snapshot'
        def compile_for(actors):
            return compile_kit(kit, group, self.p, self.accounts, actors, snapshot)
        self.assertEqual(compile_for(self.actors), (None, {}, 0))
        leased = {**self.actors, 'c_temp': {'bot_id': 'new:user-C', 'account': 'C'}}
        with self.assertRaisesRegex(Blocked, 'fresh_bot_token_required'):
            compile_for(leased)
        for invalid in ({'owner_id': 'user-A'}, {'bot_id': 'stale:user-C'}, {'token': ''},
                        {'token': 'secret-a_driver'}, {'token': 'secret-c_third'}, {'token': 'session-C'}):
            with self.assertRaisesRegex(Blocked, 'fresh_bot_token_'):
                with_issued_member(lambda **kw: {**issued(**kw), **invalid}, self.accounts, leased)
        self.assertFalse(snapshot.exists())
        scoped = with_issued_member(issued, self.accounts, leased)
        data, values, _ = compile_for(scoped)
        self.assertNotIn('token', leased['c_temp'])
        self.assertEqual(data['auth']['kind'], 'human-cookie-with-owned-role-bot-token')
        self.assertEqual(values, {'BCS_E2E_HUMAN_COOKIE': 'session-C',
                                  'BCS_E2E_DRIVER_BOT_TOKEN': 'secret-c_third',
                                  'BCS_E2E_MEMBER_BOT_TOKEN': 'issued-for-test-only'})
        for secret in values.values():
            self.assertNotIn(secret, (snapshot / 'profile.json').read_text())
        self.assertEqual(json.loads((base / 'profile.json').read_text()), template)

    @patch('tri_account.fresh.Runner')
    def test_cli_owner_helper_is_lease_scoped_and_errors_are_redacted(self, factory):
        kit, group, _, _ = self.friend_template()
        src = self.root / 'inventory.json'
        src.write_text(json.dumps(self.p))
        checks = {'legacy': {'c_third': {'visibility': 'private', 'friends': []}},
                  'collaboration': {'C': {'category': 'ok'}}}
        helper = self.root / 'issue'
        argv = ['--profile', str(src), '--kit', kit, '--allow-write', '--authorize-temp-bot',
                '--run-id', 'example', '--confirm-run-id', 'example', '--temp-credential-helper', str(helper)]
        for name, code, category in (
                ('ok', '', 'pass'),
                ('owner', 'reply.update(owner_id="other")', 'fresh_bot_token_binding'),
                ('bot', 'reply.update(bot_id="stale:user-C")', 'fresh_bot_token_binding'),
                ('env', 'reply.update(environment="other")', 'fresh_bot_token_binding'),
                ('fixed', 'reply.update(session_token="secret-c_third")', 'fresh_bot_token_binding'),
                ('extra', 'reply.update(extra=True)', 'fresh_bot_token_binding'),
                ('bad', 'print("not-json")', 'fresh_bot_token_unavailable'),
                ('exit', 'sys.exit("private diagnostic")', 'fresh_bot_token_unavailable')):
            runner = factory.return_value
            runner.reset_mock()
            self.fake_fresh(runner)
            state = self.root / name
            helper.write_text(f"#!{sys.executable}\n" +
                              'import json, os, sys\n'
                              'assert "SENSITIVE_TEST_VAR" not in os.environ\n'
                              'req = json.load(sys.stdin)\n'
                              'assert req == dict(environment="pre", owner_id="user-C", bot_id="brand-new:user-C")\n'
                              'reply = dict(req, session_token="issued-for-test-only")\n'
                              + code + '\nprint(json.dumps(reply))\n')
            helper.chmod(0o700)
            with self.subTest(mode=name), patch.dict(os.environ, SENSITIVE_TEST_VAR='private'), \
                    patch('tri_account.__main__.DEFAULT_PROFILE', src), \
                    patch('tri_account.__main__.kit_groups', return_value={kit: group}), \
                    patch('tri_account.__main__.refresh_account_cookies'), \
                    patch('tri_account.__main__.probe', return_value=checks), \
                patch('tri_account.__main__.fixed_diff', return_value={'status': 'PASS', 'unverified': [], 'changed': {}}), \
                    patch('tri_account.__main__.execute', return_value={'status': 'PASS', 'category': 'pass'}) as child:
                rc = main(argv + ['--state-dir', str(state)])
                row, = json.loads((state / 'summary.json').read_text())
                self.assertEqual(row['category'], category)
                runner.delete_temp_bot.assert_called_once_with(self.accounts['C'], 'brand-new')
                self.assertEqual(row['temp_cleanup'], 'deleted')
                self.assertEqual(rc, 0 if name == 'ok' else 2)
                if name == 'ok':
                    values = child.call_args.args[4]
                    self.assertEqual(values['BCS_E2E_DRIVER_BOT_TOKEN'], 'secret-c_third')
                    self.assertEqual(values['BCS_E2E_MEMBER_BOT_TOKEN'], 'issued-for-test-only')
                    self.assertEqual(row['pair_cleanup'], 'verified')
                else:
                    child.assert_not_called()
                for file in state.rglob('*.json'):
                    self.assertNotRegex(file.read_text(), 'issued-for-test-only|private diagnostic|secret-c_third')

    def test_owner_helper_rejects_unsafe_path_and_conflicting_admission(self):
        from tri_account.issuer import owner_issuer
        helper = self.root / 'issue'
        helper.write_text('not executed')
        helper.chmod(0o755)
        link = self.root / 'link'
        link.symlink_to(helper)
        for path in (helper, self.root / 'missing', Path('relative')):
            with self.assertRaisesRegex(Blocked, 'fresh_bot_issuer_invalid'):
                owner_issuer(path, 'pre')
        helper.chmod(0o700)
        with self.assertRaisesRegex(Blocked, 'fresh_bot_issuer_invalid'):
            owner_issuer(link, 'pre')
        argv = ['--state-dir', str(self.root / 'state'), '--temp-credential-helper', str(helper),
                '--allow-write', '--run-id', 'example', '--confirm-run-id', 'example']
        for suffix in (['--kit', 'kit-friend'], ['--authorize-temp-bot', '--kit', 'kit-edge-friend-conn']):
            with self.assertRaisesRegex(Blocked, 'confirmation'):
                parse_args(argv + suffix)
        args = parse_args(argv + ['--authorize-temp-bot', '--kit', 'kit-friend'])
        with self.assertRaisesRegex(Blocked, 'confirmation'):
            run(args, issued_credential=issued)

    def test_cli_temp_bot_authorize_rejects_conflicting_callback(self):
        """A process-level callback conflicts with auto authorization."""
        src = self.root / 'inventory.json'
        src.write_text(json.dumps(self.p))
        kit = 'kit-friend'
        args = parse_args(['--profile', str(src), '--state-dir', str(self.root / 'state'),
                           '--kit', kit, '--allow-write', '--authorize-temp-bot',
                           '--no-refresh-cookies', '--run-id', 'example', '--confirm-run-id', 'example'])
        group = {'label': FRESH, 'roles': {'driver': 'c_third', 'member': 'c_temp'}}
        with patch('tri_account.__main__.DEFAULT_PROFILE', src), \
                patch('tri_account.__main__.refresh_account_cookies') as refresh, \
                patch('tri_account.__main__.kit_groups', return_value={kit: group}), \
                patch('tri_account.__main__.inventory', return_value=(self.accounts, self.actors)), \
                patch('tri_account.__main__.fresh_lease') as fresh_member_patch:
            with self.assertRaisesRegex(Blocked, 'confirmation'):
                run(args, approve=lambda url: True)
        refresh.assert_not_called()
        fresh_member_patch.assert_not_called()

    @patch('tri_account.fresh.Runner')
    def test_fresh_auto_authorize_replays_once_and_cleans_up(self, factory):
        runner = factory.return_value
        self.fake_fresh(runner)
        with fresh_member(self.p, self.accounts, self.actors, self.root,
                          authorize=True) as scoped:
            self.assertEqual(scoped['c_temp'], {'account': 'C', 'bot_id': 'brand-new:user-C'})
            self.assertNotIn('c_temp', self.actors)
        self.assertEqual(runner.create_temp_bot.call_args.args, (self.accounts['C'],))
        self.assertFalse(runner.create_temp_bot.call_args.kwargs)
        self.assertEqual(runner.authorize_temp_bot.call_args.args, (
            self.accounts['C'], 'brand-new', 'https://approval.invalid'))
        runner.post_temp_bot_auth_status.assert_called_once_with(self.accounts['C'], 'brand-new', {})
        runner.wait_temp_bot_issued.assert_called_once_with(self.accounts['C'], 'brand-new')
        runner.ensure_temp_protected.assert_called_once_with(self.accounts['C'], 'brand-new')
        runner.authorize_temp_bot.assert_called_once()
        runner.delete_temp_bot.assert_called_once_with(self.accounts['C'], 'brand-new')

    @patch('tri_account.fresh.Runner')
    def test_fresh_auto_authorization_failure_cleans_temp_bot(self, factory):
        runner = factory.return_value
        self.fake_fresh(runner)
        runner.authorize_temp_bot.side_effect = RuntimeError('sensitive playwright error')
        with self.assertRaisesRegex(Blocked, 'fresh_setup_failed'):
            with fresh_member(self.p, self.accounts, self.actors, self.root, approve=None,
                              authorize=True):
                self.fail('authorization failure must not yield a temporary actor')
        runner.authorize_temp_bot.assert_called_once()
        runner.post_temp_bot_auth_status.assert_not_called()
        runner.wait_temp_bot_issued.assert_not_called()
        runner.ensure_temp_protected.assert_not_called()
        runner.delete_temp_bot.assert_called_once_with(self.accounts['C'], 'brand-new')

    @patch('tri_account.fresh.Runner')
    def test_fresh_auto_authorize_delete_failure_is_fail_closed(self, factory):
        runner = factory.return_value
        self.fake_fresh(runner)
        runner.delete_temp_bot.side_effect = RuntimeError('sensitive deletion error')
        with self.assertRaisesRegex(Blocked, 'fresh_cleanup_unconfirmed'):
            with fresh_member(self.p, self.accounts, self.actors, self.root, approve=None,
                              authorize=True):
                pass
        runner.authorize_temp_bot.assert_called_once()
        runner.delete_temp_bot.assert_called_once_with(self.accounts['C'], 'brand-new')

    def test_no_network_or_overwrite_during_compile(self):
        kit = 'kit-network-status'
        folder = self.root / 'A' / 'kits' / kit
        folder.mkdir(parents=True)
        template = folder / KIT_SPECS[kit].profile
        template.write_text(json.dumps(self.template))
        src = self.root / 'inventory.json'
        src.write_text(json.dumps(self.p))
        state = self.root / 'out'
        argv = ['--profile', str(src), '--state-dir', str(state), '--kit', kit]
        with patch('tri_account.__main__.kit_groups', return_value={kit: self.group}), \
                patch('tri_account.__main__.probe') as get, patch('tri_account.__main__.execute') as child:
            self.assertEqual(main(argv), 0)
            self.assertEqual(main(argv), 2)
            get.assert_not_called()
            child.assert_not_called()
        self.assertEqual(json.loads(template.read_text()), self.template)
        generated = state / 'profiles' / kit / template.name
        self.assertEqual(generated.stat().st_mode & 0o777, 0o600)
        self.assertNotIn('secret', generated.read_text())
        with self.assertRaisesRegex(Blocked, 'confirmation'):
            parse_args(argv + ['--allow-write', '--run-id', 'round', '--confirm-run-id', 'another'])
