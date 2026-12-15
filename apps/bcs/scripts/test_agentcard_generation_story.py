"""Unit coverage for the AgentCard generation story's fixture and protocol helpers."""
from pathlib import Path
import unittest

sys_path = Path(__file__).resolve().parent / "e2e-test"
__import__("sys").path.insert(0, str(sys_path))
import agentcard_generation_story as story  # noqa: E402


class AgentCardStoryHelpersTest(unittest.TestCase):
    def test_template_fixture_is_the_full_public_contract(self):
        card = story.expected_template_card("tenant:39464", "Bot", "", "http://127.0.0.1:9/a2a/prod/rpc")
        self.assertEqual(card["description"], "")
        self.assertEqual(card["version"], "1.0.0")
        self.assertEqual(card["supportedInterfaces"][0], {
            "url": "http://127.0.0.1:9/a2a/prod/rpc",
            "protocolBinding": "JSONRPC",
            "protocolVersion": "1.0",
            "tenant": "tenant:39464",
        })
        self.assertEqual(card["capabilities"], {"streaming": True})
        self.assertEqual(card["defaultInputModes"], ["text/plain"])
        self.assertEqual(card["defaultOutputModes"], ["text/plain"])
        self.assertEqual(card["skills"], [])

    def test_explicit_inline_source_is_not_template_like(self):
        card = story.explicit_source_card("Explicit Bot", "http://127.0.0.1:9/a2a/inline")
        self.assertEqual(card["name"], "Explicit Bot")
        self.assertEqual(card["version"], "2.0.0")
        self.assertEqual(card["capabilities"], {"streaming": False})
        self.assertEqual(card["supportedInterfaces"][0]["protocolBinding"], "HTTP+JSON")

    def test_backfill_body_preserves_order_and_accepts_1000(self):
        ids = [str(index) for index in range(story.BACKFILL_LIMIT)]
        self.assertEqual(story.backfill_body(ids), {"bot_ids": ids})

    def test_backfill_body_rejects_1001_and_invalid_items_before_calling_bcs(self):
        with self.assertRaisesRegex(ValueError, "at most 1000"):
            story.backfill_body(["bot"] * (story.BACKFILL_LIMIT + 1))
        for invalid in ([], 1, [" id "], [""], ["bad\rn"], [42, "bot"]):
            with self.assertRaises(ValueError):
                story.backfill_body(invalid)

    def test_endpoint_hit_copy_filters_only_http_start_lines(self):
        import os, tempfile
        with tempfile.TemporaryDirectory(prefix="bcs-story-log-") as directory:
            source = Path(directory) / "server.log"
            target = Path(directory) / "coverage.log"
            source.write_text(
                "bcs_http_access: http.request.started route=/x method=POST\n"
                "normal log line with a token placeholder\n"
                "[→BCS] GET /providers/example\n",
                encoding="utf-8")
            old = os.environ.get("BCS_LOG")
            os.environ["BCS_LOG"] = str(target)
            try:
                story.copy_endpoint_hits(source)
            finally:
                if old is None:
                    os.environ.pop("BCS_LOG", None)
                else:
                    os.environ["BCS_LOG"] = old
            assert target.read_text(encoding="utf-8") == (
                    "bcs_http_access: http.request.started route=/x method=POST\n"
                    "[→BCS] GET /providers/example\n")

    def test_envelope_helpers_read_success_and_protocol_errors(self):
        self.assertEqual(story.envelope_data({"data": {"total": 2}}), {"total": 2})
        self.assertEqual(story.envelope_error_code({"data": {"error_code": "invalid_request"}}), "invalid_request")


if __name__ == "__main__":
    unittest.main()
