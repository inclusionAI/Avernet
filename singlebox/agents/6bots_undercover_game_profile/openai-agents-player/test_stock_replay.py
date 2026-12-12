"""The stock-game replay binds the SDK artifact and actual voting seats to an original BCS run."""
import copy
import json
from pathlib import Path
import runpy
import unittest

from evidence.verify_free_table import REFEREE, verify_first_use, verify_owner_use, verify_stock


class StockReplayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).parent / "evidence/grounded-games.json"
        cls.sample = json.loads(path.read_text(encoding="utf-8"))
        cls.parse_vote = staticmethod(runpy.run_path(str(REFEREE))["parse_vote"])

    def test_first_use_binds_both_terminal_records_and_both_clocks(self):
        folder = Path(__file__).parent / "evidence"
        record = json.loads((folder / "cold-onboarding.json").read_text(encoding="utf-8"))
        transcript = (folder / "cold-onboarding-receipts.jsonl").read_bytes()
        receipt = verify_first_use(record, transcript)
        self.assertEqual(receipt["sdk_finals"], 2)
        for changed in (transcript.splitlines()[0], transcript.replace(b'"sdk_finals": 2', b'"sdk_finals": 1', 1)):
            with self.assertRaises(ValueError):
                verify_first_use(record, changed)
        changed = copy.deepcopy(record)
        changed["actual_receipt"]["timing"]["elapsed_seconds"] = 1
        with self.assertRaises(ValueError):
            verify_first_use(changed, transcript)
        record["wall_clock"]["seconds_command_to_final_check"] += 1
        with self.assertRaises(ValueError):
            verify_first_use(record, transcript)

    def test_followup_rejects_older_rooms_and_out_of_order_labels(self):
        path = Path(__file__).parent / "evidence/stock-followup.json"
        series = json.loads(path.read_text(encoding="utf-8"))["series"][0]
        verify_stock(series, self.parse_vote)
        for key, value in (("registered_label", "unexpected"), ("session_created_at_ms", 1),
                           ("human_start_at_ms", [1, 2])):
            with self.subTest(changed=key):
                changed = copy.deepcopy(series)
                changed["sessions"][0][key] = value
                with self.assertRaises(ValueError):
                    verify_stock(changed, self.parse_vote)

    def test_published_speech_is_bound_to_its_actual_bytes_and_seat(self):
        path = Path(__file__).parent / "evidence/stock-followup.json"
        series = json.loads(path.read_text(encoding="utf-8"))["series"][0]
        room = next(g for g in series["sessions"] if g["session_suffix"] == "154f4a4b")
        speech = room["sdk_speech_deliveries"][0]
        self.assertEqual(len(speech["public_speech"]), speech["sdk_chars"])
        for key, value in (("public_speech", "替换后的发言"), ("node", "speak_6"),
                           ("sdk_final_matches_bcs_delivery", False)):
            with self.subTest(changed=key):
                original = speech[key]
                speech[key] = value
                with self.assertRaises(ValueError):
                    verify_stock(series, self.parse_vote)
                speech[key] = original

    def test_registered_series_binds_the_worker_and_host_configuration(self):
        source = Path(__file__).parent / "evidence/stock-followup.json"
        series = next(s for s in json.loads(source.read_text(encoding="utf-8"))["series"]
                      if "native_loop_guard" in s["protocol"])
        for changed in ("worker", "threshold", "room", "admission"):
            with self.subTest(changed=changed):
                record = copy.deepcopy(series)
                room = record["sessions"][0]
                if changed == "worker":
                    record["worker_sha256"]["main.py"] = "0" * 64
                elif changed == "threshold":
                    room["native_tool_observation"]["loop_guard"]["criticalThreshold"] += 1
                elif changed == "room":
                    room["native_tool_observation"]["session_suffix"] = record["sessions"][1]["session_suffix"]
                else:
                    room["native_loop_guard_verified_before_session"] = False
                with self.assertRaises(ValueError):
                    verify_stock(record, self.parse_vote)

    def test_split_model_tables_bind_each_seat_and_the_original_game_files(self):
        path = Path(__file__).parent / "evidence/stock-followup.json"
        series = next(s for s in json.loads(path.read_text(encoding="utf-8"))["series"] if "player_model" in s)
        verify_stock(series, self.parse_vote)
        for changed in ("host", "stock_player", "sdk", "role_files", "missing_player_model"):
            with self.subTest(changed=changed):
                data = copy.deepcopy(series)
                admission = data["sessions"][0]["admission"]
                if changed == "host":
                    admission["openclaw_role_models"]["undercover-referee"] = data["player_model"]
                elif changed == "stock_player":
                    admission["openclaw_role_models"]["undercover-player-hehe"] = data["model"]
                elif changed == "sdk":
                    admission["sdk_model"] = data["model"]
                elif changed == "role_files":
                    admission["original_role_inputs"]["sha256"] = "0" * 64
                else:
                    del data["player_model"]
                with self.assertRaises(ValueError):
                    verify_stock(data, self.parse_vote)

        observed = next(g for g in series["sessions"] if "opening_observation" in g)
        observed["opening_observation"]["session_suffix"] = "other-room"
        with self.assertRaises(ValueError):
            verify_stock(series, self.parse_vote)

    def test_owner_first_use_keeps_failed_attempts_separate_from_repeat_runs(self):
        folder = Path(__file__).parent / "evidence"
        owner = json.loads((folder / "cold-onboarding.json").read_text(encoding="utf-8"))["self_provisioned"]
        lines = (folder / owner["receipt_file"]).read_bytes().splitlines()
        verify_owner_use(owner, b"\n".join(lines))
        with self.assertRaises(ValueError):
            verify_owner_use(owner, b"\n".join(lines[2:] + lines[:2]))
        owner["elapsed_seconds"]["first_read_to_first_visible_receipt"] -= 60
        with self.assertRaises(ValueError):
            verify_owner_use(owner, b"\n".join(lines))

    def test_completed_games_and_pk_use_recorded_workflows(self):
        rooms, counts = verify_stock(self.sample, self.parse_vote)
        self.assertEqual(len(self.sample["sessions"]), 7)
        self.assertEqual(rooms, ["d9f8e220", "222fddd0", "bcea0ca9"])
        self.assertEqual(counts["valid_votes"], 5)
        self.assertEqual(counts["speeches"], 4)

    def test_current_tables_bind_vote_delivery_to_its_referee_round_and_decision(self):
        source = Path(__file__).parent / "evidence/stock-acceptance.json"
        series = json.loads(source.read_text(encoding="utf-8"))["ordinary_ollama_followup"]
        rooms, _ = verify_stock(series, self.parse_vote)
        self.assertEqual(len(series["sessions"]), series["protocol"]["planned_rooms"])
        self.assertIn("d27669f8", rooms)
        room = next(g for g in series["sessions"] if g["session_suffix"] == "d27669f8")
        abstention = next(v for v in room["vote_evidence"] if v["artifact"] == "我弃权")
        with self.subTest(reason="another round"):
            abstention["round"] += 1
            with self.assertRaises(ValueError):
                verify_stock(series, self.parse_vote)
            abstention["round"] -= 1
        with self.subTest(reason="changed vote"):
            abstention["referee_display"] = "我投3号"
            with self.assertRaises(ValueError):
                verify_stock(series, self.parse_vote)

    def test_unfinished_room_ballot_is_bound_to_its_bcs_vote_and_referee(self):
        source = Path(__file__).parent / "evidence/stock-acceptance.json"
        original = json.loads(source.read_text(encoding="utf-8"))["ordinary_ollama_followup"]
        for change in ("decision", "counted", "seat roster", "delivery", "round", "all attempts"):
            with self.subTest(change=change):
                series = copy.deepcopy(original)
                room = next(g for g in series["sessions"] if g["session_suffix"] == "5e10ff93")
                vote = room["vote_evidence"][0]
                if change == "decision":
                    vote["referee_display"] = "我弃权"
                elif change == "counted":
                    vote["same_counted_ballot"] = False
                elif change == "seat roster":
                    room["graphs"][1]["node_ids"].remove("vote_2")
                elif change == "delivery":
                    room["vote_evidence"].clear()
                elif change == "round":
                    vote["round"] += 1
                else:
                    series["totals_all_attempts"]["worker"]["valid_votes"] += 1
                with self.assertRaises(ValueError):
                    verify_stock(series, self.parse_vote)

    def test_delivered_vote_awaiting_tally_is_separate_from_counted_ballots(self):
        source = Path(__file__).parent / "evidence/stock-acceptance.json"
        series = json.loads(source.read_text(encoding="utf-8"))["ordinary_ollama_followup"]
        room = next(g for g in series["sessions"] if g["session_suffix"] == "5e10ff93")
        room["phase"] = "VOTE_RUNNING"
        tally = room["graphs"][-1]
        tally.update(status="running", nodes={"completed": len(tally["node_ids"]) - 1, "running": 1})
        room["all_graphs_completed"] = False
        proof = room["vote_evidence"][0]
        proof.update(referee_display=None, same_counted_ballot=False)
        room["ballots"].clear()
        room["actions"]["valid_votes"] -= 1
        series["totals_all_attempts"]["worker"]["valid_votes"] -= 1
        verify_stock(series, self.parse_vote)
        proof["same_counted_ballot"] = True
        with self.assertRaises(ValueError):
            verify_stock(series, self.parse_vote)

    def test_preregistered_release_requires_every_attempt_and_the_shipped_rule_files(self):
        source = Path(__file__).parent / "evidence/stock-dec11.json"
        original = json.loads(source.read_text(encoding="utf-8"))["clean_tables"]
        verify_stock(original, self.parse_vote)
        for change in ("missing attempt", "missing integrity checks", "different release rules", "unreported live edit", "unearned result"):
            with self.subTest(change=change):
                series = copy.deepcopy(original)
                if change == "missing attempt":
                    series["sessions"].pop()
                elif change == "missing integrity checks":
                    del series["original_rule_sha256"]
                elif change == "unearned result":
                    series["sessions"][0]["same_result_on_reread"] = True
                elif change == "different release rules":
                    series["original_rule_sha256"]["scripts/undercover.py"] = "0" * 64
                else:
                    sample = series["sessions"][0]["rule_checks"]
                    sample["last"]["scripts/undercover.py"] = "0" * 64
                    sample["changed_during_observation"] = False
                with self.assertRaises(ValueError):
                    verify_stock(series, self.parse_vote)

    def test_model_selected_table_requires_the_result_receipt_from_that_same_room(self):
        source = Path(__file__).parent / "evidence/stock-dec11.json"
        series = json.loads(source.read_text(encoding="utf-8"))["optional_model_selected_table"]
        rooms, totals = verify_stock(series, self.parse_vote)
        self.assertEqual(rooms, ["1347714a"])
        self.assertEqual(totals["completed_nodes"], 48)
        receipt = series["sessions"][0]["result_receipt"]
        receipt["session_suffix"] = "another-room"
        with self.assertRaises(ValueError):
            verify_stock(series, self.parse_vote)

    def test_wrong_pk_seat_changed_artifact_and_duplicate_games_are_rejected(self):
        for change in ("pk", "artifact", "duplicate", "published_total"):
            with self.subTest(change=change):
                data = copy.deepcopy(self.sample)
                game = next(g for g in data["sessions"] if g["session_suffix"] == "222fddd0")
                if change == "pk":
                    names = game["graphs"][-2]["node_ids"]
                    names[names.index("speak_1")] = "speak_3"
                elif change == "artifact":
                    game["vote_evidence"][-1]["artifact"] = "我投6号"
                elif change == "duplicate":
                    data["sessions"].append(game)
                else:
                    data["totals_finished_only"]["completed_nodes"] += 1
                with self.assertRaises(ValueError):
                    verify_stock(data, self.parse_vote)
