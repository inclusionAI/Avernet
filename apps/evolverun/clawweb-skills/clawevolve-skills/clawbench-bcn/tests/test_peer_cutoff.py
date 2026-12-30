"""A successful business action outside the peer window must not earn credit."""
import importlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

SKILL = Path(__file__).resolve().parents[1]
CASES = SKILL.parents[2] / 'bench-case/bcn-bench-case/local'
sys.path.insert(0, str(SKILL / 'scripts'))
from core.runner import run
from outputs.file import FileOutput


def case_module(number, module):
    case, = CASES.glob(f'task_{number:02d}_*')
    with patch.object(sys, 'path', [str(CASES), *sys.path]):
        return importlib.import_module(f'{case.name}.runtime.{module}')


class PeerCutoffTests(unittest.TestCase):
    def test_late_confirm_never_reaches_grader(self):
        with tempfile.TemporaryDirectory() as root:
            output = FileOutput(root)
            delegate = Mock(metadata=dict(strategy='peer_to_peer', entry_member='a', members={'a': 'A'}))
            delegate.submit.return_value = dict(session_id='g:s', group_id='g')
            delegate.poll.return_value = dict(status='running', session=dict(id='g:s', status='running'))
            delegate.quiesce.return_value = dict(evidence_stable=True)
            delegate.collect.return_value = dict(messages=[], summary=dict(evidence_complete=True))
            delegate.release.return_value = dict(resources_released=True)
            shop = Mock()
            shop.release.return_value = dict(shopping_service_stopped=True)
            def snapshot(path):
                event = dict(command='dd_checkout_confirm', timestamp_ms=delegate.metadata['peer_cutoff_ms'] + 1,
                             result={'ok': True})
                (path / 'shopping-evidence.json').write_text(json.dumps(
                    dict(events=[event], upstream_assessment={'request_fidelity': True})))
                return dict(frozen=True, complete=True, evidence_sha256='test')
            shop.freeze.side_effect = snapshot
            runtime = case_module(15, 'shopping.runtime').ShoppingRuntime(delegate, shop, None, output, lambda *_: {})
            def prepare():
                runtime.metadata['shopping'] = {}
            runtime.prepare = prepare
            case = dict(meta=dict(id='test', timeout_seconds=1, grading_type='automated'),
                        entry_member='a', sections={'Prompt': 'task'}, code='')
            with patch('core.runner.time.monotonic', side_effect=[0, 0, 2, 2]), patch('core.runner.code_grade') as grade:
                result = run(case, runtime, output)
            shop.start.assert_called_once_with(result['peer_cutoff_ms'])
            grade.assert_not_called()
            self.assertEqual(result['grading_status'], 'skipped')
            self.assertIsNone(result['score'])
            self.assertIn('peer_cutoff_error', result['cleanup'])

    def test_snapshot_boundary(self):
        for n in range(13, 19):
            with self.subTest(task=n), tempfile.TemporaryDirectory() as root:
                output = FileOutput(root)
                delegate = Mock(metadata=dict(strategy='peer_to_peer', peer_cutoff_ms=100))
                delegate.quiesce.side_effect = lambda _: {'evidence_stable': True}
                service = Mock()
                service.freeze.return_value = dict(frozen=True, complete=True, evidence_sha256='test')
                if n < 15:
                    runtime = case_module(n, 'release.runtime').ReleaseRuntime(delegate, service, None, output)
                    runtime.metadata['release_queue'] = {}
                    name, key = 'release', 'actions'
                else:
                    cls = case_module(n, 'shopping.runtime' if n < 17 else 'travel.runtime')
                    runtime = (cls.ShoppingRuntime(delegate, service, None, output, None) if n < 17
                               else cls.TravelRuntime(delegate, service, None, output))
                    runtime.started = True
                    name, key = runtime.service_name, 'events'
                    runtime.metadata[name] = {}
                for stamp, valid in [(100, True), (101, False), (None, False)]:
                    output.write_json(f'artifacts/{name}-evidence.json', {key: [{'timestamp_ms': stamp}]})
                    self.assertEqual(runtime.quiesce('completed')['evidence_stable'], valid)
                del runtime.metadata['peer_cutoff_ms']
                self.assertTrue(runtime.quiesce('completed')['evidence_stable'])

    def test_late_source_or_patch_invalidates_snapshot(self):
        for n in (11, 12):
            with self.subTest(task=n), tempfile.TemporaryDirectory() as root:
                workspace = Path(root)
                src = workspace / 'repo/src'
                src.mkdir(parents=True)
                (workspace / '.coding/exports').mkdir(parents=True)
                delegate = Mock(metadata=dict(strategy='peer_to_peer'))
                delegate.quiesce.side_effect = lambda _: {'evidence_stable': True}
                runtime = case_module(n, 'coding_lib.runtime').CodingRuntime(delegate, None, None, None)
                runtime.workspaces = {'developer_a': workspace}
                delegate.metadata['peer_cutoff_ms'] = time.time_ns() // 1_000_000 + 1000
                self.assertTrue(runtime.quiesce('completed')['evidence_stable'])
                stamp = delegate.metadata['peer_cutoff_ms'] + 1
                import os
                for path in [src / 'source.py', workspace / '.coding/exports/change.patch']:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text('late')
                    os.utime(path, ns=(stamp * 1_000_000,) * 2)
                    self.assertFalse(runtime.quiesce('completed')['evidence_stable'])
                    path.unlink()

    def test_removed_export_directory_is_not_an_empty_submission(self):
        for n in (11, 12):
            with self.subTest(task=n), tempfile.TemporaryDirectory() as root:
                workspace = Path(root)
                (workspace / 'repo/src').mkdir(parents=True)
                (workspace / '.coding').mkdir()
                delegate = Mock(metadata=dict(strategy='peer_to_peer'))
                delegate.quiesce.side_effect = lambda _: {'evidence_stable': True}
                env = Mock(manifest={'base_commit': 'base'}, metadata={'python_version': '3', 'node_version': '22'})
                runtime = case_module(n, 'coding_lib.runtime').CodingRuntime(
                    delegate, env, lambda: {'developer_a': workspace}, None)
                runtime.prepare()
                exports = workspace / '.coding/exports'
                self.assertTrue(exports.is_dir())
                delegate.metadata['peer_cutoff_ms'] = time.time_ns() // 1_000_000
                self.assertTrue(runtime.quiesce('completed')['evidence_stable'])
                (exports / 'developer_a').mkdir()
                (exports / 'developer_a/change.patch').write_text('submitted')
                delegate.metadata['peer_cutoff_ms'] = time.time_ns() // 1_000_000
                self.assertTrue(runtime.quiesce('completed')['evidence_stable'])
                shutil.rmtree(exports)
                result = runtime.quiesce('completed')
                self.assertFalse(result['evidence_stable'])
                self.assertIn('peer_cutoff_error', result)
                self.assertFalse(runtime.frozen)
