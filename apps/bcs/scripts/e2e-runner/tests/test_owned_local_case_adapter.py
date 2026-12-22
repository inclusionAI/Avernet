"""Focused real-runtime integration for the owned-local slow-Judge adapter."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bcs_e2e.case_adapters import ADAPTER_METHOD_NAMES
from bcs_e2e.case_executor import execute_slow_judge_case
from bcs_e2e.case_rewrite import slow_judge_case_rewrite
from bcs_e2e.local_fixtures import OwnedLocalFixtures
from bcs_e2e.local_judge_sandbox import OwnedLocalJudgeSandbox
from bcs_e2e.local_role_identity import OwnedLocalRoleIdentity
from bcs_e2e.owned_bcs import OwnedBcsProcess, file_sha256
from bcs_e2e.owned_local_case_adapter import OwnedLocalCaseAdapter
from bcs_e2e.run_state import RunStateError

BCS_BINARY = ROOT.parents[1] / 'target' / 'debug' / 'bcs'


class ProviderFriendshipTests(unittest.TestCase):
    def adapter(self, *responses):
        adapter = object.__new__(OwnedLocalCaseAdapter)
        adapter.ceo_bot_id = 'driver'
        adapter._ids = {'provider_bot_uuid': 'provider'}
        adapter._already_friends = False
        adapter._begin = Mock(return_value={})
        adapter._save = Mock()
        adapter._secrets = ()
        adapter._wire = Mock(side_effect=responses)
        return adapter

    def test_pending_request_must_bind_both_bots_status_and_safe_id(self):
        data = {'from_bot': 'driver', 'to_bot': 'provider', 'status': 'pending', 'id': 'req-1'}
        for change in ({'from_bot': 'other'}, {'to_bot': 'other'}, {'status': 'accepted'},
                       {'id': '..'}, {'id': 'bad/id'}, {'id': None}):
            with self.subTest(change=change):
                adapter = self.adapter((201, {'success': True, 'data': {**data, **change}}))
                with self.assertRaises(RunStateError):
                    adapter.request_provider_bot_friendship()
                self.assertNotIn('friend_request_id', adapter._ids)
        adapter = self.adapter((201, {'success': True, 'data': data}), (200, {'success': True}))
        adapter.request_provider_bot_friendship()
        adapter.accept_provider_bot_friendship()
        adapter._wire.assert_called_with(method='POST', path='/friends/requests/req-1/accept',
                                         body={}, bot_runtime=True, exact_status=200)

    def test_only_explicit_replay_skips_accept_and_list_remains_required(self):
        adapter = self.adapter((200, {'success': True}))
        with self.assertRaises(RunStateError):
            adapter.request_provider_bot_friendship()
        with self.assertRaises(RunStateError):
            adapter.accept_provider_bot_friendship()
        adapter = self.adapter((200, {'success': True, 'message': 'Already friends'}),
                               (200, {'success': True, 'data': []}))
        adapter.request_provider_bot_friendship()
        result = adapter.accept_provider_bot_friendship()
        self.assertFalse(result.evidence['request_sent'])
        self.assertEqual(adapter._wire.call_count, 1)
        with self.assertRaises(RunStateError):
            adapter.provider_bot_friendship_list()


@unittest.skipUnless(BCS_BINARY.is_file(), 'owned BCS debug binary is not available')
class OwnedLocalSlowJudgeAdapterTests(unittest.TestCase):
    def test_live_runtime_executes_all_slow_judge_obligations(self):
        run_id = 'slow-judge-adapter-1'
        with tempfile.TemporaryDirectory(prefix='slow-judge-adapter-') as tmp:
            root = Path(tmp)
            binary_sha256 = file_sha256(BCS_BINARY)
            with OwnedLocalJudgeSandbox(run_id) as sandbox:
                with OwnedBcsProcess(binary=BCS_BINARY, binary_sha256=binary_sha256,
                                     root=root / 'runtime', run_id=run_id,
                                     store_messages=True, judge_sandbox=sandbox) as runtime:
                    fixtures = OwnedLocalFixtures(runtime, fixture_set='workspace')
                    with OwnedLocalRoleIdentity(fixtures, roles=fixtures.roles) as identities:
                        fixtures.apply(allow_write=True, role_identity=identities)
                        identities.verify('CEO')
                        adapter = OwnedLocalCaseAdapter(runtime, sandbox, identities)
                        execution = execute_slow_judge_case(adapter)

        self.assertEqual(execution.status, 'PASS')
        self.assertEqual(execution.completed_count, 23)
        self.assertEqual(execution.total_count, 23)
        self.assertTrue(execution.ready_to_execute)
        self.assertEqual([step.method for step in execution.steps], list(ADAPTER_METHOD_NAMES))
        self.assertEqual([step.requirement_id for step in execution.steps],
                         [row.requirement_id for row in slow_judge_case_rewrite().requirements])
        self.assertTrue(all(step.status == 'PASS' for step in execution.steps))
        self.assertEqual(execution.error_type, None)

    def test_constructor_rejects_a_non_owned_or_unverified_identity_context(self):
        run_id = 'slow-judge-adapter-2'
        with tempfile.TemporaryDirectory(prefix='slow-judge-adapter-invalid-') as tmp:
            root = Path(tmp)
            binary_sha256 = file_sha256(BCS_BINARY)
            with OwnedLocalJudgeSandbox(run_id) as sandbox:
                with OwnedBcsProcess(binary=BCS_BINARY, binary_sha256=binary_sha256,
                                     root=root / 'runtime', run_id=run_id,
                                     store_messages=True, judge_sandbox=sandbox) as runtime:
                    fixtures = OwnedLocalFixtures(runtime, fixture_set='workspace')
                    with OwnedLocalRoleIdentity(fixtures, roles=fixtures.roles) as identities:
                        with self.assertRaisesRegex(RunStateError, 'not ready'):
                            OwnedLocalCaseAdapter(runtime, sandbox, identities)


if __name__ == '__main__':
    unittest.main()
