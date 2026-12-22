from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest

from tri_account.temp_token import TokenFetchError, fetch_temp_bot_token


class FakeClient:
    def __init__(self, rows):
        self.rows = rows
        self.args = None

    def query(self, arguments):
        self.args = arguments
        return self.rows


class TempTokenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_success_uses_full_bot_id_and_owner_binding(self):
        row = {
            "bot_uuid": "tmpbot",
            "session_token": "token",
            "env": "pre",
            "actor_kind": "bot",
            "created_by": "ownerC",
            "is_deleted": 0,
        }
        client = FakeClient([row])
        document = fetch_temp_bot_token("tmpbot:ownerC", "ownerC", "pre", client)
        self.assertEqual(document["bot_id"], "tmpbot:ownerC")
        self.assertEqual(document["owner_id"], "ownerC")
        self.assertEqual(document["environment"], "pre")
        self.assertEqual(document["session_token"], "token")
        self.assertIn("bot_uuid = 'tmpbot:ownerC'", client.args["where"])
        self.assertIn("env = 'pre'", client.args["where"])
        self.assertIn("created_by = 'ownerC'", client.args["where"])
        self.assertIn("created_by", client.args["select"])

    def test_owner_mismatch_is_rejected(self):
        row = {"bot_uuid": "tmpbot", "session_token": "token", "created_by": "other"}
        with self.assertRaisesRegex(TokenFetchError, "owned by the selected C account"):
            fetch_temp_bot_token("tmpbot", "ownerC", "pre", FakeClient([row]))

    def test_ambiguous_rows_are_rejected(self):
        rows = [{"created_by": "ownerC", "session_token": "token"},
                {"created_by": "ownerC", "session_token": "token"}]
        with self.assertRaisesRegex(TokenFetchError, "ambiguous"):
            fetch_temp_bot_token("tmpbot", "ownerC", "pre", FakeClient(rows))

    def test_missing_token_is_rejected(self):
        row = {"bot_uuid": "tmpbot", "session_token": "", "created_by": "ownerC"}
        with self.assertRaisesRegex(TokenFetchError, "session token"):
            fetch_temp_bot_token("tmpbot", "ownerC", "pre", FakeClient([row]))

    def test_bad_owner_suffix_is_rejected(self):
        with self.assertRaisesRegex(TokenFetchError, "owner does not match"):
            fetch_temp_bot_token("tmpbot:notowner", "ownerC", "pre", FakeClient([]))

    def test_temp_file_is_created_with_0600_and_json_payload(self):
        row = {
            "bot_uuid": "tmpbot",
            "session_token": "token",
            "env": "pre",
            "actor_kind": "bot",
            "created_by": "ownerC",
        }
        document = fetch_temp_bot_token("tmpbot", "ownerC", "pre", FakeClient([row]))
        output = self.root / "token.json"
        from tri_account import temp_token
        temp_token._write_json_file(document, output)
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        payload = json.loads(output.read_text())
        self.assertEqual(payload["bot_id"], "tmpbot")
        self.assertEqual(payload["session_token"], "token")


if __name__ == "__main__":
    unittest.main()
