"""The offline viewer embeds only a projection of the published, completed games."""
import copy
import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parent


class SpectatorGameTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        html = (ROOT / "spectator.html").read_text(encoding="utf-8")
        embedded = re.search(r'<script type="application/json" id="matches">(.*?)</script>', html, re.S)
        cls.games = json.loads(embedded[1])
        evidence = ROOT / "evidence"
        first = json.loads((evidence / "stock-dec15.json").read_text(encoding="utf-8"))
        later = json.loads((evidence / "stock-votes.json").read_text(encoding="utf-8"))
        cls.batches = [first, *later]

    def test_refresh_is_reproducible_and_public_quotes_cannot_end_the_data_block(self):
        from evidence.verify_archive import render_spectator
        html = (ROOT / "spectator.html").read_text(encoding="utf-8")
        self.assertEqual(render_spectator(html, self.batches), html)
        first = copy.deepcopy(self.batches[0])
        first["tables"][0]["flows"][0]["public"]["1"] = "</script>别执行"
        revised = render_spectator(html, [first])
        self.assertEqual(revised.count("</script>"), html.count("</script>"))
        self.assertIn(r"\u003c/script>别执行", revised)

    def test_masked_speech_has_no_number_and_does_not_displace_later_citations(self):
        from evidence.verify_archive import render_spectator
        example = copy.deepcopy(next(b for b in self.batches if b['version'].startswith('789bef31')))
        speech, vote = example["tables"][-1]["flows"][:2]
        speech["public"]["1"] = "！"
        vote["sdk"]["refs"] = ["E2", "E3"]
        block = '<script type="application/json" id="matches"></script>'
        embedded = render_spectator(block, [example]).partition(">")[2].removesuffix("</script>")
        turn = json.loads(embedded)[0]["rounds"][0]
        self.assertEqual(turn["speeches"][0], [1, "！", None])
        self.assertEqual([s for s, _, ref in turn["speeches"] if ref in turn["refs"]], [3, 4])

    def test_each_viewer_round_is_a_projection_of_the_same_published_turn(self):
        records = [(g["version"][:8], t) for g in self.batches for t in reversed(g["tables"])]
        self.assertEqual(self.games[0]["source"], "0c6c6029")
        for g, (version, t) in zip(self.games, records, strict=True):
            self.assertEqual((g["build"], g["source"], g["worker"]), (version, t["session"], t["seat"]))
            self.assertEqual(g["undercover"], t["result"]["published_undercover"])
            winner = "平民" if t["result"]["winner"] == "civilian" else "卧底"
            self.assertEqual(g["result"], f"原桌{winner}获胜。")
            spoken = []
            for turn, a, v in zip(g["rounds"], t["flows"][::2], t["flows"][1::2], strict=True):
                expected = []
                for s, text in sorted(a["public"].items()):
                    ref = None
                    if any(c.isalnum() for c in text):
                        spoken.append([int(s), text])
                        ref = f"E{len(spoken)}"
                    expected.append([int(s), text, ref])
                self.assertEqual(turn, dict(
                    round=a["round"], stage=a["stage"], speeches=expected,
                    ballots=[[int(s), 0 if x == "abstain" else x] for s, x in v["counted"].items()], tied=v["tie"],
                    out=None if v["tie"] else v["eliminated"], refs=v.get("sdk", {}).get("refs")))
                if turn["refs"]:
                    lead, *rest = [spoken[int(ref[1:]) - 1] for ref in turn["refs"]]
                    self.assertEqual(lead[0], v["counted"][str(g["worker"])])
                    if rest:
                        self.assertEqual(lead[0] == rest[0][0], v["sdk"]["basis"] == "contradiction")
