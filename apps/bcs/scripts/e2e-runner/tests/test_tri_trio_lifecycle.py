"""Synthetic C-trio lifecycle tests; no network, real CLI, or credentials."""
from __future__ import annotations

import json
import stat
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tri_account import fresh, operator_trio as trio
from tri_account.bindings import Blocked
from tri_account.order import TRIO

OWNER = {
    "key": "C",
    "user_id": "owner-c",
    "cookie": "synthetic-cookie",
    "tokens": {"existing": "existing-token"},
}


def make_team():
    return {
        role: {"bot_id": role + "-bot:owner-c", "account": "C"}
        for role in trio.ROLES
    }


def empty_page():
    return {"success": True, "data": {"items": [], "total": 0}}


class VisibilityRunner:
    """In-memory owner runner used to pin visibility and pair-baseline policy."""

    def __init__(self, *, fail_delete=False, fail_protect=False):
        self.visibility = {}
        self.calls = []
        self.fail_delete = fail_delete
        self.fail_protect = fail_protect
        self.connections = empty_page()
        self.pending = empty_page()

    @staticmethod
    def _actor_id(owner, bot_id):
        return bot_id if ":" in bot_id else f"{bot_id}:{owner['user_id']}"

    def set_bot_visibility_by_id(self, owner, bot_id, visibility):
        self.calls.append(("set", bot_id, visibility))
        self.visibility[self._actor_id(owner, bot_id)] = visibility

    def ensure_temp_protected(self, owner, bot_id, *, check_only=False):
        self.calls.append(("protect", bot_id, check_only))
        if self.fail_protect:
            raise RuntimeError("synthetic protect failure")
        actor_id = self._actor_id(owner, bot_id)
        current = self.visibility.get(actor_id, "protected")
        if current != "protected":
            if check_only:
                raise RuntimeError("protected baseline not confirmed")
            self.visibility[actor_id] = "protected"

    def list_connections(self, member):
        self.calls.append(("connections", member["bot"]["bot_id"]))
        return self.connections

    def list_pending(self, member):
        self.calls.append(("pending", member["bot"]["bot_id"]))
        return self.pending

    def delete_owned_group(self, owner, group_id, acting_actor_id):
        self.calls.append(("delete_group", group_id, acting_actor_id))
        if self.fail_delete:
            raise RuntimeError("synthetic group delete failure")


class ScriptedCli:
    def __init__(self, operations, responses=None, *, group_id=None):
        self.operations = tuple(operations)
        self.responses = list(responses or [])
        self.group_id = group_id
        self.seen = []

    def execute(self, operation, **kwargs):
        self.seen.append((operation, kwargs))
        if self.responses:
            response = self.responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response
        return {"data": {"admission": "ACCEPTED", "request_id": "request-1"}}


class ExerciseVisibilityTests(unittest.TestCase):
    def test_friend_checks_are_read_only_and_keep_public_setup(self):
        owner = dict(OWNER)
        team = make_team()
        row = {"step_pass": 0}
        runner = VisibilityRunner()
        cli = ScriptedCli([
            trio.op.OPERATOR_CLI_FRIEND_REQUEST_CHAT,
            trio.op.OPERATOR_CLI_FRIEND_REQUEST_LIST,
        ])
        with patch.object(trio, "retire_effects") as retire:
            trio.exercise(cli, runner, owner, team, row)

        self.assertEqual(row["step_pass"], 2)
        self.assertNotIn("current_operation", row)
        self.assertEqual(retire.call_count, 1)
        self.assertEqual(runner.visibility, {
            actor["bot_id"]: "public" for actor in team.values()
        })
        self.assertFalse(any(call[0] == "protect" for call in runner.calls))
        self.assertEqual([call[0] for call in runner.calls[:3]], ["set"] * 3)
        self.assertEqual([call[2] for call in runner.calls[:3]], ["public"] * 3)
        self.assertIn(("connections", team["member"]["bot_id"]), runner.calls)
        self.assertIn(("pending", team["member"]["bot_id"]), runner.calls)
        self.assertIn(("connections", team["eng"]["bot_id"]), runner.calls)
        self.assertIn(("pending", team["eng"]["bot_id"]), runner.calls)

    def test_protected_baseline_remains_strict_without_preserve_flag(self):
        owner = dict(OWNER)
        team = make_team()
        runner = VisibilityRunner()
        runner.visibility[team["member"]["bot_id"]] = "public"
        with self.assertRaisesRegex(Blocked, "fresh_bot_baseline"):
            trio.verify_baseline(runner, owner, team["member"])
        self.assertIn(("protect", "member-bot", True), runner.calls)

    def test_read_only_baseline_still_rejects_existing_edges_or_pending(self):
        owner = dict(OWNER)
        team = make_team()
        for attribute, reason in (("connections", "fresh_bot_baseline"),
                                  ("pending", "fresh_pending_baseline")):
            with self.subTest(attribute=attribute):
                runner = VisibilityRunner()
                row = {"success": True, "data": {
                    "items": [{"actor": {"type": "bot", "id": "other"}}],
                    "total": 1,
                }}
                setattr(runner, attribute, row)
                with self.assertRaisesRegex(Blocked, reason):
                    trio.verify_baseline(runner, owner, team["member"],
                                         preserve_visibility=True)
                self.assertFalse(any(call[0] == "protect" for call in runner.calls))

    def test_exercise_still_requires_accepted_request_id(self):
        owner = dict(OWNER)
        team = make_team()
        for response in (
            {"data": {"admission": "ALREADY_ADMITTED", "request_id": None}},
            {"data": {"admission": "ACCEPTED", "request_id": ""}},
        ):
            with self.subTest(response=response):
                runner = VisibilityRunner()
                cli = ScriptedCli(
                    [trio.op.OPERATOR_CLI_FRIEND_REQUEST_CHAT], [response])
                row = {"step_pass": 0}
                with patch.object(trio, "retire_effects") as retire:
                    with self.assertRaisesRegex(Blocked, "trio_pending_required"):
                        trio.exercise(cli, runner, owner, team, row)
                self.assertEqual(row["step_pass"], 0)
                self.assertEqual(retire.call_count, 1)
                self.assertEqual(retire.call_args.args[4], ["member"])


class RetireFailureTests(unittest.TestCase):
    def test_retire_restores_protected_and_strict_baseline(self):
        owner = dict(OWNER)
        team = make_team()
        runner = VisibilityRunner()
        runner.visibility = {actor["bot_id"]: "public" for actor in team.values()}
        cli = SimpleNamespace(group_id="group-1")
        row = {"current_operation": trio.op.OPERATOR_CLI_CHAT}

        trio.retire_effects(cli, runner, owner, team, ("member", "eng"), row)

        self.assertEqual(row["effects_cleanup"], "verified")
        self.assertEqual(set(runner.visibility.values()), {"protected"})
        self.assertIn(("delete_group", "group-1", team["member"]["bot_id"]),
                      runner.calls)
        for role in trio.ROLES:
            self.assertIn(("protect", role + "-bot", False), runner.calls)

    def test_retire_aggregates_failures_and_never_claims_verified(self):
        owner = dict(OWNER)
        team = make_team()
        runner = VisibilityRunner(fail_delete=True, fail_protect=True)
        cli = SimpleNamespace(group_id="group-1")
        row = {"current_operation": trio.op.OPERATOR_CLI_CHAT}
        with patch.object(trio, "cleanup_pair", side_effect=RuntimeError("pair")) as pair, \
             patch.object(trio, "verify_baseline", side_effect=RuntimeError("base")) as base:
            with self.assertRaisesRegex(Blocked, "trio_cleanup_unconfirmed"):
                trio.retire_effects(cli, runner, owner, team, ("member",), row)

        self.assertEqual(row["effects_cleanup"], "unconfirmed")
        self.assertEqual(pair.call_count, 1)
        self.assertEqual(base.call_count, 1)
        self.assertEqual(
            len([call for call in runner.calls if call[0] == "protect"]), 3)
        self.assertIn(("delete_group", "group-1", team["member"]["bot_id"]),
                      runner.calls)

    def test_create_group_without_id_fails_closed_without_delete(self):
        owner = dict(OWNER)
        team = make_team()
        runner = VisibilityRunner()
        cli = SimpleNamespace(group_id=None)
        row = {"current_operation": trio.op.OPERATOR_CLI_CREATE_GROUP}
        with patch.object(trio, "cleanup_pair"), \
             patch.object(trio, "verify_baseline"):
            with self.assertRaisesRegex(Blocked, "trio_cleanup_unconfirmed"):
                trio.retire_effects(cli, runner, owner, team, (), row)
        self.assertEqual(row["effects_cleanup"], "unconfirmed")
        self.assertFalse(any(call[0] == "delete_group" for call in runner.calls))

    def test_exercise_failure_runs_group_pair_and_visibility_cleanup(self):
        owner = dict(OWNER)
        team = make_team()
        runner = VisibilityRunner()
        row = {"step_pass": 0}
        cli = ScriptedCli([
            trio.op.OPERATOR_CLI_CREATE_GROUP,
            trio.op.OPERATOR_CLI_FRIEND_REQUEST_CHAT,
            trio.op.OPERATOR_CLI_FRIEND_REQUEST_LIST,
        ], [
            {"data": {"group_id": "group-1"}},
            {"data": {"admission": "ACCEPTED", "request_id": "request-1"}},
            RuntimeError("body failed"),
        ])
        original_execute = cli.execute

        def execute(operation, **kwargs):
            result = original_execute(operation, **kwargs)
            if operation == trio.op.OPERATOR_CLI_CREATE_GROUP:
                cli.group_id = result["data"]["group_id"]
            return result

        cli.execute = execute
        with patch.object(trio, "cleanup_pair") as pair:
            with self.assertRaisesRegex(RuntimeError, "body failed"):
                trio.exercise(cli, runner, owner, team, row)

        self.assertEqual(row["effects_cleanup"], "verified")
        self.assertEqual(row["current_operation"],
                         trio.op.OPERATOR_CLI_FRIEND_REQUEST_LIST)
        self.assertEqual(pair.call_count, 2)
        self.assertIn(("delete_group", "group-1", team["member"]["bot_id"]),
                      runner.calls)
        self.assertEqual(set(runner.visibility.values()), {"protected"})


class FakePoolRunner:
    def __init__(self, fail_delete=()):
        self.fail_delete = set(fail_delete)
        self.created = []
        self.deleted = []
        self.authorized = []

    def check_temp_browser(self):
        pass

    def live_temp_exclusions(self, owner, slots):
        return set()

    def create_temp_bot(self, owner):
        bot_id = f"tmp{len(self.created) + 1}"
        self.created.append(bot_id)
        return bot_id, f"https://approve.invalid/{bot_id}", {"name": bot_id}

    def authorize_temp_bot(self, owner, bot_id, link):
        self.authorized.append((bot_id, link))

    def post_temp_bot_auth_status(self, owner, bot_id, body):
        self.authorized.append((bot_id, body))

    def wait_temp_bot_issued(self, owner, bot_id):
        self.authorized.append((bot_id, "issued"))

    def wait_temp_bot_engine(self, owner, bot_id):
        self.authorized.append((bot_id, "engine"))

    def delete_temp_bot(self, owner, bot_id):
        if bot_id in self.fail_delete:
            raise RuntimeError("synthetic temp delete failure")
        self.deleted.append(bot_id)


class PoolLifecycleTests(unittest.TestCase):
    def _pool_setup(self, fail_delete=()):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        account_dir = root / "account-c"
        account_dir.mkdir()
        (account_dir / "bots.json").write_text(json.dumps({"bots": []}))
        profile = {"scenarios": {"temp_bot_friend_add_remove": {"owner": "C"}}}
        accounts = {"C": {
            "key": "C", "user_id": "owner-c", "account_dir": account_dir,
        }}
        runner = FakePoolRunner(fail_delete=fail_delete)
        constructor_calls = []

        def fake_runner(profile_arg, accounts_arg, **kwargs):
            constructor_calls.append((profile_arg, accounts_arg, kwargs))
            return runner

        return root, profile, accounts, runner, constructor_calls, fake_runner

    def test_pool_provisions_three_and_deletes_all_on_body_failure(self):
        root, profile, accounts, runner, constructors, fake_runner = self._pool_setup()
        evidence = {}
        seen = {}
        with patch.object(fresh, "Runner", side_effect=fake_runner), \
             patch.object(fresh, "verify_baseline"), \
             patch.object(fresh, "exit_bot_groups"):
            with self.assertRaisesRegex(Blocked, "body_failed"):
                with fresh.TempBotPool(
                        profile, accounts, {}, root, authorize=True,
                        evidence=evidence, size=3) as pool:
                    with pool.lease_team(trio.ROLES) as (_runner, team):
                        seen.update(team)
                        raise Blocked("body_failed")

        self.assertEqual(len(constructors), 1)
        self.assertTrue(constructors[0][2]["allow_write"])
        self.assertTrue(constructors[0][2]["authorize_temp_bot"])
        self.assertEqual(runner.created, ["tmp1", "tmp2", "tmp3"])
        self.assertEqual(runner.deleted, ["tmp3", "tmp2", "tmp1"])
        self.assertEqual(evidence["temp_cleanup"], "deleted")
        self.assertEqual(set(seen), set(trio.ROLES))
        self.assertEqual(len({row["bot_id"] for row in seen.values()}), 3)
        self.assertTrue(all(row["bot_id"].endswith(":owner-c")
                            for row in seen.values()))

    def test_pool_delete_failure_is_unconfirmed_and_blocks(self):
        root, profile, accounts, runner, _constructors, fake_runner = self._pool_setup(
            fail_delete={"tmp1"})
        evidence = {}
        with patch.object(fresh, "Runner", side_effect=fake_runner), \
             patch.object(fresh, "verify_baseline"), \
             patch.object(fresh, "exit_bot_groups"):
            with self.assertRaisesRegex(Blocked, "fresh_cleanup_unconfirmed"):
                with fresh.TempBotPool(
                        profile, accounts, {}, root, authorize=True,
                        evidence=evidence, size=3):
                    pass

        self.assertEqual(runner.deleted, ["tmp3", "tmp2"])
        self.assertEqual(evidence["temp_cleanup"], "unconfirmed")


class RunTrioLifecycleTests(unittest.TestCase):
    def _run_setup(self, *, fail_close=None, exercise_error=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "run"
        (root / "runs").mkdir(parents=True)
        events = []
        team = make_team()
        runner = object()
        owner = {"key": "C", "user_id": "owner-c", "cookie": "synthetic",
                 "tokens": {"existing": "existing-token"}}
        accounts = {"C": owner}
        row = {"kit": TRIO}
        state = {"provider_calls": [], "issued": [], "cli_calls": [],
                 "exercise_calls": []}

        class FakePool:
            def __init__(self, profile, account_arg, actors, root_arg, *,
                         authorize=False, size=1, evidence=None):
                events.append(("pool_init", authorize, size, evidence))

            def __enter__(self):
                events.append(("pool_enter",))
                return self

            def __exit__(self, exc_type, exc, tb):
                events.append(("pool_exit",
                               exc_type.__name__ if exc_type else None))
                if fail_close is not None:
                    raise fail_close
                return False

            @contextmanager
            def lease_team(self, roles):
                events.append(("lease", tuple(roles)))
                try:
                    yield runner, team
                finally:
                    events.append(("release",))

        class FakeCli:
            operations = tuple(f"op-{i}" for i in range(18))

            def __init__(self, team_arg, owner_arg, token, state_dir):
                state["cli_calls"].append(
                    (team_arg, owner_arg, token, Path(state_dir)))

        def issue(provider, account_arg, actors):
            state["provider_calls"].append(provider)
            state["issued"].append(actors["c_temp"])
            return {**actors, "c_temp": {
                **actors["c_temp"], "token": "fresh-token"}}

        def exercise(cli, runner_arg, owner_arg, team_arg, row_arg):
            state["exercise_calls"].append((cli, row_arg))
            if exercise_error is not None:
                raise exercise_error
            row_arg["step_pass"] = 18

        def digest(_path):
            return "digest"

        return root, events, runner, owner, accounts, row, state, (
            FakePool, FakeCli, issue, exercise, digest)

    def _invoke(self, setup, provider):
        root, events, runner, owner, accounts, row, state, patches = setup
        FakePool, FakeCli, issue, exercise, digest = patches
        with patch.object(trio, "TempBotPool", FakePool), \
             patch.object(trio, "TrioCli", FakeCli), \
             patch.object(trio, "with_issued_member", side_effect=issue), \
             patch.object(trio, "exercise", side_effect=exercise), \
             patch.object(trio, "digest", side_effect=digest):
            trio.run_trio({}, accounts, {}, root, provider, row)
        return root, events, runner, owner, row, state

    def test_run_trio_success_runs_three_bot_pool_and_marks_smoke(self):
        setup = self._run_setup()
        provider = lambda **kwargs: {"ok": True}
        root, events, runner, owner, row, state = self._invoke(setup, provider)

        self.assertEqual(row["status"], "PASS")
        self.assertEqual(row["category"], "trio_smoke")
        self.assertTrue(row["bound"])
        self.assertTrue(row["executed"])
        self.assertEqual(row["steps"], 18)
        self.assertEqual(row["omitted"], list(trio.OMITTED))
        self.assertFalse(row["grants_release_credit"])
        self.assertEqual(state["issued"][0]["bot_id"], "driver-bot:owner-c")
        self.assertEqual(state["cli_calls"][0][1]["key"], "C")
        self.assertEqual(state["cli_calls"][0][2], "fresh-token")
        self.assertTrue((root / "runs" / TRIO).is_dir())
        self.assertEqual(
            stat.S_IMODE((root / "runs" / TRIO).stat().st_mode), 0o700)
        self.assertEqual(events[0], ("pool_init", True, 3, row))
        self.assertEqual(events[1], ("pool_enter",))
        self.assertEqual(events[2], ("lease", trio.ROLES))
        self.assertIn(("release",), events)
        self.assertIn(("pool_exit", None), events)
        self.assertEqual(len(state["exercise_calls"]), 1)
        self.assertEqual(state["provider_calls"], [provider])

    def test_run_trio_reused_token_blocks_and_closes_pool(self):
        setup = self._run_setup()
        root, events, runner, owner, accounts, row, state, patches = setup
        owner["tokens"]["existing"] = "fresh-token"
        FakePool, FakeCli, issue, exercise, digest = patches
        with patch.object(trio, "TempBotPool", FakePool), \
             patch.object(trio, "TrioCli", FakeCli), \
             patch.object(trio, "with_issued_member", side_effect=issue), \
             patch.object(trio, "exercise", side_effect=exercise), \
             patch.object(trio, "digest", side_effect=digest):
            with self.assertRaisesRegex(Blocked, "fresh_bot_token_binding"):
                trio.run_trio({}, accounts, {}, root, lambda **kw: None, row)

        self.assertNotEqual(row.get("status"), "PASS")
        self.assertEqual(state["exercise_calls"], [])
        self.assertEqual(state["cli_calls"], [])
        self.assertIn(("pool_exit", "Blocked"), events)

    def test_run_trio_exercise_failure_closes_pool_without_pass(self):
        setup = self._run_setup(
            exercise_error=Blocked("trio_cleanup_unconfirmed"))
        with self.assertRaisesRegex(Blocked, "trio_cleanup_unconfirmed"):
            self._invoke(setup, lambda **kw: None)

        events, row = setup[1], setup[5]
        self.assertNotEqual(row.get("status"), "PASS")
        self.assertIn(("pool_exit", "Blocked"), events)

    def test_run_trio_pool_cleanup_failure_prevents_pass(self):
        setup = self._run_setup(
            fail_close=Blocked("fresh_cleanup_unconfirmed"))
        with self.assertRaisesRegex(Blocked, "fresh_cleanup_unconfirmed"):
            self._invoke(setup, lambda **kw: None)

        row = setup[5]
        self.assertNotEqual(row.get("status"), "PASS")
        self.assertNotEqual(row.get("category"), "trio_smoke")


if __name__ == "__main__":
    unittest.main()
