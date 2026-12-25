"""Synthetic inputs for the private-log checks, without a running gateway."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from validation.export import digest, verify_host


class HostEvidence(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log = Path(folder.name) / "gateway.log"
        self.trace = Path(folder.name) / "session.jsonl"
        self.log.write_text(
            "Connected to BCS, bot_uuid=manager\n"
            "Sent V3 chat final for run_id=a (source=test)\n"
            "Sent V3 chat final for run_id=b (source=test)\n",
            encoding="utf8",
        )
        self.messages = [{"role": "user", "content": [{"text": "* 会话ID: private-session"}]}]
        self.records = []
        self.action("deal", 1)
        for run, at, opening, submit, node in [
            ("a", 10, "open-round", "speeches-set", "collect"),
            ("b", 20, "open-vote", "votes-set", "tally"),
        ]:
            self.action(opening, at)
            self.action(submit, at + 5)
            self.records.append({
                "run": {"created_by": "manager", "run_id": run, "created_at": at + 1},
                "nodes": [{
                    "node_id": node, "run_id": run, "delivery_request_id": run,
                    "started_at": at + 4, "completed_at": at + 8,
                    "assignee_bot_id": "manager", "artifact_text": "private result",
                }],
            })
        self.action("close", 30)

    def action(self, name, start):
        call = {"type": "toolCall", "name": "referee_move", "id": str(start), "arguments": {"action": name}}
        self.messages.append({"role": "assistant", "content": [call], "timestamp": start})
        self.messages.append({
            "role": "toolResult", "toolCallId": call["id"], "toolName": call["name"],
            "details": {"action": name}, "timestamp": start + 2, "content": [{"text": "private result"}],
        })

    def verify(self, recovered=None):
        self.trace.write_text("\n".join(json.dumps({"message": m}) for m in self.messages), encoding="utf8")
        return verify_host(
            {"session_id": "private-session", "referee_uuid": "manager", "revealed_at": "done"},
            {"created_at": 0, "completed_at": 31}, self.records, self.log, self.trace, "random", recovered,
        )

    def test_only_public_fields_survive(self):
        self.assertEqual(self.verify(), {
            "deal": "random", "verifiedRuns": [digest("a"), digest("b")], "rejectedActions": [],
        })

    def test_wrong_session(self):
        self.messages[0]["content"][0]["text"] += "-another"
        with self.assertRaisesRegex(ValueError, "Incomplete host trace"):
            self.verify()

    def test_missing_delivery(self):
        self.records[1]["nodes"][0]["delivery_request_id"] = "missing"
        with self.assertRaisesRegex(ValueError, "Missing host final"):
            self.verify()

    def test_changed_result(self):
        self.records[0]["nodes"][0]["artifact_text"] = "different"
        with self.assertRaisesRegex(ValueError, "Host settlement mismatch"):
            self.verify()

    def test_reused_delivery(self):
        self.records[1]["nodes"][0]["delivery_request_id"] = "a"
        with self.assertRaisesRegex(ValueError, "Missing host final"):
            self.verify()

    def test_duplicate_call(self):
        self.messages.insert(2, self.messages[1])
        with self.assertRaisesRegex(ValueError, "Duplicate host tool call"):
            self.verify()

    def test_early_open(self):
        self.records[1]["run"]["created_at"] = 16
        with self.assertRaisesRegex(ValueError, "Run outside host call"):
            self.verify()

    def test_rejected_close_does_not_count(self):
        self.messages[-1]["content"][0]["text"] = "REJECTED"
        with self.assertRaisesRegex(ValueError, "Incomplete host trace"):
            self.verify()

    def test_late_tally_requires_explicit_recovery(self):
        tally = self.records[1]["nodes"][0]
        tally.update(artifact_text="NO_REPLY", completed_at=24)
        with self.assertRaisesRegex(ValueError, "Host settlement mismatch"):
            self.verify()
        evidence = self.verify("b")
        self.assertEqual(evidence["verifiedRuns"], [digest("a")])
        self.assertEqual(evidence["recoveredTallies"], [digest("b")])

    def test_regular_tally_cannot_be_marked_as_recovered(self):
        with self.assertRaisesRegex(ValueError, "Unexpected tally recovery"):
            self.verify("b")
