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
