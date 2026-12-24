"""Only the current manager's published, byte-decoded result can verify a table."""
import hashlib
import json
from pathlib import Path
import runpy
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evidence.check_result import REFEREE, check_result, player_receipt, referee_rules, vote_source


class PublishedResultTest(unittest.TestCase):
    def setUp(self):
        self.sid = "class-table.1:12345678"
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.profile = Path(temp.name)
        identity = self.profile / ".bcs/session.json"
        identity.parent.mkdir()
        identity.write_text('{"bot_uuid":"host"}', encoding="utf-8")
        self.save = self.profile / "undercover-game/class-table.1_12345678.json"
        self.save.parent.mkdir()
        self.state = {"session_id": self.sid, "referee_uuid": "host", "phase": "FINISHED", "round": 1,
                      "words": {"civilian": "词甲", "undercover": "词乙"},
                      "seats": [{"seat": 1, "display": "甲席", "role": "civilian", "word": "词甲"},
                                {"seat": 2, "display": "乙席", "role": "undercover", "word": "词乙"}],
                      "rounds": [{"round": 1, "renders": {"vote": 1}, "result_file": "out.json"}],
                      "result": {"winner": "civilian", "reason": "游戏结束", "round": 1},
                      "result_file_id": "file", "revealed_at": "time"}
        self.public = runpy.run_path(str(REFEREE))["build_public_result"](self.state)
        self.state["public_result"] = self.public.copy()
        self.details = {"id": self.sid, "session_id": self.sid, "status": "completed",
                        "participants": [{"role": "manager", "actor_kind": "bot", "bot_uuid": "host"}]}
        self.file = {"file_name": "out.json", "file_id": "file", "session_id": self.sid,
                     "status": "Ready", "owner": {"actor_kind": "Bot", "actor_id": "host"}}
        self.calls = []

    def test_rules_inspects_live_files_without_executing_them(self):
        workspace = self.profile / "workspace"
        skill = workspace / "skills" / "undercover-game-referee"
        shutil.copytree(REFEREE.parents[1], skill)
        (self.profile / "openclaw.json").write_text(
            json.dumps({"agents": {"defaults": {"workspace": str(workspace)}}}), encoding="utf-8")
        self.assertTrue(referee_rules(self.profile)["rules_match"])
        module = skill / "scripts/uc_rules.py"
        if module.exists():
            source = module.read_bytes()
            module.unlink()
            self.assertFalse(referee_rules(self.profile)["rules_match"])
            module.write_bytes(source)
        extra = skill / "scripts/stale.py"
        extra.write_text("raise RuntimeError()")
        self.assertFalse(referee_rules(self.profile)["rules_match"])
        extra.unlink()
        sentinel = self.profile / "executed"
        (skill / "scripts/undercover.py").write_text(
            "from pathlib import Path\nPath(" + repr(str(sentinel)) + ").touch()\n", encoding="utf-8")
        (skill / "references/commands.md").unlink()
        result = referee_rules(self.profile)
        self.assertFalse(result["rules_match"])
        changed = {r["path"]: r["actual_sha256"] for r in result["files"] if r["actual_sha256"] != r["expected_sha256"]}
        self.assertEqual(set(changed), {"scripts/undercover.py", "references/commands.md"})
        self.assertIsNone(changed["references/commands.md"])
        self.assertFalse(sentinel.exists())

    def cli(self, *args):
        self.calls.append(args)
        if args == ("session", "get", self.sid):
            return self.details
        if args[:3] == ("session", "file", "list"):
            return {"items": [self.file], "total": 1}
        self.assertEqual(args[:8], ("session", "file", "download", "--session", self.sid, "--file-id", "file", "--out"))
        Path(args[-1]).write_text(json.dumps(self.public), encoding="utf-8")
        return {}

    def check(self, *, show=False):
        self.save.write_text(json.dumps(self.state), encoding="utf-8")
        return check_result(self.sid, self.profile, self.cli, include_summary=show)

    def test_both_terminal_states_and_the_owners_download_are_required(self):
        self.assertEqual(self.check(), {"session_suffix": "12345678", "bcs_status": "completed",
                                        "referee_phase": "FINISHED", "round": 1, "result_verified": True,
                                        "status": "verified", "winner": "civilian",
                                        "result_sha256": hashlib.sha256(json.dumps(self.public).encode()).hexdigest()})
        self.public["summary"] = "another table"
        self.assertEqual(self.check()["status"], "published_result_differs")
        self.file["owner"]["actor_id"] = "another referee"
        self.assertEqual(self.check()["status"], "referee_file_not_found")
        self.details["status"] = "running"
        self.assertEqual(self.check()["status"], "waiting_for_both_terminals")

    def test_summary_is_the_original_download_and_only_visible_after_verification(self):
        self.assertEqual(self.check(show=True)["public_summary"], self.public["summary"])
        self.public["summary"] = "different reveal"
        self.assertNotIn("public_summary", self.check(show=True))
        self.details["status"] = "running"
        self.assertNotIn("public_summary", self.check(show=True))

    def test_workflow_receipt_names_unfinished_nodes_and_keeps_cards_private(self):
        self.details["status"] = "running"
        self.state.update(phase="AWAIT_PK_SPEAK_START", round=1)
        self.save.write_text(json.dumps(self.state), encoding="utf-8")
        run = {"run_id": "run", "session_id": self.sid, "created_by": "host", "status": "failed",
               "input": {"game": "谁是卧底", "round": 1, "history": "PRIVATE"}}
        nodes = [{"node_id": "speak_1", "status": "completed", "kind": "human_input", "final_output": "PRIVATE"},
                 {"node_id": "collect", "status": "failed", "kind": "bot_task", "attempt": 0}]
        detail = {"run_id": "run", "node_id": "collect", "status": "failed", "attempt": 0,
                  "error": "state-machine node 'collect' timed out after 600000ms"}

        def cli(*args):
            if args == ("collaboration", "query", "--run", "run", "--graph"):
                return {"run": run, "nodes": nodes}
            if args == ("collaboration", "query", "--run", "run", "--node", "collect"):
                return {"node": detail}
            return self.cli(*args)

        def check():
            return check_result(self.sid, self.profile, cli, workflow="run")

        receipt = check()
        self.assertFalse(receipt["result_verified"])
        self.assertEqual(receipt["workflow"], {"run": "run", "round": 1, "status": "failed",
                         "completed_nodes": 1, "total_nodes": 2, "outstanding": [
                             {"node": "collect", "kind": "bot_task", "status": "failed", "timeout_ms": 600000}]})
        self.assertNotIn("PRIVATE", json.dumps(receipt))
        detail["error"] = "upstream included PRIVATE"
        self.assertNotIn("timeout_ms", check()["workflow"]["outstanding"][0])
        self.assertNotIn("PRIVATE", json.dumps(check()))
        detail["run_id"] = "other"
        with self.assertRaises(ValueError):
            check()

    def test_workflow_must_belong_to_this_game_and_this_manager(self):
        valid = {"run_id": "run", "session_id": self.sid, "created_by": "host", "status": "running",
                 "input": {"game": "谁是卧底", "round": 1}}
        for changed in ({"run_id": "other"}, {"session_id": "other:session"}, {"created_by": "other"},
                        {"input": {"game": "private", "round": 1}}, {"input": ["other format"]}):
            with self.subTest(changed=changed):
                def cli(*args):
                    if args == ("collaboration", "query", "--run", "run", "--graph"):
                        return {"run": {**valid, **changed}, "nodes": []}
                    return self.cli(*args)

                with self.assertRaises(ValueError):
                    check_result(self.sid, self.profile, cli, workflow="run")

    def test_other_sessions_and_uninitialized_tables_cannot_verify(self):
        receipt = check_result(self.sid, self.profile, self.cli)
        self.assertEqual(receipt["status"], "referee_state_not_found")
        self.assertFalse(receipt["result_verified"])
        self.state["session_id"] = "bcs_grp_other:12345678"
        with self.assertRaises(ValueError):
            self.check()
        self.details["participants"][0]["bot_uuid"] = "other"
        with self.assertRaises(ValueError):
            check_result(self.sid, self.profile, self.cli)
        self.assertTrue(all(call == ("session", "get", self.sid) for call in self.calls))


class PlayerReceiptTest(unittest.TestCase):
    def test_regular_draw_cannot_be_logged_as_pk_or_a_citation(self):
        action = dict(event="fallback_regular_draw", seat=2)
        game = {"history": [{"speeches": {"2": "鞋柜旁。"}}]}
        self.assertEqual(vote_source(action, game, (1, 2), 2, False), {"decision": action["event"]})
        for record, pk in ((action, True), (dict(action, refs=["E1"]), False), (dict(action, seat=1), False)):
            with self.assertRaises(ValueError):
                vote_source(record, game, (1, 2), record["seat"], pk)

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.log = Path(temp.name) / "worker.log"
        self.judge = runpy.run_path(str(REFEREE))
        self.sid = "table:deadbeef"
        self.seat = "sdk"
        self.state = {
            "session_id": self.sid, "referee_uuid": "manager", "human_actor_id": "human",
            "words": {"civilian": "词甲", "undercover": "词乙"},
            "seats": [{"seat": i, "kind": "bot" if i != 2 else "human", "display": f"{i}号",
                       "bot_uuid": bot, "alive": i != 2, "word": "词甲"}
                      for i, bot in enumerate((self.seat, "", "other"), 1)],
            "rounds": [{"round": 1, "order": [1, 2, 3],
                        "speeches": {"1": {"raw": "一条发言", "violation": None}},
                        "votes": {"1": {"raw": "我投2号", "display": "我投2号", "target": 2, "note": None}},
                        "pk": {"order": [2, 3], "speeches": {},
                               "votes": {"1": {"raw": "我投3号", "display": "我投3号", "target": 3, "note": None}}}}],
        }
        self.runs, self.nodes, self.events = {}, {}, []
        for i, (name, raw) in enumerate([("speak_1", "一条发言"), ("vote_1", "我投2号"), ("vote_1", "我投3号")]):
            run = f"sm-00000000-0000-0000-0000-{i:012d}"
            delivery = f"smnode-{run}-{name}-0"
            game = {"game": "谁是卧底", "round": 1, "rule": "请发言",
                    "history": [{"round": 1, "speeches": [{"seat": 2, "text": "公开引文"}]}]}
            if i:
                game["phase"] = "投票" if i == 1 else "PK 投票"
            self.runs[run] = {"run_id": run, "session_id": self.sid, "created_by": "manager",
                              "status": "completed", "input": game}
            self.nodes[run] = {"run_id": run, "node_id": name, "assignee_bot_id": self.seat, "status": "completed",
                               "delivery_request_id": delivery, "attempt": 0, "artifact_text": raw}
            fields = {"node": name, "session_id": self.sid, "run_id": delivery}
            self.events.append(dict(fields, event="accepted"))
            if i == 1:
                self.events.append(dict(fields, event="vote_evidence", seat=2, basis="card", refs=["E1"]))
            if i == 2:
                self.events.append(dict(fields, event="fallback_pk_draw", seat=3))
            self.events.append(dict(fields, event="final"))

    def cli(self, *args):
        run = args[3]
        if args[-1] == "--graph":
            return {"run": self.runs[run], "nodes": [self.nodes[run]] if run in self.nodes else []}
        return {"node": self.nodes[run]}

    def check(self, *, counted_votes=False):
        self.log.write_text("unrelated message\n" + "\n".join(map(json.dumps, self.events)), encoding="utf-8")
        return player_receipt(self.state, self.seat, self.log, self.cli, self.judge, counted_votes=counted_votes)

    def test_live_receipt_checks_the_context_against_the_actual_opening_choices(self):
        game = {"round": 1, "history": [{"round": 1, "speeches": {"1": "本人", "2": "甲", "3": "乙", "4": "丙"}}]}
        action = dict(event="vote_evidence", seat=2, basis="comparison", refs=["E2", "E1"])
        with self.assertRaisesRegex(ValueError, "cited public speech"):
            vote_source(action, game, (2, 3, 4), 2, False)
        for choices, pk in (((2, 3), False), ((2, 3, 4), True)):
            self.assertEqual(vote_source(action, game, choices, 2, pk)["refs"], action["refs"])
        action["refs"][1] = "E4"
        self.assertEqual(vote_source(action, game, (2, 3, 4), 2, False)["refs"], action["refs"])

    def test_missing_decision_fails_only_when_an_eligible_quote_was_available(self):
        self.events = [e for e in self.events if e["event"] != "vote_evidence"]
        with self.assertRaises(ValueError):
            self.check()
        list(self.runs.values())[1]["input"]["history"][0]["speeches"][0]["seat"] = 1
        self.assertEqual(self.check()["turns"][1]["decision"], "unattributed")

    def test_unfinished_table_can_locate_a_changed_speech_without_publishing_it(self):
        run = next(iter(self.runs))
        profile = self.log.parent / "undercover-referee"
        for folder, bot in ((profile, "manager"), (profile.parent / "undercover-player-xiaoman", self.seat)):
            (folder / ".bcs").mkdir(parents=True)
            (folder / ".bcs/session.json").write_text(json.dumps({"bot_uuid": bot}))
        statefile = profile / "undercover-game/table_deadbeef.json"
        statefile.parent.mkdir()
        self.state.update(phase="AWAIT_NEXT_ROUND", round=1)
        self.state["rounds"][0]["speeches"]["1"] = {"raw": "长" * 46, "violation": "超过 25 字"}
        statefile.write_text(json.dumps(self.state))
        self.log.write_text("\n".join(map(json.dumps, self.events)))

        def cli(*args):
            if args[0] == "session":
                return {"session_id": self.sid, "status": "running", "participants": [
                    {"role": "manager", "actor_kind": "bot", "bot_uuid": "manager"}]}
            if args[-1] == "--graph":
                return {"run": self.runs[run], "nodes": [self.nodes[run]]}
            return self.cli(*args)

        def check():
            return check_result(self.sid, profile, cli, workflow=run, player_log=self.log, include_summary=True)

        result = check()
        self.assertFalse(result["result_verified"])
        self.assertEqual(result["workflow"].get("speech"), {
            "node": "speak_1", "sdk_chars": 4, "referee_chars": 46, "same_raw": False,
            "source_violation": False, "recorded_violation": True})
        for secret in ("词甲", "一条发言", "长" * 46, "我投2号", "public_summary"):
            self.assertNotIn(secret, json.dumps(result, ensure_ascii=False))
        self.nodes[run]["assignee_bot_id"] = "other"
        with self.assertRaises(ValueError):
            check()
        self.nodes[run]["assignee_bot_id"] = self.seat
        self.nodes[run]["artifact_text"] = None
        with self.assertRaises(ValueError):
            check()

    def test_equivalent_ballot_requires_opt_in_and_preserves_the_mismatch(self):
        regular = self.state["rounds"][0]["votes"]["1"]
        regular["raw"] = "我投 2 号"
        with self.assertRaisesRegex(ValueError, "differs"):
            self.check()
        votes = self.check(counted_votes=True)["turns"][1:]
        self.assertEqual([(v["ballot"], v["same_verbatim"]) for v in votes], [("我投2号", False), ("我投3号", True)])
        for raw in ("我投3号", "我弃权", "我投1号", "没有票", None):
            regular["raw"] = raw
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.check(counted_votes=True)

    def test_counted_vote_uses_the_referees_leak_check_before_comparing_targets(self):
        vote = self.state["rounds"][0]["votes"]["1"]
        for text in ("我投2号，词甲", "我投2号，词乙"):
            vote["raw"] = text
            self.assertEqual(self.judge["parse_vote"](self.state | {"rounds": [{}],
                             "seats": [s | {"alive": True} for s in self.state["seats"]]}, 1, text), (2, None))
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.check(counted_votes=True)
        vote["raw"] = "我投2号" + "。" * 7
        vote["violation"] = "超过 10 字"
        self.assertFalse(self.check(counted_votes=True)["turns"][1]["same_verbatim"])
        vote["violation"] = None
        with self.assertRaises(ValueError):
            self.check(counted_votes=True)

    def test_counted_vote_option_keeps_speech_and_sdk_format_strict(self):
        speech, vote, pk = self.nodes.values()
        for node, text in ((speech, "改写"), (vote, "我投 2 号"), (pk, "我弃权")):
            original = node["artifact_text"]
            node["artifact_text"] = text
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.check(counted_votes=True)
            node["artifact_text"] = original

    def test_rebuilds_living_seats_and_pk_without_leaking_speech_or_identity(self):
        self.events.append(dict(self.events[0], session_id="another-session"))
        receipt = self.check()
        self.assertEqual((receipt["speeches"], receipt["valid_votes"], receipt["speech_violations"]), (1, 2, 0))
        self.assertEqual([t.get("decision") for t in receipt["turns"]], [None, "vote_evidence", "fallback_pk_draw"])
        for private in ("词甲", self.sid, "一条发言", "公开引文", "manager", "smnode-"):
            self.assertNotIn(private, json.dumps(receipt, ensure_ascii=False))

    def test_rejects_cross_session_or_misattributed_delivery(self):
        run = next(iter(self.runs))
        for obj, field, value in ((self.runs[run], "session_id", "another-session"),
                                  (self.runs[run], "created_by", "other-bot"),
                                  (self.nodes[run], "delivery_request_id", "another-attempt"),
                                  (self.nodes[run], "attempt", 1), (self.nodes[run], "assignee_bot_id", "other"),
                                  (self.nodes[run], "artifact_text", "被改写的发言"),
                                  (self.events[3], "seat", 3), (self.events[3], "refs", ["E2"]),
                                  (self.events[-1], "event", "aborted")):
            previous, obj[field] = obj[field], value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.check()
            obj[field] = previous

    def retry(self, index=1, terminal="aborted"):
        final = list(self.runs)[index]
        old = f"sm-10000000-0000-0000-0000-{index:012d}"
        run, node = self.runs[final], self.nodes[final]
        name = node["node_id"]
        run["input"]["submission_id"] = final
        self.runs[old] = dict(run, run_id=old, status="failed", input=dict(run["input"], submission_id=old))
        key = f"smnode-{old}-{name}-0"
        self.nodes[old] = dict(node, run_id=old, delivery_request_id=key, artifact_text="旧内容")
        self.state.setdefault("processed_runs", {})[old] = final
        rnd = self.state["rounds"][0]
        stage = rnd["pk"] if index == 2 else rnd
        stage.setdefault("renders", {})[name.split("_")[0]] = 2
        for event in ("accepted", terminal):
            self.events.append(dict(node=name, run_id=key, session_id=self.sid, event=event))
        return old, final

    def test_verified_retry_keeps_only_the_new_delivery(self):
        speech = self.retry(0, "interrupted")
        vote = self.retry(1, "final")
        receipt = self.check()
        self.assertEqual((receipt["speeches"], receipt["valid_votes"]), (1, 2))
        for index, (old, final) in enumerate((speech, vote)):
            self.assertEqual(receipt["turns"][index]["retries"], 1)
            self.assertEqual(receipt["turns"][index]["run"], final)
            self.assertNotIn(old, json.dumps(receipt))
        self.retry(2)
        with self.assertRaisesRegex(ValueError, "across regular and PK"):
            self.check()

    def test_no_implicit_legacy_fallback_for_missing_proof(self):
        with patch.dict(self.state, version=7), self.assertRaises(ValueError):
            self.check()
        self.state["rounds"][0]["renders"] = {"vote": 2}
        with self.assertRaises(ValueError):
            self.check()
        old, final = self.retry()
        self.assertEqual(self.check()["turns"][1]["retries"], 1)
        for run in (old, final):
            self.runs[run]["input"]["phase"] = "other"
        with self.assertRaises(ValueError):
            self.check()
        for run in (old, final):
            self.runs[run]["input"]["phase"] = "投票"
        self.events = self.events[:-2]
        with self.assertRaisesRegex(ValueError, "Missing SDK log"):
            self.check()

    def test_two_retries_can_include_a_failure_before_dispatch(self):
        old, final = self.retry(2, "error")
        middle = old.replace("10000000", "20000000")
        self.state["processed_runs"] = {old: middle, middle: final}
        self.state["rounds"][0]["pk"]["renders"]["vote"] = 3
        self.runs[middle] = dict(self.runs[old], run_id=middle, input=dict(self.runs[old]["input"], submission_id=middle))
        self.assertEqual(self.check()["turns"][2]["retries"], 2)
        self.runs[middle]["status"] = "completed"
        with self.assertRaises(ValueError):
            self.check()

    def test_unproven_replacements_and_duplicate_terminals_still_fail(self):
        old, final = self.retry()
        run, node = self.runs[old], self.nodes[old]
        for record, key, bad in (
                (run, "status", "completed"), (run, "status", "aborted"), (run, "session_id", "other"),
                (run["input"], "round", 2), (run["input"], "phase", "PK 投票"),
                (run["input"], "submission_id", final), (node, "assignee_bot_id", "other"),
                (node, "delivery_request_id", "wrong"), (self.state, "processed_runs", {}),
                (self.state, "processed_runs", {old: old}), (self.state, "processed_runs", {old: final, final: old})):
            with self.subTest(key=key, bad=bad), patch.dict(record, {key: bad}):
                with self.assertRaises(ValueError):
                    self.check()
        self.events.append(self.events[-1])
        with self.assertRaises(ValueError):
            self.check()

    def test_detects_missing_duplicate_or_miscounted_turn(self):
        self.events.append(self.events[-1])
        with self.assertRaises(ValueError):
            self.check()
        self.events.pop()
        self.state["rounds"][0]["pk"]["votes"]["1"]["target"] = 2
        with self.assertRaises(ValueError):
            self.check()
        self.events = self.events[:-3]
        with self.assertRaisesRegex(ValueError, "does not cover"):
            self.check()
