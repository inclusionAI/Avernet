"""Unit-test the live E2E dynamic cleanup helper without a real stack."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if __package__:
    from . import test_bot_lifecycle_live as live
else:
    import test_bot_lifecycle_live as live


class DynamicCleanupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.manifest = self.root / 'manifest'
        self.manifest.mkdir()
        self.openclaw = self.root / 'openclaw'
        self.profile = 'dyn'
        self.profile_dir = self.openclaw / 'profiles' / self.profile
        self.session = self.profile_dir / '.bcs' / 'session.json'
        self.session.parent.mkdir(parents=True)
        self.session.write_text(json.dumps({'bot_uuid': 'bot_12345678'}))
        self.marker = self.session.with_name('purge-pending.json')
        self.marker.write_text('{}')
        self.workspace = self.openclaw / 'workspaces' / self.profile
        self.workspace.mkdir(parents=True)
        self.progress = self.openclaw / 'profiles' / '.singlebox-bootstrap-abc.json'
        self.progress.write_text(json.dumps({'dir': str(self.manifest.resolve())}))

    def run_cleanup(self, purge_rc, stop_rc=0):
        calls = []

        def fake_singlebox(*args, env=None, check=True):
            calls.append(args)
            if args[0] == 'stop':
                return SimpleNamespace(returncode=stop_rc, stdout='')
            if args[0] == 'purge':
                return SimpleNamespace(returncode=purge_rc, stdout='purge failed')
            raise AssertionError(args)

        with patch.object(live, 'singlebox', side_effect=fake_singlebox):
            try:
                live.cleanup_dynamic(self.manifest, [self.profile], root=self.openclaw)
            finally:
                self.calls = calls
        return calls

    def test_failed_purge_preserves_retry_state_and_raises(self):
        with self.assertRaises(AssertionError):
            self.run_cleanup(purge_rc=1)
        self.assertIn(('stop', 'bots', '--profile-dir', str(self.manifest)), self.calls)
        self.assertTrue(any(call[0] == 'purge' for call in self.calls))
        self.assertTrue(self.session.exists())
        self.assertTrue(self.marker.exists())
        self.assertTrue(self.workspace.is_dir())
        self.assertTrue(self.progress.exists())

    def test_confirmed_purge_removes_profile_and_progress(self):
        self.run_cleanup(purge_rc=0)
        self.assertFalse(self.profile_dir.exists())
        self.assertFalse(self.workspace.exists())
        self.assertFalse(self.progress.exists())
        self.assertTrue(self.manifest.is_dir())

    def test_failed_stop_is_reported_after_confirmed_purge(self):
        with self.assertRaises(AssertionError):
            self.run_cleanup(purge_rc=0, stop_rc=1)
        self.assertFalse(self.profile_dir.exists())
        self.assertFalse(self.workspace.exists())
        self.assertTrue(self.progress.exists())


if __name__ == '__main__':
    unittest.main()
