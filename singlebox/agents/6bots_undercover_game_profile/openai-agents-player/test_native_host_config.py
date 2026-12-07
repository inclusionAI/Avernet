"""Verify native configuration survives a Singlebox restart and keeps the original agent separate."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from configure_native_host import configure


class NativeHostConfigTest(unittest.TestCase):
    def test_prepare_then_verify_and_detect_profile_regeneration(self):
        with TemporaryDirectory() as tmp:
            profile = Path(tmp)
            original = profile / "agents" / "main" / "agent" / "settings.json"
            original.parent.mkdir(parents=True)
            original.write_text('{"compaction":{"reserveTokens":17000}}')
            cfg = profile / "openclaw.json"
            cfg.write_text(json.dumps({"agents": {"defaults": {"workspace": "keep", "compaction": {"mode": "safeguard"}},
                                                  "list": [{"id": "main"}]}, "channels": {"bcs": {"enabled": True}}}))
            source = Path(__file__).parent / "native-host" / "openclaw.json"
            configure(profile, source)
            data = cfg.read_bytes()
            configure(profile, source)
            self.assertEqual(cfg.read_bytes(), data)
            configure(profile, source, check=True)
            actual = json.loads(data)
            defaults = actual["agents"]["defaults"]
            self.assertEqual((defaults["workspace"], defaults["compaction"]["mode"]), ("keep", "safeguard"))
            self.assertTrue(actual["channels"]["bcs"]["enabled"])
            self.assertEqual(json.loads(original.read_text())["compaction"]["reserveTokens"], 17000)
            embedded = Path(actual["agents"]["list"][0]["agentDir"]) / "settings.json"
            self.assertEqual(json.loads(embedded.read_text())["compaction"], {"reserveTokens": 4096, "keepRecentTokens": 4096})
            actual["agents"]["list"][0].pop("agentDir")
            cfg.write_text(json.dumps(actual))
            with self.assertRaises(ValueError):
                configure(profile, source, check=True)
