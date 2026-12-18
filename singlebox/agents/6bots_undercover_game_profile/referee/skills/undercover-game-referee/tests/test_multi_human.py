"""Multi-Human isolation facts for the Undercover referee."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import shlex
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).parents[1] / "scripts" / "undercover.py"
spec = importlib.util.spec_from_file_location("undercover_multi", SCRIPT)
assert spec and spec.loader
uc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(uc)


class MultiHumanTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"BOT_DATA_DIR": self.temp.name}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.session_id = "group:game"
        self.humans = ["human-a", "human-b"]
        self.bots = [("主持人", "host"), ("玩家甲", "bot-1"), ("玩家乙", "bot-2"), ("玩家丙", "bot-3")]
        self.session = {
            "id": self.session_id,
            "group_id": "group",
            "participants": [
                {"bot_uuid": "host", "bot_name": "主持人", "actor_kind": "bot", "role": "manager"},
                *[{"bot_uuid": uuid, "bot_name": name, "actor_kind": "bot", "role": "worker"}
                  for name, uuid in self.bots[1:]],
                *[{"bot_uuid": actor, "actor_kind": "human", "mode": "present"} for actor in self.humans],
            ],
        }
        self.adds: list[list[str]] = []

    def cli(self, *args, **kwargs):
        if args[:2] == ("session", "get"):
            return 0, json.dumps(self.session), ""
        if args[:2] == ("collaborate", "permission"):
            return 0, '{"allowed":true}', ""
        if args[:2] == ("group-context", "add"):
            self.adds.append(list(args))
            return 0, '{"status":"ok"}', ""
        return 0, '{"allowed":true}', ""

    def invoke(self, *args):
        out = io.StringIO()
        with patch("sys.argv", [str(SCRIPT), *args]), contextlib.redirect_stdout(out):
            try:
                uc.main()
            except SystemExit as exc:
                self.assertEqual(exc.code, 2)
        return json.loads(out.getvalue())

    def begin_and_init(self):
        with patch.object(uc, "bcs_cli", side_effect=self.cli):
            begin = self.invoke("begin", "--session", self.session_id, "--referee-uuid", "host")
            self.assertEqual(begin["human_actor_ids"], self.humans)
            self.assertNotIn("human_actor_id", begin)
            init = self.invoke(*shlex.split(begin["init_command"])[1:])
        self.assertTrue(init["ok"], init)
        state = uc.load_state(self.session_id)
        return begin, init, state

    def assert_no_words(self, payload, state, *, actor: str | None = None):
        text = json.dumps(payload, ensure_ascii=False)
        for seat in state["seats"]:
            if actor is not None and seat.get("actor_id") == actor and seat["kind"] == "human":
                continue
            if seat["kind"] == "bot" and actor is not None:
                continue
            self.assertNotIn(seat["word"], text, f"{seat['seat']} 号词进入公开输出")

    def start_round(self, state):
        state["round"] = 1
        state["rounds"] = [{
            "round": 1,
            "order": [seat["seat"] for seat in sorted(state["seats"], key=lambda seat: seat["seat"])],
            "speeches": {}, "votes": {}, "counts": {}, "eliminated": None, "tie": False, "renders": {},
        }]

    def node_block(self, text: str, node_id: str) -> str:
        match = re.search(rf"(?ms)^      {re.escape(node_id)}:\n(.*?)(?=^      \S|\Z)", text)
        self.assertIsNotNone(match, node_id)
        return match.group(1)

    def test_begin_init_private_deal_and_no_word_in_group_output(self):
        _, init, state = self.begin_and_init()
        self.assertEqual(state["config"]["players"], 5)
        human_seats = [seat for seat in state["seats"] if seat["kind"] == "human"]
        self.assertEqual({seat["actor_id"] for seat in human_seats}, set(self.humans))
        self.assertEqual(len(state["private_word_entries"]), 2)
        self.assertEqual(len(set(state["private_word_entries"].values())), 2)
        self.assertNotIn("human_actor_id", state)
        self.assertNotIn("human_word", init)
        self.assert_no_words(init, state)
        self.assertEqual(len(self.adds), 2)
        by_actor = {seat["actor_id"]: seat for seat in human_seats}
        for call in self.adds:
            name = call[call.index("--name") + 1]
            actor = next(actor for actor, entry in state["private_word_entries"].items() if entry == name)
            visible = json.loads(call[call.index("--visible-to") + 1])["userIds"]
            self.assertEqual(set(visible), {"host", actor})
            self.assertIn(by_actor[actor]["word"], call)
        with patch.object(uc, "bcs_cli", side_effect=self.cli):
            word = self.invoke("my-word", "--session", self.session_id)
        self.assertNotIn("human_word", word)
        self.assert_no_words(word, state)

    def test_private_deal_failure_does_not_open_the_game(self):
        with patch.object(uc, "bcs_cli", side_effect=self.cli):
            begin = self.invoke("begin", "--session", self.session_id, "--referee-uuid", "host")
            with patch.object(uc, "publish_private_words", side_effect=uc.PrivateDealError()):
                result = self.invoke(*shlex.split(begin["init_command"])[1:])
        self.assertEqual(result["error"], "PRIVATE_DEAL_FAILED")
        self.assertFalse(uc.state_path(self.session_id).exists())

    def test_human_nodes_are_bound_and_never_carry_words(self):
        _, _, state = self.begin_and_init()
        self.start_round(state)
        speak, _ = uc.render_speak_yaml(state)
        vote, _ = uc.render_vote_yaml(state)
        human_nodes = [f"speak_{seat['seat']}" for seat in state["seats"] if seat["kind"] == "human"]
        for node_id in human_nodes:
            block = self.node_block(speak, node_id)
            self.assertIn("assignee:", block)
            self.assertIn("type: runtime_actor", block)
            for seat in state["seats"]:
                self.assertNotIn(seat["word"], block)
            self.assertNotIn('"word"', block)
        for seat in state["seats"]:
            if seat["kind"] != "human":
                continue
            node_id = f"vote_{seat['seat']}"
            block = self.node_block(vote, node_id)
            self.assertIn(f"actor: {uc.yq(seat['actor_id'])}", block)
            for other in state["seats"]:
                self.assertNotIn(other["word"], block)
            self.assertNotIn('"word"', block)
        self.assertEqual(sum(1 for _ in re.finditer("type: runtime_actor", speak)), 2)
        self.assertEqual(sum(1 for _ in re.finditer("type: runtime_actor", vote)), 2)
        self.assertIn("targets: [vote_1, vote_2, vote_3, vote_4, vote_5]", vote)
        self.assertEqual(vote.count("targets: [tally]"), 5)

    def test_bot_instructions_only_see_their_own_word(self):
        _, _, state = self.begin_and_init()
        self.start_round(state)
        for kind, render in (("speak", uc.render_speak_yaml), ("vote", uc.render_vote_yaml)):
            text, _ = render(state)
            for seat in state["seats"]:
                if seat["kind"] != "bot":
                    continue
                node_id = f"{kind}_{seat['seat']}"
                block = self.node_block(text, node_id)
                self.assertIn(seat["word"], block)
                for other in state["seats"]:
                    if other["seat"] == seat["seat"] or other["word"] == seat["word"]:
                        continue
                    self.assertNotIn(other["word"], block)

    def test_panel_projection_has_no_words_or_public_viewer_identity(self):
        _, _, state = self.begin_and_init()
        for kind in ("speak", "vote"):
            panel = uc.public_panel_projection(state, kind, 1)
            self.assertNotIn("currentViewerActorId", panel)
            self.assertNotIn("currentAction", panel)
            self.assertEqual(panel["privateWordEntries"], state["private_word_entries"])
            self.assert_no_words(panel, state)
            self.assertEqual(len(panel["nodeActorMap"]), 6)
        vote = uc.public_panel_projection(state, "vote", 1)
        self.assertEqual(vote["voteTallyNodeId"], "tally")
        self.assertEqual({c["actorId"] for c in vote["voteCandidates"]},
                         {uc.actor_id_for(seat, state) for seat in state["seats"] if seat["alive"]})
        self.assertNotIn("voteTallyNodeId", uc.public_panel_projection(state, "speak", 1))

    def test_vote_uses_dead_bot_when_all_bots_are_out(self):
        _, _, state = self.begin_and_init()
        for seat in state["seats"]:
            if seat["kind"] == "bot":
                seat["alive"] = False
        state["phase"] = "VOTE_RUNNING"
        self.start_round(state)
        text, bindings = uc.render_vote_yaml(state)
        self.assertIn("vote_start:", text)
        self.assertIn("kind: bot_task", text)
        starter = next(seat for seat in state["seats"] if seat["kind"] == "bot")
        self.assertIn(f"{starter['binding']}={starter['bot_uuid']}", bindings)

    def test_roster_rejects_too_many_humans_and_bad_multi_configuration(self):
        base_participants = list(self.session["participants"])
        self.session["participants"].extend(
            {"bot_uuid": f"human-{index}", "actor_kind": "human", "mode": "present"}
            for index in range(3, 6)
        )
        with patch.object(uc, "bcs_cli", side_effect=self.cli):
            result = self.invoke("begin", "--session", self.session_id, "--referee-uuid", "host")
        self.assertEqual(result["error"], "ROSTER_MISMATCH")
        self.session["participants"] = base_participants
        with patch.object(uc, "bcs_cli", side_effect=self.cli):
            begin = self.invoke("begin", "--session", self.session_id, "--referee-uuid", "host")
            result = self.invoke(*shlex.split(begin["init_command"])[1:], "--undercover", "4")
        self.assertEqual(result["error"], "BAD_CONFIG")

    def test_three_and_four_humans_with_three_bots(self):
        base_participants = [p for p in self.session["participants"] if p.get("actor_kind") != "human"]
        for count, humans in ((3, ["human-a", "human-b", "human-c"]),
                              (4, ["human-a", "human-b", "human-c", "human-d"])):
            with self.subTest(humans=count):
                self.session["id"] = f"group:game-{count}"
                self.session["participants"] = base_participants + [
                    {"bot_uuid": actor, "actor_kind": "human", "mode": "present"} for actor in humans
                ]
                state_path = uc.state_path(self.session["id"])
                if state_path.exists():
                    state_path.unlink()
                with patch.object(uc, "bcs_cli", side_effect=self.cli):
                    begin = self.invoke("begin", "--session", self.session["id"], "--referee-uuid", "host")
                    self.assertEqual(begin["human_actor_ids"], humans)
                    result = self.invoke(*shlex.split(begin["init_command"])[1:])
                self.assertTrue(result["ok"], result)
                state = uc.load_state(self.session["id"])
                self.assertEqual(len([s for s in state["seats"] if s["kind"] == "human"]), count)
                self.assertEqual(len(state["private_word_entries"]), count)
                self.assert_no_words(result, state)
                self.start_round(state)
                vote, _ = uc.render_vote_yaml(state)
                self.assertEqual(sum(1 for _ in re.finditer("type: runtime_actor", vote)), count)

    def test_injected_word_leak_is_caught(self):
        _, _, state = self.begin_and_init()
        panel = uc.public_panel_projection(state, "speak", 1)
        other = next(seat for seat in state["seats"] if seat["kind"] == "human" and seat["actor_id"] == "human-a")
        leak = {**panel, "debug": other["word"]}
        with self.assertRaises(AssertionError):
            self.assert_no_words(leak, state)
        bot_node = next(seat for seat in state["seats"] if seat["kind"] == "bot")
        leaky_call = ["group-context", "add", "--visible-to", json.dumps({"userIds": ["host", "human-a"]}),
                      "--content", bot_node["word"]]
        self.assertIn(bot_node["word"], leaky_call)


if __name__ == "__main__":
    unittest.main()
