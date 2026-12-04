"""The handoff receipt must belong to this SDK worker and this BCN run."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from evidence.check_join import INPUT, receipt


class HandoffReceiptTest(unittest.TestCase):
    def test_exact_session_assignee_and_sdk_attempt_are_required(self):
        sid, rid, bot = "group:test", "sm-test", "xiaoman"
        graph = {"definition": {"name": "Python 小满 BCN 产物联调"}, "run": {"run_id": rid, "session_id": sid, "status": "completed", "input": INPUT}}
        nodes = [{"node_id": name, "run_id": rid, "status": "completed", "delivery_request_id": f"delivery-{name}",
                  "assignee_bot_id": bot,
                  "artifact_text": text} for name, text in (("speak_4", "断电时放在身边。"), ("vote_4", "我投2号"))]
        events = [{"event": event, "session_id": sid, "node": node["node_id"],
                   "run_id": node["delivery_request_id"]} for node in nodes for event in ("accepted", "final")]
        with TemporaryDirectory() as tmp:
            log = Path(tmp) / "worker.log"
            log.write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
            check = lambda: receipt(sid, rid, bot, graph, nodes, log)
            self.assertEqual(check()["vote"], "我投2号")
            nodes[1]["artifact_text"] = "我弃权"
            self.assertEqual(check()["vote"], "我弃权")
            for obj, field, wrong in ((graph["run"], "session_id", "another:test"), (graph["run"], "input", {}),
                                      (graph["definition"], "name", "another exercise"), (nodes[0], "assignee_bot_id", "another"),
                                      (nodes[1], "run_id", "another run"), (nodes[1], "delivery_request_id", "retry"),
                                      (nodes[1], "status", "failed"), (nodes[1], "artifact_text", "我投4号"),
                                      (nodes[0], "artifact_text", "我的词是手电筒。")):
                with self.subTest(field=field):
                    prior, obj[field] = obj[field], wrong
                    with self.assertRaises(ValueError):
                        check()
                    obj[field] = prior
            events[-1]["event"] = "aborted"
            log.write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
            with self.assertRaises(ValueError):
                check()
