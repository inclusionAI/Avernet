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
            for value in ({"player": "1号 示例", "text": line}, {"seat": 1, "text": line}, line):
                judge["save_state"](state)
                args = SimpleNamespace(session=state["session_id"], round=1, stage="regular", attempt=1,
                                       json=json.dumps({"1": value}), flag=[])
                with redirect_stdout(StringIO()):
                    judge["cmd_speeches_set"](args)
                saved = judge["load_state"](args.session)["rounds"][0]["speeches"]["1"]
                self.assertEqual(saved["raw"], str(value))
                self.assertEqual(bool(saved["violation"]), isinstance(value, dict))

    def test_archive_replays_the_real_tie_and_rejects_changes(self):
        from evidence.verify_archive import verify
        archive = Path(__file__).parent / "evidence/stock-games.json"
        series = json.loads(archive.read_text(encoding="utf-8"))
        totals = verify(series)
        self.assertEqual((totals["finished"], totals["natural_pk"], totals["pk_votes"]), (3, 2, 2))
        self.assertEqual((totals["handoffs"], totals["traced"], totals["nodes"]), (79, 73, 103))
        self.assertEqual((totals["hits"], totals["eligible"]), (3, 6))
        first, _, last = series["tables"]
        opening = first["flows"][1]
        speech, pk = last["flows"][2:4]
        retry = last["flows"][5]["sdk"]
        for obj, key, value, message in (
            (series, "tables", series["tables"][1:], "deployment"),
            (first, "format_hints", ["speak"], "stock games"),
            (first["flows"][0]["sdk"], "speech_sha256", "0" * 64, "Speech ruling"),
            (retry, "events", retry["events"][:3] + ["pk_reference_retry"] + retry["events"][-2:], "cited vote"),
            (opening["sdk"], "refs", ["E3", "E5"], "cited public speech"),
            (speech["public"], "2", "改写过的句子", "Public text"),
            (speech, "run", first["flows"][0]["run"], "workflow"),
            (pk, "eliminated", 1, "Elimination"),
            (pk["sdk"], "refs", ["E2", "E9"], "cited public speech"),
            (pk["sdk"], "basis", "card", "evidence"),
            (pk["sdk"], "events", ["accepted", "aborted", "final"], "cited vote"),
            (pk["sdk"], "elapsed_ms", 0, "archived observations"),
        ):
            previous, obj[key] = obj[key], value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, message):
                verify(series)
            obj[key] = previous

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
