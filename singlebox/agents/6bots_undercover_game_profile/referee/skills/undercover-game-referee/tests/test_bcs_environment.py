from __future__ import annotations

import importlib.util
import os
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).parents[1] / "scripts" / "undercover.py"
spec = importlib.util.spec_from_file_location("undercover_bcs_env", SCRIPT)
assert spec and spec.loader
uc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(uc)


class BcsEnvironmentTest(unittest.TestCase):
    def test_environment_precedence_and_preserved_credentials(self):
        for supplied, expected in [({}, "/test-home/.openclaw"),
                                   ({"OPENCLAW_DATA_DIR": "/runtime"}, "/runtime"),
                                   ({"BOT_DATA_DIR": "/bot", "OPENCLAW_DATA_DIR": "/other"}, "/bot")]:
            with self.subTest(supplied=supplied), patch.dict(os.environ, supplied | {"BCN_BOT_TOKEN": "synthetic"}, clear=True), patch.object(Path, "home", return_value=Path("/test-home")):
                env = uc._bcs_env()
                self.assertEqual(env["BOT_DATA_DIR"], expected)
                self.assertEqual(env["BCN_BOT_TOKEN"], "synthetic")
                self.assertEqual(dict(os.environ), supplied | {"BCN_BOT_TOKEN": "synthetic"})

if __name__ == "__main__":
    unittest.main()
