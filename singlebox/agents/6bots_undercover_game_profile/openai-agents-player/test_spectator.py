"""The offline viewer embeds only a projection of the published, completed games."""
import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parent


class SpectatorGameTest(unittest.TestCase):
    def test_playable_rounds_match_the_original_public_record(self):
        html = (ROOT / "spectator.html").read_text(encoding="utf-8")
        embedded = re.search(r'<script type="application/json" id="matches">(.*?)</script>', html, re.S)
        games = json.loads(embedded[1])
        original = json.loads((ROOT / "evidence/mixed-games.json").read_text(encoding="utf-8"))["games"]
        self.assertEqual([g["source"] for g in games], [g["session_suffix"] for g in original])
        for game, reference in zip(games, original):
            self.assertEqual(reference["rules"]["undercover"], 1)
            self.assertEqual(reference["result"]["reason"], "卧底已经全部出局")
            self.assertEqual(game["undercover"], reference["rounds"][-1]["eliminated_seat"])
            self.assertEqual(game["worker"], reference["replacement_seat"])
            self.assertEqual(len(game["rounds"]), len(reference["rounds"]))
            for turn, archive in zip(game["rounds"], reference["rounds"]):
                self.assertTrue(archive["tallied"])
                self.assertEqual(turn, {
                    "round": archive["round"], "stage": archive["stage"],
                    "speeches": [[s["seat"], s["text"]] for s in archive["public_speeches"]],
                    "ballots": [[v["seat"], v["target"]] for v in archive["public_ballots"]],
                    "out": archive["eliminated_seat"], "tied": archive["tied"],
                })
