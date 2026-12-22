"""Synthetic unit tests for the preprod temp-bot lifecycle helpers.

These tests patch the runner HTTP transport directly and therefore never load
real profiles or credentials, and never make network or online calls.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import tri_account_preprod_run as preprod
from tri_account import fresh
from tri_account.bindings import Blocked
from tri_account.fresh import TempBotPool
from tri_account_preprod_run import RunError, Runner

FAKE_COOKIE = "synthetic-cookie"
BROWSER_ORIGIN = "https://browser.invalid"
BCS_ORIGIN = "https://pre.invalid"
BOT_ORIGIN = "https://api.invalid"


class TriTempLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.owner = {
            "name": "C",
            "account_key": "C",
            "user_id": "user-c",
            "cookie": FAKE_COOKIE,
        }
        profile = {
            "environment": {
                "bcs_origin": BCS_ORIGIN,
                "bot_api_origin": BOT_ORIGIN,
                "browser_origin": BROWSER_ORIGIN,
            }
        }
        self.runner = Runner(
            profile,
            {"C": self.owner},
            allow_write=False,
            authorize_temp_bot=False,
            evidence_dir=Path(tmp.name),
            timeout=7,
        )
        self.bot_id = "temp-bot"
        self.actor_id = f"{self.bot_id}:user-c"

    @patch.object(preprod, 'http_json')
    def test_group_list_requires_a_complete_page_including_dm(self, http):
        from urllib.parse import parse_qs, urlsplit
        http.return_value = (200, {'data': {'total': 0, 'items': []}}, {})
        self.assertEqual(self.runner.list_bot_groups(self.owner, self.actor_id, membership='session_only'), [])
        query = parse_qs(urlsplit(http.call_args.args[1]).query)
        self.assertEqual(query, {'membership': ['session_only'], 'kind': ['all'],
                                 'view_bot_id': [self.actor_id], 'limit': ['100']})
        for page in ({'total': 1, 'items': []}, {'total': False, 'items': []},
                     {'total': 0, 'items': [], 'offset': 100},
                     {'total': 2, 'items': [{'group_id': 'same'}] * 2}):
            http.return_value = (200, {'data': page}, {})
            with self.assertRaises(RunError):
                self.runner.list_bot_groups(self.owner, self.bot_id)

    def _visibility_response(self, bot_uuid: str, visibility: str) -> tuple[int, dict[str, Any], dict[str, str]]:
        return 200, {
            "success": True,
            "data": {"bot_uuid": bot_uuid, "visibility": visibility},
        }, {}

    def _visibility_url(self) -> str:
        quoted = preprod.urllib.parse.quote(self.actor_id, safe="")
        return f"{BCS_ORIGIN}/bots/{quoted}/visibility"

    def _bot_url(self) -> str:
        quoted = preprod.urllib.parse.quote(self.bot_id, safe="")
        return f"{BOT_ORIGIN}/openapi/v1/bots/{quoted}?user_id=user-c"

    def _assert_owner_call(self, kwargs: dict[str, Any]) -> None:
        self.assertEqual(kwargs["cookie"], FAKE_COOKIE)
        self.assertEqual(kwargs["origin"], BROWSER_ORIGIN)
        self.assertEqual(kwargs["timeout"], 7)
        self.assertNotIn("Authorization", kwargs)

    def test_ensure_temp_protected_short_circuits_after_verified_get(self) -> None:
        calls: list[tuple[str, str, dict[str, Any]]] = []

        def http_json(method: str, url: str, **kwargs: Any):
            calls.append((method, url, kwargs))
            self._assert_owner_call(kwargs)
            self.assertIsNone(kwargs["body"])
            return self._visibility_response(self.bot_id, "protected")

        with (
            patch.object(preprod, "http_json", side_effect=http_json),
            patch.object(preprod.time, "sleep"),
        ):
            self.runner.ensure_temp_protected(self.owner, self.bot_id)

        self.assertEqual(calls, [
            ("GET", self._visibility_url(), calls[0][2]),
        ])
        self.assertEqual(calls[0][2]["body"], None)

    def test_ensure_temp_protected_uses_exact_get_put_get_sequence(self) -> None:
        calls: list[tuple[str, str, dict[str, Any]]] = []
        get_count = 0

        def http_json(method: str, url: str, **kwargs: Any):
            nonlocal get_count
            calls.append((method, url, kwargs))
            self._assert_owner_call(kwargs)
            body = kwargs["body"]
            self.assertEqual(url, self._visibility_url())
            if method == "GET":
                self.assertIsNone(body)
                get_count += 1
                if get_count == 1:
                    return self._visibility_response(self.bot_id, "public")
                return self._visibility_response(self.actor_id, "protected")
            self.assertEqual(method, "PUT")
            self.assertEqual(body, {"visibility": "protected"})
            return self._visibility_response(self.bot_id, "protected")

        with (
            patch.object(preprod, "http_json", side_effect=http_json),
            patch.object(preprod.time, "sleep"),
        ):
            self.runner.ensure_temp_protected(self.owner, self.bot_id)

        self.assertEqual([method for method, _url, _kwargs in calls],
                         ["GET", "PUT", "GET"])

    def test_ensure_temp_protected_rejects_wrong_owner_before_write(self) -> None:
        calls: list[tuple[str, str, dict[str, Any]]] = []

        def http_json(method: str, url: str, **kwargs: Any):
            calls.append((method, url, kwargs))
            self._assert_owner_call(kwargs)
            self.assertIsNone(kwargs["body"])
            return self._visibility_response("other-bot:user-other", "protected")

        with (
            patch.object(preprod, "http_json", side_effect=http_json),
            patch.object(preprod.time, "sleep"),
        ):
            with self.assertRaisesRegex(RunError, "unverified owner response"):
                self.runner.ensure_temp_protected(self.owner, self.bot_id)

        self.assertEqual([(method, url) for method, url, _kwargs in calls],
                         [("GET", self._visibility_url())])
        self.assertIsNone(calls[0][2]["body"])

    def test_delete_temp_bot_confirms_exact_owner_absence(self) -> None:
        calls: list[tuple[str, str, dict[str, Any]]] = []

        def http_json(method: str, url: str, **kwargs: Any):
            calls.append((method, url, kwargs))
            self._assert_owner_call(kwargs)
            if method == "DELETE":
                self.assertEqual(url, self._bot_url())
                return 200, {"success": True, "data": {}}, {}
            self.assertEqual(method, "GET")
            self.assertEqual(url, self._bot_url())
            return 404, {"code": 404000, "message": "not found"}, {}

        with (
            patch.object(preprod, "http_json", side_effect=http_json),
            patch.object(preprod.time, "sleep") as sleep,
        ):
            self.runner.delete_temp_bot(self.owner, self.bot_id)

        self.assertEqual([(method, url) for method, url, _kwargs in calls],
                         [("DELETE", self._bot_url()), ("GET", self._bot_url())])
        sleep.assert_not_called()
        self.assertEqual((self.runner.results[-1]["action"],
                          self.runner.results[-1]["status"]), ("delete", "PASS"))

    def test_delete_temp_bot_rejects_http404_with_wrong_business_code_and_retries(self) -> None:
        calls: list[tuple[str, str, dict[str, Any]]] = []

        def http_json(method: str, url: str, **kwargs: Any):
            calls.append((method, url, kwargs))
            self._assert_owner_call(kwargs)
            self.assertEqual(url, self._bot_url())
            if method == "DELETE":
                return 200, {"success": True, "data": {}}, {}
            self.assertEqual(method, "GET")
            return 404, {"code": 404001, "message": "wrong 404 code"}, {}

        with (
            patch.object(preprod, "http_json", side_effect=http_json),
            patch.object(preprod.time, "sleep") as sleep,
        ):
            with self.assertRaisesRegex(RunError, "absence not confirmed"):
                self.runner.delete_temp_bot(self.owner, self.bot_id)

        self.assertEqual([(method, url) for method, url, _kwargs in calls],
                         [("DELETE", self._bot_url()), ("GET", self._bot_url()),
                          ("GET", self._bot_url()), ("GET", self._bot_url())])
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])

    def test_delete_temp_bot_retries_transient_business_code_before_absence(self) -> None:
        get_count = 0
        calls: list[tuple[str, str, dict[str, Any]]] = []

        def http_json(method: str, url: str, **kwargs: Any):
            nonlocal get_count
            calls.append((method, url, kwargs))
            self._assert_owner_call(kwargs)
            self.assertEqual(url, self._bot_url())
            if method == "DELETE":
                return 200, {"success": True, "data": {}}, {}
            get_count += 1
            self.assertEqual(method, "GET")
            if get_count == 1:
                return 404, {"code": 404001}, {}
            return 404, {"code": 404000}, {}

        with (
            patch.object(preprod, "http_json", side_effect=http_json),
            patch.object(preprod.time, "sleep") as sleep,
        ):
            self.runner.delete_temp_bot(self.owner, self.bot_id)

        self.assertEqual([(method, url) for method, url, _kwargs in calls],
                         [("DELETE", self._bot_url()), ("GET", self._bot_url()),
                          ("GET", self._bot_url())])
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1])
        self.assertEqual(get_count, 2)


class TempBotPoolTests(unittest.TestCase):
    """Offline lifecycle tests for the batch-created, sequentially leased pool."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        account_dir = self.root / 'C'
        account_dir.mkdir()
        (account_dir / 'bots.json').write_text('{"bots": []}', encoding='utf-8')
        self.owner = {
            'name': 'C',
            'account_key': 'C',
            'user_id': 'user-c',
            'cookie': FAKE_COOKIE,
            'account_dir': str(account_dir),
        }
        self.profile = {
            'environment': {
                'bcs_origin': BCS_ORIGIN,
                'bot_api_origin': BOT_ORIGIN,
                'browser_origin': BROWSER_ORIGIN,
            },
            'scenarios': {'temp_bot_friend_add_remove': {'owner': 'C'}},
        }
        self.accounts = {'C': self.owner}
        self.actors = {'c_third': {'bot_id': 'c_third:user-c', 'account': 'C'}}
        factory = patch.object(fresh, 'Runner')
        self.runner = factory.start().return_value
        self.runner.list_bot_groups.return_value = []
        self.addCleanup(patch.stopall)
        self.verify = patch.object(fresh, 'verify_baseline').start()

    def _bots(self, *bot_ids: str) -> None:
        self.runner.create_temp_bot.side_effect = [
            (bot_id, f'https://approval.invalid/{bot_id}', {}) for bot_id in bot_ids
        ]

    def _pool(self, *, size: int = 1, evidence: dict[str, Any] | None = None) -> TempBotPool:
        return TempBotPool(
            self.profile, self.accounts, self.actors, self.root,
            lambda url: True, size=size, evidence=evidence,
        )

    def test_team_exclusive_unused_and_reverse_disposal(self):
        self._bots('t1', 't2', 't3')
        with self._pool(size=3) as pool:
            stale = pool.lease()
            with pool.lease_team(('driver', 'member', 'eng')) as (runner, team):
                self.assertIs(runner, self.runner)
                self.assertEqual([a['bot_id'] for a in team.values()],
                                 ['t1:user-c', 't2:user-c', 't3:user-c'])
                with self.assertRaises(Blocked):
                    pool.lease()
            with self.assertRaises(Blocked), pool.lease_team(('driver',)):
                self.fail('used slot entered a fresh team')
        with self.assertRaises(Blocked), stale:
            self.fail('closed pool')
        self.assertEqual([c.args[1] for c in runner.delete_temp_bot.call_args_list], ['t3', 't2', 't1'])

    def test_failed_team_taints_all_members(self):
        self._bots('t1', 't2', 't3')
        with self._pool(size=3) as pool:
            with self.assertRaises(ValueError), pool.lease_team(('driver', 'member', 'eng')):
                raise ValueError()
            with self.assertRaises(Blocked):
                pool.lease()

    def test_unknown_create_never_deletes_a_live_slot_or_confirms_cleanup(self):
        self.runner.live_temp_exclusions.return_value = {'concurrent'}
        self._bots('new', 'concurrent')
        evidence = {}
        with self.assertRaisesRegex(Blocked, 'fresh_identity_unconfirmed'), self._pool(size=2, evidence=evidence):
            self.fail('live inventory collision')
        self.runner.delete_temp_bot.assert_called_once_with(self.owner, 'new')
        self.assertEqual(evidence['temp_cleanup'], 'unconfirmed')

    def test_batch_creation_precedes_any_lease_and_cleanup_is_unified(self) -> None:
        self._bots('first-bot', 'second-bot')
        evidence: dict[str, Any] = {}

        with self._pool(size=2, evidence=evidence) as pool:
            self.assertEqual(self.runner.create_temp_bot.call_count, 2)
            self.assertEqual(self.verify.call_count, 2)
            with pool.lease() as lease:
                self.assertEqual(lease.bot_id, 'first-bot')
                self.assertEqual(lease.scoped['c_temp']['bot_id'], 'first-bot:user-c')
                self.assertIs(lease.runner, self.runner)
            with pool.lease() as lease:
                self.assertEqual(lease.bot_id, 'second-bot')

        self.assertEqual(
            [call.args[1] for call in self.runner.delete_temp_bot.call_args_list],
            ['second-bot', 'first-bot'],
        )
        self.assertEqual(evidence['temp_cleanup'], 'deleted')

    def test_one_slot_can_be_leased_sequentially_without_recreation(self) -> None:
        self._bots('shared-bot')

        with self._pool(size=1) as pool:
            with pool.lease() as first:
                self.assertEqual(first.bot_id, 'shared-bot')
            with pool.lease() as second:
                self.assertEqual(second.bot_id, 'shared-bot')
            with pool.lease() as third:
                self.assertEqual(third.bot_id, 'shared-bot')

        self.runner.create_temp_bot.assert_called_once_with(self.owner)
        self.runner.delete_temp_bot.assert_called_once_with(self.owner, 'shared-bot')

    def test_overlapping_leases_are_rejected(self) -> None:
        self._bots('first-bot', 'second-bot')

        with self._pool(size=2) as pool:
            with pool.lease():
                with self.assertRaisesRegex(Blocked, 'fresh_lease_active'):
                    pool.lease()
            with pool.lease() as second:
                self.assertEqual(second.bot_id, 'second-bot')

    def test_failed_leases_are_tainted_and_never_reused(self) -> None:
        self._bots('first-bot', 'second-bot')

        with self._pool(size=2) as pool:
            with self.assertRaisesRegex(RuntimeError, 'first failure'):
                with pool.lease() as first:
                    self.assertEqual(first.bot_id, 'first-bot')
                    raise RuntimeError('first failure')
            with self.assertRaisesRegex(RuntimeError, 'second failure'):
                with pool.lease() as second:
                    self.assertEqual(second.bot_id, 'second-bot')
                    raise RuntimeError('second failure')
            with self.assertRaisesRegex(Blocked, 'fresh_pool_exhausted'):
                pool.lease()

        self.assertEqual(
            [call.args[1] for call in self.runner.delete_temp_bot.call_args_list],
            ['second-bot', 'first-bot'],
        )

    def test_partial_batch_creation_failure_deletes_only_confirmed_slots(self) -> None:
        self.runner.create_temp_bot.side_effect = [
            ('first-bot', 'https://approval.invalid/first', {}),
            RuntimeError('sensitive transport detail'),
        ]

        with self.assertRaisesRegex(Blocked, 'fresh_creation_unconfirmed'):
            with self._pool(size=2):
                self.fail('partial creation must not expose a lease')

        self.runner.delete_temp_bot.assert_called_once_with(self.owner, 'first-bot')
        self.verify.assert_not_called()

    def test_batch_setup_failure_deletes_every_created_slot(self) -> None:
        self._bots('first-bot', 'second-bot')
        self.verify.side_effect = [None, Blocked('fresh_bot_baseline')]

        with self.assertRaisesRegex(Blocked, 'fresh_bot_baseline'):
            with self._pool(size=2):
                self.fail('a failed baseline must not expose a lease')

        self.assertEqual(
            [call.args[1] for call in self.runner.delete_temp_bot.call_args_list],
            ['second-bot', 'first-bot'],
        )

    def test_interruption_before_first_lease_retires_confirmed_slots(self) -> None:
        self._bots('first-bot', 'second-bot')
        self.runner.wait_temp_bot_issued.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt), self._pool(size=2):
            self.fail('approval was interrupted')
        self.assertEqual([c.args[1] for c in self.runner.delete_temp_bot.call_args_list],
                         ['second-bot', 'first-bot'])

    def test_management_role_does_not_authorize_group_deletion(self):
        self._bots('new')
        self.runner.list_bot_groups.side_effect = [['shared'], [], [], []]
        self.runner.read_group.return_value = {'group_id': 'shared', 'participants': [
            {'actor_id': 'new:user-c', 'role': 'manager'}]}
        with self._pool():
            pass
        self.runner.leave_group.assert_called_once_with(self.owner, 'shared', 'new:user-c')
        self.runner.delete_owned_group.assert_not_called()
        self.runner.delete_temp_bot.assert_called_once_with(self.owner, 'new')

    def test_unverified_group_scope_never_counts_as_success(self):
        self._bots('new')
        self.runner.list_bot_groups.return_value = None
        evidence = {}
        with self.assertRaisesRegex(Blocked, '^temp_bot_group_scope_unverified$'), self._pool(evidence=evidence):
            pass
        self.runner.delete_temp_bot.assert_called_once_with(self.owner, 'new')
        self.assertEqual(evidence['temp_cleanup'], 'unconfirmed')

    def test_group_read_failure_blocks_but_does_not_skip_deletion(self) -> None:
        self._bots('first-bot', 'second-bot')
        self.runner.list_bot_groups.side_effect = RunError('sensitive transport error')
        evidence = {}
        with self.assertRaisesRegex(Blocked, '^temp_bot_group_exit_unconfirmed$'), \
                self._pool(size=2, evidence=evidence):
            pass
        self.assertEqual([c.args[1] for c in self.runner.delete_temp_bot.call_args_list],
                         ['second-bot', 'first-bot'])
        self.assertEqual(evidence['temp_cleanup'], 'unconfirmed')

    def test_duplicate_identity_never_enters_cleanup_scope_twice(self) -> None:
        self._bots('same-bot', 'same-bot')

        with self.assertRaisesRegex(Blocked, 'fresh_identity_unconfirmed'):
            with self._pool(size=2):
                self.fail('duplicate create response must fail closed')

        self.runner.delete_temp_bot.assert_called_once_with(self.owner, 'same-bot')
        self.verify.assert_not_called()

    def test_known_fixed_identity_is_never_deleted(self) -> None:
        self._bots('c_third')

        with self.assertRaisesRegex(Blocked, 'fresh_identity_unconfirmed'):
            with self._pool(size=1):
                self.fail('fixed Bot identity must fail closed')

        self.runner.delete_temp_bot.assert_not_called()

    def test_cleanup_failure_is_fail_closed_and_reports_unconfirmed(self) -> None:
        self._bots('first-bot')
        self.runner.delete_temp_bot.side_effect = RuntimeError('sensitive delete error')
        evidence: dict[str, Any] = {}

        with self.assertRaisesRegex(Blocked, 'fresh_cleanup_unconfirmed'):
            with self._pool(size=1, evidence=evidence) as pool:
                with pool.lease():
                    pass

        self.assertEqual(evidence['temp_cleanup'], 'unconfirmed')


if __name__ == "__main__":
    unittest.main()
