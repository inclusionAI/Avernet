"""Consistency checks on recorded observations, without a running BCS or SDK."""
from collections import Counter
import json
from pathlib import Path
import unittest

setup, *rows = map(json.loads, (Path(__file__).parent / "evidence/recovery.jsonl").read_text(encoding="utf-8").splitlines())
answers = {"A": "平日出门我会把它放进包里。", "B": "我会在出发前检查一遍。", "C": "我的那件平常放在门边。"}
answers["D"] = answers["C"]


def cases(kind):
    return [r for r in rows if r["case"] == kind]


def answer(row):
    return "我投2号" if row["kind"] == "vote" else "这是接手后的新回答。"


class Recovery(unittest.TestCase):
    def test_coverage(self):
        self.assertEqual(Counter(r["case"] for r in rows), {"503": 10, "reset": 10, "kill": 10,
                                                           "cut": 10, "tables": 25, "pair": 4})
        nodes = [n for r in rows for v in r.values() for n in (v if isinstance(v, list) else [v])
                 if isinstance(n, dict) and "run" in n]
        self.assertEqual(len(nodes), 105)
        self.assertEqual(len({n["run"] for n in nodes}), 105)
        seats = {n["desk"]: n["seat"] for n in nodes}
        self.assertTrue(seats["A"] == seats["C"] != seats["B"] == seats["D"])
        for n in nodes:
            self.assertEqual((n["seat"], n["attempt"]), (seats[n["desk"]], 0))
            self.assertEqual(n["graph"], n["node"])
            self.assertEqual(n["graph"], "completed" if n["reply"] else "failed")
        for kind in ("503", "reset", "kill", "cut"):
            self.assertEqual([r["kind"] for r in cases(kind)], ["speak", "vote"] * 5)

    def test_model_retry(self):
        for r in cases("503") + cases("reset"):
            self.assertEqual(r["requests"], [r["case"], "forward"])
            self.assertTrue(r["same_body"] and r["same_process"])
            self.assertTrue(0 < r["retry_ms"] <= r["completed_ms"] < setup["timeout_ms"])
            self.assertEqual(r["sdk_events"].count("final"), 1)
            self.assertEqual(r["original"]["reply"], answer(r))

    def test_replacement(self):
        for r in cases("kill") + cases("cut"):
            self.assertTrue(r["sdk_accepted"] and r["model_inflight"] and r["stable_reread"])
            self.assertEqual(r["status_before"], "running")
            self.assertIsNone(r["old"]["reply"])
            self.assertEqual(r["probe"]["reply"], answer(r))
            self.assertEqual(r["probe"]["seat"], r["old"]["seat"])
            self.assertNotEqual(r["probe"]["session"], r["old"]["session"])
            self.assertTrue(0 < r["active_ms"] <= r["completed_ms"] <= setup["max_ms"])
            if r["case"] == "kill":
                self.assertEqual((r["signal"], r["launcher_exit"], r["same_peers"]), ("SIGKILL", 1, 5))
                self.assertTrue(r["new_gateway"] and r["same_identity"] and r["same_model"] and r["all_active"])
                self.assertEqual(r["old_sdk_events"], ["accepted"])
            else:
                self.assertTrue(r["same_process"] and r["original_table_online"])
                self.assertEqual(r["connection_events"], ["reconnect", "connected"])
                self.assertEqual(r["old_sdk_events"], ["accepted", "interrupted"])
                self.assertEqual(r["probe_sdk_events"].count("final"), 1)

    def test_shared_identity(self):
        groups = setup["groups"]
        self.assertTrue(groups["single_allows"] and groups["shared_refused_during"] and groups["shared_refused_after"])
        self.assertTrue(groups["restored"] and groups["reread"] and groups["same_label"] and groups["groups_disjoint"])
        self.assertEqual([x[1:] for x in groups["overlap"]], [["A", True], ["C", True]] * 3)
        self.assertEqual(len({r["result"]["session"] for r in cases("tables")}), 25)
        for r in cases("tables"):
            desk = r["result"]["desk"]
            route = "sdk2" if desk == "B" else "openclaw" if r["phase"] in ("before", "after") else "sdk1"
            self.assertEqual((r["route"], r["result"]["reply"], r["other_sdk"]), (route, answers[desk], []))
            self.assertEqual(r["events"], [] if route == "openclaw" else ["accepted", "final"])

    def test_shared_disconnect(self):
        for r in cases("pair"):
            self.assertEqual(r["events"], ["reconnect", "connected"])
            self.assertTrue(r["same_process"] and r["online"] and r["blocked"] == 2)
            self.assertTrue(0 < r["connected_ms"] <= r["control_ms"] < r["old_closed_ms"]
                            <= r["completed_ms"] <= setup["max_ms"])
            self.assertEqual(r["control"]["reply"], answers["A"])
            for desk, old, new in zip("BD", r["old"], r["new"], strict=True):
                self.assertEqual((old["desk"], old["reply"], old["events"]), (desk, None, ["accepted", "interrupted"]))
                self.assertEqual((new["desk"], new["reply"], new["events"]), (desk, answers[desk], ["accepted", "final"]))
                self.assertEqual(old["session"], new["session"])
