"""Unit coverage for the AgentCard generation story's fixture and protocol helpers."""
from pathlib import Path
import unittest

sys_path = Path(__file__).resolve().parent / "e2e-test"
__import__("sys").path.insert(0, str(sys_path))
import agentcard_generation_story as story  # noqa: E402


class AgentCardStoryHelpersTest(unittest.TestCase):
    def test_backfill_path_is_a_provider_bot_action(self):
        self.assertEqual(story.BACKFILL_PATH.format(provider_id="provider-a"),
            "/providers/provider-a/bots:backfill")

    def test_template_fixture_is_the_full_public_contract(self):
        card = story.expected_template_card("tenant:39464", "Bot", "", "http://127.0.0.1:8/a2a/agents/{bot_id}", "http://127.0.0.1:9/a2a/rpc")
        self.assertEqual(card["description"], "")
        self.assertEqual(card["version"], "1.0.0")
        self.assertEqual(card["supportedInterfaces"], [{
            "url": "http://127.0.0.1:8/a2a/agents/tenant%3A39464",
            "protocolBinding": "JSONRPC",
            "protocolVersion": "1.0",
        }, {
            "url": "http://127.0.0.1:9/a2a/rpc",
            "protocolBinding": "JSONRPC",
            "protocolVersion": "1.0",
            "tenant": "tenant:39464",
        }])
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

    def test_offline_legacy_fixture_changes_only_canonical_affiliation(self):
        import sqlite3
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "fixture.db"
            with sqlite3.connect(database) as connection:
                connection.execute("CREATE TABLE bcs_bots (bot_uuid TEXT, env TEXT, provider_id TEXT, "
                    "provider_bot_ref TEXT, connection_mode TEXT, name TEXT, bot_info TEXT, "
                    "agent_card_url TEXT, catalog_labels TEXT, visibility TEXT, status TEXT, "
                    "user_visibility TEXT)")
                connection.execute("CREATE TABLE bcs_provider_bot_bindings (bot_uuid TEXT, env TEXT, "
                    "provider_id TEXT, provider_bot_ref TEXT, disabled INTEGER)")
                for bot in ["null", "empty"]:
                    connection.execute("INSERT INTO bcs_bots VALUES (?, 'local', 'provider', ?, "
                        "'gateway', 'Legacy', '{}', NULL, '{}', 'private', 'hidden', 'protected')",
                        (bot, bot))
                    connection.execute("INSERT INTO bcs_provider_bot_bindings VALUES (?, 'local', "
                        "'provider', ?, 0)", (bot, bot))
            before = {bot: story.legacy_affiliation_snapshot(database, bot) for bot in ["null", "empty"]}
            after = story.prepare_legacy_affiliations(database, [("null", None), ("empty", "")])
            for bot, blank in [("null", None), ("empty", "")]:
                self.assertEqual(before[bot]["binding"], after[bot]["binding"])
                expected = before[bot]["profile"].copy()
                expected.update(provider_id=blank, provider_bot_ref=blank, connection_mode=None)
                self.assertEqual(expected, after[bot]["profile"])

    def test_envelope_helpers_read_success_and_protocol_errors(self):
        self.assertEqual(story.envelope_data({"data": {"total": 2}}), {"total": 2})
        self.assertEqual(story.envelope_error_code({"data": {"error_code": "invalid_request"}}), "invalid_request")


if __name__ == "__main__":
    unittest.main()
