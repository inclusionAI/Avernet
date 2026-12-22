"""Only failures under tests need temporary files; no network or credentials."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tri_account.fresh import TempBotPool
from tri_account_preprod_run import RunError, Runner


class TempSetupStageTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        account_dir = self.root / "C"
        account_dir.mkdir()
        (account_dir / "bots.json").write_text('{"bots": []}', encoding="utf-8")
        self.profile = {"scenarios": {"temp_bot_friend_add_remove": {"owner": "C"}}}
        self.owner = {
            "account_dir": str(account_dir),
            "bot_id": "owner:user-c",
            "user_id": "user-c",
        }
        self.actors = {"c_third": {"bot_id": "third:user-c", "account": "C"}}
        self.evidence = {}

    def tearDown(self):
        self.tmpdir.cleanup()

    def _pool(self):
        return TempBotPool(
            self.profile,
            {"C": self.owner},
            self.actors,
            self.root,
            authorize=True,
            evidence=self.evidence,
        )

    @patch("tri_account.fresh.Runner")
    def test_browser_checked_before_creation(self, factory):
        runner = factory.return_value
        runner.check_temp_browser.side_effect = RuntimeError("Executable doesn't exist: private-path")
        with self.assertRaisesRegex(Exception, 'fresh_browser_unavailable'):
            with self._pool():
                self.fail('no lease')
        self.assertEqual(self.evidence, dict(setup_detail='browser_missing', setup_stage='browser',
                                             temp_cleanup='not_created'))
        runner.create_temp_bot.assert_not_called()
        runner.delete_temp_bot.assert_not_called()

    def test_authorize_error_is_classified(self):
        with patch("tri_account.fresh.Runner") as factory, patch(
            "tri_account.fresh.verify_baseline"
        ) as verify:
            runner = factory.return_value
            runner.live_temp_exclusions.return_value = frozenset()
            runner.create_temp_bot.return_value = (
                "brand-new", "https://example.invalid/approval", {}
            )
            runner.authorize_temp_bot.side_effect = RuntimeError(
                "temp_bot.authorize: playwright is not available"
            )
            with self.assertRaisesRegex(Exception, "fresh_setup_failed"):
                with self._pool():
                    self.fail("setup must not create a lease")
        self.assertEqual(self.evidence["setup_stage"], "authorize")
        self.assertEqual(self.evidence["setup_detail"], "playwright_unavailable")
        runner.delete_temp_bot.assert_called_once_with(self.owner, "brand-new")

    def test_authorize_button_error_is_classified(self):
        with patch("tri_account.fresh.Runner") as factory, patch(
            "tri_account.fresh.verify_baseline"
        ) as verify:
            runner = factory.return_value
            runner.live_temp_exclusions.return_value = frozenset()
            runner.create_temp_bot.return_value = (
                "brand-new", "https://example.invalid/approval", {}
            )
            runner.authorize_temp_bot.side_effect = RuntimeError(
                "temp_bot.authorize: authorize button not found"
            )
            with self.assertRaisesRegex(Exception, "fresh_setup_failed"):
                with self._pool():
                    self.fail("setup must not create a lease")
        self.assertEqual(self.evidence["setup_stage"], "authorize")
        self.assertEqual(self.evidence["setup_detail"], "authorize_button_not_found")
        runner.delete_temp_bot.assert_called_once_with(self.owner, "brand-new")

    @patch('tri_account_preprod_run.time.sleep')
    @patch('tri_account_preprod_run.time.monotonic', side_effect=[0, 0, 137])
    @patch('tri_account_preprod_run.http_json', side_effect=[
        (409, {'code': 409000}, {}), (200, {'data': {'running': True}}, {})])
    def test_cold_engine_can_become_ready_within_five_minutes(self, http, clock, sleep):
        runner = object.__new__(Runner)
        runner.bot_origin = runner.browser_origin = 'https://example.invalid'
        runner.timeout = 1
        with patch.object(runner, 'record') as record:
            runner.wait_temp_bot_engine({'user_id': 'C', 'cookie': 'fake'}, 'new')
        record.assert_called_once_with('temp_bot_friend_add_remove', 'engine_running', 'PASS', bot_id='new')
        self.assertEqual(http.call_count, 2)

    @patch('tri_account_preprod_run.time.sleep')
    @patch('tri_account_preprod_run.time.monotonic', side_effect=[0, 0, 301])
    @patch('tri_account_preprod_run.http_json', return_value=(409, {'code': 409000, 'message': 'private'}, {}))
    def test_engine_not_ready_is_not_approval_failure(self, http, clock, sleep):
        runner = object.__new__(Runner)
        runner.bot_origin = runner.browser_origin = 'https://example.invalid'
        runner.timeout = 1
        with self.assertRaisesRegex(RunError, '^engine_not_ready_409$'):
            runner.wait_temp_bot_engine({'user_id': 'C', 'cookie': 'fake'}, 'new')
        http.assert_called_once()

    def test_engine_failure_is_classified(self):
        with patch("tri_account.fresh.Runner") as factory, patch(
            "tri_account.fresh.verify_baseline"
        ) as verify:
            runner = factory.return_value
            runner.live_temp_exclusions.return_value = frozenset()
            runner.create_temp_bot.return_value = (
                "brand-new", "https://example.invalid/approval", {}
            )
            runner.wait_temp_bot_engine.side_effect = RuntimeError("not running")
            with self.assertRaisesRegex(Exception, "fresh_setup_failed"):
                with self._pool():
                    self.fail("setup must not create a lease")
        self.assertEqual(self.evidence["setup_stage"], "engine")
        self.assertNotIn("setup_detail", self.evidence)
        runner.delete_temp_bot.assert_called_once_with(self.owner, "brand-new")


if __name__ == "__main__":
    unittest.main()
