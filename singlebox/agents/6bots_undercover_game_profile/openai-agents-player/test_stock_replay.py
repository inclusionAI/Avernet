"""The stock-game replay binds the SDK artifact and actual voting seats to an original BCS run."""
import copy
import json
from pathlib import Path
import runpy
import unittest

from evidence.verify_free_table import REFEREE, verify_stock


class StockReplayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).parent / "evidence/grounded-games.json"
        cls.sample = json.loads(path.read_text(encoding="utf-8"))
        cls.parse_vote = staticmethod(runpy.run_path(str(REFEREE))["parse_vote"])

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
