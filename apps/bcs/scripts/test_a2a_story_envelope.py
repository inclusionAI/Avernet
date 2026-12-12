"""The A2A management story accepts both forms of the V1 response envelope."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "e2e-test"))
from a2a_story import A2aStory, Story


class A2aEnvelopeTests(unittest.TestCase):
    def read(self, status, envelope):
        with patch.object(Story, "request", return_value=envelope):
            story = A2aStory("http://localhost", "owner", None)
            return story.request("GET", "/api/v1/collaboration/a2a/agents", status=status)

    def test_success_and_error_with_optional_trace_id(self):
        for status, data in [(200, {"agent_id": "a"}), (401, {"error_code": "unauthenticated"})]:
            for extra in [{}, {"traceId": "sofa.trace-1"}, {"traceId": "4bf92f3577b34da6a3ce929d0e0e4736"}]:
                with self.subTest(status=status, extra=extra):
                    envelope = {"code": status * 100, "message": "result", "data": data, "request_id": "r", **extra}
                    expected = data if status == 200 else {"error": {"code": "unauthenticated", "request_id": "r"}}
                    self.assertEqual(self.read(status, envelope), expected)

    def test_rejects_invalid_envelopes(self):
        valid = {"code": 20000, "message": "OK", "data": {}, "request_id": "r"}
        for envelope in [
            {k: v for k, v in valid.items() if k != "message"},
            {**valid, "trace_id": "unexpected"},
            {**valid, "traceId": ""},
            {**valid, "traceId": 123},
            {**valid, "traceId": None},
        ]:
            with self.subTest(envelope=envelope), self.assertRaises(AssertionError):
                self.read(200, envelope)
