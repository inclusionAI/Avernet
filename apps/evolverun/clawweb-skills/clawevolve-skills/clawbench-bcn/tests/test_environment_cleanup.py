"""Preparation cleanup must drain the owned group before declaring success."""
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from adapters.local.environment_cache import EnvironmentCache
from adapters.local.processes import Processes


class PreparationCleanupTests(unittest.TestCase):
    def cache(self, directory):
        cache = EnvironmentCache.__new__(EnvironmentCache)
        cache.case_root = Path(directory)
        cache.spec = {'prepare': Path(directory) / 'prepare.py'}
        cache.config = {'preparation_env': {}}
        cache.output = SimpleNamespace(directory=Path(directory), progress=Mock())
        cache.processes = Mock()
        cache.process = None
        cache.stopped = True
        proc = Mock(pid=12345, returncode=0)
        proc.poll.side_effect = AssertionError('Do not reap the leader with poll')
        cache.processes.start.return_value = proc
        return cache, proc

    def test_stop_drains_children_of_exited_unreaped_leader(self):
        with tempfile.TemporaryDirectory() as directory:
            cache, proc = self.cache(directory)
            cache.process = proc
            proc.returncode = None  # Exited leader is pinned until its children stop.
            cache.processes = Processes()
            cache.processes.children.append(proc)
            with patch.object(cache.processes, '_active_members', side_effect=[{12346}, set()]), \
                    patch('adapters.local.processes.os.killpg') as kill, \
                    patch('adapters.local.processes.time.sleep'):
                cache.stop()
                cache.stop()
            self.assertTrue(cache.stopped)
            self.assertEqual(kill.call_count, 1)
            self.assertEqual(kill.call_args.args[0], proc.pid)
            proc.wait.assert_called_once()
            proc.poll.assert_not_called()

    def test_failed_group_verification_does_not_report_stopped(self):
        with tempfile.TemporaryDirectory() as directory:
            cache, proc = self.cache(directory)
            cache.process = proc
            cache.processes.stop_group.side_effect = RuntimeError('group still active')
            with self.assertRaisesRegex(RuntimeError, 'group still active'):
                cache.stop()
            self.assertFalse(cache.stopped)

    def test_prepare_success_failure_timeout_and_interrupt_all_drain_group(self):
        for outcome in ('success', 'failure', 'timeout', 'interrupt'):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as directory:
                cache, proc = self.cache(directory)
                cache.processes.exit_code.side_effect = [None, 0]
                clock = [0, 0]
                expected = None
                if outcome == 'failure':
                    proc.returncode = 1
                    expected = RuntimeError
                elif outcome == 'timeout':
                    clock = [0, 3600]
                    expected = TimeoutError
                elif outcome == 'interrupt':
                    expected = KeyboardInterrupt
                with patch('adapters.local.environment_cache.time.monotonic', side_effect=clock), \
                        patch('adapters.local.environment_cache.time.sleep',
                              side_effect=KeyboardInterrupt if outcome == 'interrupt' else None):
                    if expected:
                        with self.assertRaises(expected):
                            cache._prepare(Path(directory))
                    else:
                        cache._prepare(Path(directory))
                cache.processes.stop_group.assert_called_once_with(proc, term_timeout=15)
                proc.poll.assert_not_called()
                self.assertTrue(cache.stopped)

    def test_stop_before_start_is_safe(self):
        with tempfile.TemporaryDirectory() as directory:
            cache, _ = self.cache(directory)
            cache.stop()
            self.assertTrue(cache.stopped)
            cache.processes.stop_group.assert_not_called()

    def test_real_preparation_drains_background_child(self):
        try:
            subprocess.check_output(['ps', '-A', '-o', 'pid=', '-o', 'pgid=', '-o', 'stat='])
        except (OSError, subprocess.CalledProcessError):
            self.skipTest('Sandbox does not permit process-table inspection')
        with tempfile.TemporaryDirectory() as directory:
            cache, _ = self.cache(directory)
            cache.processes = Processes()
            cache.spec['prepare'].write_text(
                "import subprocess, sys\n"
                "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n")
            try:
                cache._prepare(Path(directory))
                self.assertTrue(cache.stopped)
                self.assertIn(cache.process, cache.processes.drained)
            finally:
                cache.stop()


if __name__ == '__main__':
    unittest.main()
