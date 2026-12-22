"""Failure receipts and real reader contracts must gate subsequent writes."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tri_account.bindings import FIXED, Blocked, kit_groups
from tri_account.catalog import KIT_SPECS
from tri_account.edge_peers import PeerGuard, driver_snapshot, record_station_result
from tri_account.execute import execute
from tri_account.order import schedule
from tri_account.pool import verify_baseline
from tri_account.preflight import fixed_diff, gate, peer_ids
from tri_account.results import cleanup_unconfirmed, summarize_run
from tri_account_preprod_run import Runner
from tri_plan_fixture import plan_profile


DELETED = 'REGISTERED_BOTS_DELETED_404_VERIFIED'
RECEIPT = dict(status='PASS', operation='cleanup_registered_bots', disposition=DELETED,
               attempted_count=2, deleted_count=2, verified_count=2, failure_count=0)


def page(*items):
    return {'success': True, 'data': dict(items=list(items), total=len(items), page=1)}


class CleanupGateTests(unittest.TestCase):
    def test_passed_step_does_not_override_cleanup(self):
        with tempfile.TemporaryDirectory() as root:
            for disposition in ('UNKNOWN_OWNED_BOT_MUTATIONS', 'REGISTERED_TEMPORARY_BOT_RETAINED', DELETED):
                doc = dict(status='PASS', resource_disposition=disposition, steps=[dict(status='PASS')])
                row = summarize_run(Path(root), 0, json.dumps(doc), '')
                self.assertEqual((row['status'], row['effects_cleanup']), ('BLOCKED', 'unconfirmed'))
            self.assertEqual(summarize_run(Path(root), 0, '', '')['effects_cleanup'], 'unconfirmed')

    def test_cleanup_must_be_complete_and_consistent(self):
        good = dict(cleanup=RECEIPT, resource_disposition=DELETED)
        empty = dict(cleanup=dict(RECEIPT, disposition='NOT_REQUIRED', attempted_count=0,
                                  verified_count=0, deleted_count=0))
        self.assertFalse(cleanup_unconfirmed([good]))
        self.assertFalse(cleanup_unconfirmed([empty]))
        self.assertTrue(cleanup_unconfirmed([good, empty]))
        for change in ({'verified_count': 1}, {'deleted_count': True}, {'failure_count': False},
                       {'failure_phases': ['pending_cleanup']}, {'status': 'BLOCKED'}):
            self.assertTrue(cleanup_unconfirmed([dict(cleanup={**RECEIPT, **change})]))

    def test_station_summary_keeps_case_separate_from_cleanup(self):
        row = dict(status='BLOCKED', station_cleanup='unconfirmed')
        record_station_result(row, dict(case=dict(status='PASS', steps=[dict(status='PASS')]),
            cleanup=dict(RECEIPT, status='BLOCKED', failure_count=1, attempted_count=True,
                         failure_phases=['secret', 'station_legacy_revoke'], error_detail='secret')))
        self.assertEqual((row['status'], row['station_case_status'], row['step_pass']), ('BLOCKED', 'PASS', 1))
        self.assertEqual(row['station_failure_phases'], ['station_legacy_revoke'])
        self.assertEqual(row['station_verified_count'], 2)
        self.assertNotIn('station_attempted_count', row)
        self.assertNotIn('secret', str(row))

    def test_station_receipt_and_c_role(self):
        kit = 'kit-b20-discover-branches'
        groups = kit_groups(plan_profile())
        self.assertEqual(groups[kit]['roles'], {'driver': 'c_third', 'member': 'c_temp'})
        self.assertEqual(next(schedule(groups, [kit]))['temp_slots'], 3)
        guard = PeerGuard(kit, 'C', {'fixed'})
        for tag in ('error-branches', 'error-pending'):
            guard.reserve(tag)
            with self.assertRaises(Blocked):
                guard.claim(tag, 'fixed:C')
            guard.claim(tag, tag + ':C')
        guard.verify(RECEIPT)
        for bad in (None, dict(RECEIPT, failure_count=False), dict(RECEIPT, failure_phases=['delete'])):
            with self.assertRaises(Blocked):
                guard.verify(bad)
        kit = 'kit-network-register'
        checks = {'legacy': {}, 'collaboration': {'A': {'category': 'ok'}}}
        self.assertEqual(gate(KIT_SPECS[kit], groups[kit], {}, checks), 'registration_retains_bot')

    def test_same_count_replacement_and_unverified_page(self):
        before = {a: dict(visibility='private', legacy_friends=(), connections=('old',), pending=())
                  for names in FIXED.values() for a in names}
        self.assertEqual(fixed_diff(before, before)['status'], 'PASS')
        after = {**before, 'a_driver': dict(before['a_driver'], connections=('new',))}
        diff = fixed_diff(before, after)
        self.assertEqual(diff['changed'], {'a_driver': ['connections']})
        self.assertNotIn('old', str(diff))
        self.assertEqual(fixed_diff(before, {})['status'], 'BLOCKED')
        incomplete = page()
        incomplete['data']['total'] = 1
        self.assertIsNone(peer_ids(incomplete, pending=False))
        runner = Mock()
        runner.list_connections.return_value = incomplete
        runner.list_pending.return_value = page()
        with self.assertRaises(Blocked):
            driver_snapshot(runner, {}, {})

    @patch('tri_account_preprod_run.http_json', return_value=(200, page(), {}))
    def test_pool_actor_works_with_actual_reader(self, http):
        runner = object.__new__(Runner)
        runner.origin = runner.browser_origin = 'https://example.invalid'
        runner.timeout = 1
        runner.ensure_temp_protected = Mock()
        verify_baseline(runner, {'key': 'C', 'cookie': 'fake'}, {'account': 'C', 'bot_id': 'temp:C'})
        self.assertEqual(http.call_count, 2)

    @patch('tri_account.execute.os.killpg')
    @patch('tri_account.execute.subprocess.Popen')
    @patch('tri_account.execute.arguments', return_value=[])
    def test_timeout_is_not_cleanup(self, arguments, popen, kill):
        popen.return_value.communicate.side_effect = [subprocess.TimeoutExpired('runner', 240), ('', '')]
        with tempfile.TemporaryDirectory() as root:
            row = execute(Mock(), None, Path(root) / 'state', 'run', {})
        self.assertEqual(row['effects_cleanup'], 'unconfirmed')
        kill.assert_called_once()
