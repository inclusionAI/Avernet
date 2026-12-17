"""The stock-game replay binds the SDK artifact and actual voting seats to an original BCS run."""
import json
from pathlib import Path
import runpy
import unittest

from evidence.verify_archive import REFEREE

class StockReplayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parse_vote = staticmethod(runpy.run_path(str(REFEREE))["parse_vote"])

    def test_opening_archive_cannot_use_a_players_own_quote_even_with_a_new_checksum(self):
        import hashlib
        from evidence.verify_archive import verify_citations
        path = Path(__file__).parent / "evidence" / "stock-votes.json"
        batches = json.loads(path.read_text(encoding="utf-8"))
        opening = next(b for b in batches if b["version"].startswith("789bef31"))
        opening["tables"][0]["flows"][1]["sdk"]["refs"][1] = "E1"
        raw = json.dumps(opening, sort_keys=True, separators=(",", ":")).encode()
        with self.assertRaisesRegex(ValueError, "vote_evidence_refs"):
            verify_citations(opening, hashlib.sha256(raw).hexdigest())

    def test_stock_speeches_set_distinguishes_a_text_value_from_a_history_object(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import patch

        judge = runpy.run_path(str(REFEREE))
        line = "清晨赶路时偶尔会想到它。"
        state = {"session_id": "bcs_grp_test:archive", "phase": "SPEAK_RUNNING", "round": 1,
                 "words": {"civilian": "钢琴", "undercover": "古筝"},
                 "seats": [{"seat": 1, "display": "示例", "word": "钢琴", "kind": "bot"}],
                 "rounds": [{"order": [1], "renders": {"speak": 1}, "speeches": {}}]}
        with TemporaryDirectory() as temp, patch.dict("os.environ", BOT_DATA_DIR=temp):
            for value in ({"player": "1号 示例", "text": line}, line):
                judge["save_state"](state)
                args = SimpleNamespace(session=state["session_id"], round=1, stage="regular", attempt=1,
                                       json=json.dumps({"1": value}), flag=[])
                with redirect_stdout(StringIO()):
                    judge["cmd_speeches_set"](args)
                saved = judge["load_state"](args.session)["rounds"][0]["speeches"]["1"]
                self.assertEqual(saved["raw"], str(value))
                self.assertEqual(bool(saved["violation"]), isinstance(value, dict))

    def test_public_pk_rebuilds_digests_and_citations_from_prior_turns_only(self):
        from evidence.verify_archive import verify_triple
        folder = Path(__file__).parent / "evidence"
        series = json.loads((folder / "stock-dec15.json").read_text(encoding="utf-8"))
        totals = verify_triple(series)
        self.assertEqual((totals["public_turns"], totals["pk_speeches"], totals["pk_cited_votes"]), (67, 1, 1))
        last = series["tables"][-1]
        speech, pk = last["flows"][2:4]
        for obj, key, value in (
            (series, "tables", series["tables"][1:]), (series, "version", "0" * 40),
            (speech["public"], "4", speech["public"]["4"][::-1]),
            (speech, "run", series["tables"][0]["flows"][0]["run"]),
            (pk["public"], "5", "我投1号"), (pk, "eliminated", 4), (pk, "sha256", ["0" * 64] * 2),
            (pk["sdk"], "refs", ["E4", "E11"]), (pk["sdk"], "refs", ["E5", "E8"]),
            (pk["sdk"], "basis", "comparison"), (pk["sdk"], "elapsed_ms", 0),
        ):
            previous, obj[key] = obj[key], value
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify_triple(series)
            obj[key] = previous

    def test_every_voting_build_has_three_games_and_a_pinned_hint_mode(self):
        from evidence.verify_archive import VOTE_BUILDS, verify_vote_games
        path = Path(__file__).parent / "evidence" / "stock-votes.json"
        batches = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(batches), len(VOTE_BUILDS))
        for build in VOTE_BUILDS:
            self.assertEqual(len(set(build["sessions"])), 3)
        wrong = batches[0]["tables"][0]
        wrong["format_hints"] = []
        with self.assertRaisesRegex(ValueError, "missing handoff"):
            verify_vote_games(batches, [])

    def test_release_ballots_match_the_published_counts_and_cannot_reuse_pk_runs(self):
        from evidence.verify_archive import verify_vote_games
        folder = Path(__file__).parent / "evidence"
        batches = json.loads((folder / "stock-votes.json").read_text(encoding="utf-8"))
        pk = json.loads((folder / "stock-dec15.json").read_text(encoding="utf-8"))
        previous, release = verify_vote_games(batches, [pk])
        self.assertEqual((previous["eligible"], previous["hits"]), (3, 1))
        self.assertEqual((release["finished"], release["nodes"], release["traced"]), (3, 58, 46))
        self.assertEqual((release["eligible"], release["hits"], release["spy_votes"]), (3, 3, 1))
        self.assertEqual((release["cited_hits"], release["natural_pk"]), (3, 0))
        pk["tables"][0]["flows"][0]["run"] = batches[-1]["tables"][0]["flows"][0]["run"]
        with self.assertRaises(ValueError):
            verify_vote_games(batches, [pk])

    def test_pk_needs_positive_tied_original_votes_and_the_same_counted_leaders(self):
        from evidence.verify_archive import leaders
        seats = [1, 2, 3, 4, 5, 6]
        votes = dict(zip(map(str, seats), [2, 1, 2, 1, 1, 2]))
        self.assertEqual(leaders(votes, seats, seats, False), ([1, 2], {"1": 3, "2": 3}))
        self.assertEqual(leaders(dict.fromkeys(votes, "abstain"), seats, seats, False), ([], {}))
        self.assertEqual(leaders({**votes, "3": 1}, seats, seats, False)[0], [1])
        for bad in (3, 4, "abstain", True, 0, "1"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                leaders({**votes, "3": bad}, seats, [1, 2], True)
        with self.assertRaises(ValueError):
            leaders({"1": 2}, seats, seats, False)

    def test_pk_deadline_observations_reparse_with_the_original_referee(self):
        path = Path(__file__).parent / "evidence/pk-deadline.jsonl"
        pairs = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([p["case"] for p in pairs], ["slow_pk", "invalid_pk", "forced_pk", "normal_pk",
                                                     "incomplete_pk", "slow_regular"])
        for pair in pairs:
            case = pair["case"]
            order = [1, 4] if case == "forced_pk" else [1, 2]
            state = {"seats": [{"seat": n, "kind": "bot", "alive": True, "bot_uuid": f"bot-{n}"} for n in (1, 2, 4)],
                     "rounds": [{} if case == "slow_regular" else {"pk": {"order": order}}]}
            for revision in ("before", "after"):
                row = pair[revision]
                success = case in ("slow_regular", "normal_pk") or (revision == "after" and case != "incomplete_pk")
                self.assertEqual(row["status"], "completed" if success else "failed")
                self.assertTrue(row["stable_on_reread"])
                self.assertEqual(self.parse_vote(state, 4, row["artifact"] or ""), (row["parsed"], row["note"]))
                self.assertEqual(row["events"][-1]["event"], "final" if success else "error")
                if success:
                    self.assertLess(row["events"][-1]["elapsed_ms"], row["timeout_ms"])
                    if case == "slow_regular":
                        self.assertEqual(row["artifact"], "我弃权")
                    else:
                        self.assertIn(row["parsed"], set(order) - {4})
                else:
                    self.assertIsNone(row["artifact"])
        self.assertEqual(pairs[2]["after"]["requests"], 0)
