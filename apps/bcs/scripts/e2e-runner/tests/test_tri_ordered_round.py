"""No HTTP, owner files, real CLI, or credentials."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tri_account import __main__ as entry, operator_trio as trio
from tri_account.bindings import Blocked
from tri_plan_fixture import plan_profile
from tri_account.capacity import live_ids
from tri_account.edge_peers import PeerGuard
from tri_account.order import EDGE, READS, SHARED_ORDER, TRIO


class OrderTests(unittest.TestCase):
    @patch.object(entry, 'read_json', new=lambda _: plan_profile())
    def test_plan_uses_no_inventory_or_state_and_interleaves_no_writes(self):
        ordered = [*READS, *SHARED_ORDER, TRIO, *EDGE]
        args = ['--plan'] + [s for k in reversed(ordered) for s in ('--kit', k)]
        with patch.object(entry, 'inventory') as inventory, redirect_stdout(io.StringIO()) as output:
            self.assertEqual(entry.main(args), 0)
        inventory.assert_not_called()
        plan = json.loads(output.getvalue())
        self.assertEqual([r['kit'] for r in plan], ordered)
        self.assertEqual([r['temp_slots'] for r in plan], [0, 0, 0, 1, 1, 1, 3, 4, 2, 2, 3])

    def test_separate_write_grants(self):
        write = ['--state-dir', '/unused', '--allow-write', '--run-id', 'a', '--confirm-run-id', 'a']
        mixed = write + ['--kit', READS[0], '--kit', TRIO, '--authorize-temp-bot']
        for argv in (mixed, write + ['--authorize-station-peers', '--kit', next(iter(EDGE))],
                     mixed + ['--ordered-round', '--authorize-station-peers']):
            with self.assertRaises(Blocked):
                entry.parse_args(argv)
        entry.parse_args(mixed + ['--ordered-round'])
        with patch.object(entry, 'refresh_account_cookies') as refresh:
            self.assertEqual(entry.main(write + ['--kit', TRIO, '--authorize-temp-bot']), 2)
            refresh.assert_not_called()

    @patch('tri_account.capacity.http_json')
    def test_only_complete_live_inventory_with_enough_capacity(self, http):
        runner = SimpleNamespace(bot_origin='https://api.invalid', browser_origin='https://web.invalid', timeout=1)
        owner = dict(cookie='fake', user_id='C', capacity=dict(fixed_bots=1, free_slots=4, quota=5))
        def ok(**data):
            return 200, dict(code=200000, data=data), {}
        row = dict(bot_id='fixed', bcn_bot_id='old:C')
        http.side_effect = [ok(ceiling=5), ok(total=1, items=[row])]
        self.assertEqual(live_ids(runner, owner, 4), {'fixed', 'old'})
        self.assertTrue(all(c.args[0] == 'GET' for c in http.call_args_list))
        for ceiling, page in [(4, ok(total=1, items=[row])), (5, ok(total=2, items=[row])),
                              (5, ok(total=0, items=[])), (5, ok(total=2, items=[row, row]))]:
            http.side_effect = [ok(ceiling=ceiling), page]
            with self.assertRaises(Blocked):
                live_ids(runner, owner, 4)

    def test_station_guards_order_collisions_and_exact_receipts(self):
        guard = PeerGuard(next(iter(EDGE)), 'C', {'fixed', 'leased'})
        with self.assertRaises(Blocked):
            guard.reserve('accept')
        for tag in ('cancel', 'reject', 'accept'):
            guard.reserve(tag)
            for bad in ('fixed', 'leased:C', 'other:A', '../unknown', 'x:'):
                with self.assertRaises(Blocked):
                    guard.claim(tag, bad)
            guard.claim(tag, tag + ':C')
        with self.assertRaises(Blocked):
            guard.reserve('accept')
        receipt = dict(status='PASS', operation='cleanup_registered_bots',
                       disposition='REGISTERED_BOTS_DELETED_404_VERIFIED',
                       attempted_count=3, deleted_count=3, verified_count=3, failure_count=0)
        guard.verify(receipt)
        for key in receipt:
            with self.assertRaises(Blocked):
                guard.verify({**receipt, key: None})

    @patch.dict(os.environ, {'BCS_E2E_PREPROD_ORIGIN': 'https://pre.invalid'})
    @patch.object(trio, 'read_json', new=lambda _: plan_profile())
    def test_trio_real_command_parsers_and_cleanup(self):
        import test_operator_cli_runner as captures
        owner = dict(key='C', user_id='owner', cookie='dummy')
        ids = {role: role + ':owner' for role in trio.ROLES}
        team = {r: dict(bot_id=i, account='C') for r, i in ids.items()}
        row, runner, queries = dict(step_pass=0), Mock(), []
        def invoke(role, *, arguments, json_mode, **kwargs):
            tag = captures.operation_tag(list(arguments), json_mode)
            if tag == 'list':
                raw = b'Bots in network: 3'
            elif tag == 'discover':
                queries.append(arguments[-1])
                raw = ids[arguments[-1]].encode()
            else:
                _, raw, _ = captures.output_for(tag, arguments)
            kind, token, cookie = cli._credentials(role)
            self.assertEqual(token, 'issued' if role == 'driver' else '')
            self.assertEqual(cookie, '' if role == 'health' else 'dummy')
            return raw, 0, 1.0, kind
        with tempfile.TemporaryDirectory() as d, patch.object(trio, 'digest'), \
                patch.object(trio.op, 'require_cli_binary'), patch.object(captures, 'BOT_IDS', ids), \
                patch.object(trio, 'verify_baseline'), patch.object(trio, 'cleanup_pair') as cleanup:
            cli = trio.TrioCli(team, owner, 'issued', Path(d))
            cli._invoke = invoke
            trio.exercise(cli, runner, owner, team, row)
        self.assertEqual(row, {'step_pass': 18, 'effects_cleanup': 'verified'})
        self.assertEqual(queries, ['member', 'eng', 'eng', 'member', 'eng'])
        self.assertEqual(cleanup.call_count, 2)
        runner.delete_owned_group.assert_called_once_with(owner, captures.GROUP_ID, 'member:owner')
        self.assertEqual(len(trio.op.OperatorCliRunner.operations), 20)

    @patch.object(entry, 'read_json', new=lambda _: plan_profile())
    def test_mixed_edge_round_blocks_after_unconfirmed_station_cleanup(self):
        kits = ['kit-edge-friend-mutation', 'kit-b19-private-friend-reject']
        rows = []
        def peers(_profile, _accounts, _actors, _root, row, *_args):
            rows.append(row['kit'])
            row['station_cleanup'] = 'unconfirmed'
            raise Blocked('station_cleanup_unconfirmed')
        with tempfile.TemporaryDirectory() as d, \
                patch.object(entry, 'inventory', return_value=({}, {})), \
                patch.object(entry, 'refresh_account_cookies'), \
                patch.object(entry, 'probe', return_value={}), \
                patch.object(entry, 'fixed_diff', return_value={'status': 'PASS', 'unverified': [], 'changed': {}}), \
                patch.object(entry, 'compile_kit', return_value=({}, {}, 0)), \
                patch.object(entry, 'gate', return_value='fresh_bot_required'), \
                patch.object(entry, 'run_peers', side_effect=peers):
            rc = entry.run(entry.parse_args([
                '--state-dir', d + '/run', '--allow-write', '--authorize-temp-bot',
                '--authorize-station-peers', '--run-id', 'test', '--confirm-run-id', 'test',
                '--kit', kits[0], '--kit', kits[1]]))
            summary = json.loads((Path(d) / 'run' / 'summary.json').read_text())
        self.assertEqual(rc, 2)
        self.assertEqual(rows, [kits[0]])
        self.assertEqual(summary[0]['station_cleanup'], 'unconfirmed')
        self.assertEqual(summary[1]['category'], 'prior_cleanup_unconfirmed')
        self.assertFalse(summary[1]['executed'])

    def test_no_id_on_group_error_and_no_already_admitted_shortcut(self):
        team = {role: dict(bot_id=role + ':owner') for role in trio.ROLES}
        cli, runner = Mock(group_id=None), Mock()
        with patch.object(trio, 'verify_baseline'), patch.object(trio, 'cleanup_pair') as cleanup:
            cli.operations = [trio.op.OPERATOR_CLI_FRIEND_REQUEST_CHAT]
            cli.execute.return_value = dict(data=dict(admission='ALREADY_ADMITTED'))
            with self.assertRaisesRegex(Blocked, 'trio_pending_required'):
                trio.exercise(cli, runner, {}, team, dict(step_pass=0))
            cleanup.assert_called_once()
            cli.operations = [trio.op.OPERATOR_CLI_CREATE_GROUP]
            cli.execute.side_effect = ValueError()
            row = dict(step_pass=0)
            with self.assertRaisesRegex(Blocked, 'trio_cleanup_unconfirmed'):
                trio.exercise(cli, runner, {}, team, row)
            self.assertEqual(row['effects_cleanup'], 'unconfirmed')
            runner.delete_owned_group.assert_not_called()
