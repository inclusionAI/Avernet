"""Exercise actual tri-account argv construction against the existing CLI."""
import unittest
from pathlib import Path
from unittest.mock import patch

from bcs_e2e.cli import build_cli_parser
from tri_account.bindings import Blocked
from tri_account.catalog import KIT_SPECS
from tri_account.execute import arguments


class CatalogTests(unittest.TestCase):
    @patch('tri_account.execute.digest', return_value='0' * 64)
    def test_catalog(self, _digest):
        parser = build_cli_parser()
        self.assertEqual(len(KIT_SPECS), 70)
        self.assertEqual(sum(spec.receiver for spec in KIT_SPECS.values()), 1)
        for kit, spec in KIT_SPECS.items():
            with self.subTest(kit=kit):
                self.assertRegex(kit, '^kit-[a-z0-9-]+$')
                for name in filter(None, (spec.profile, spec.templates, spec.station)):
                    self.assertRegex(name, r'^profile[a-z0-9-]*\.json$')
                params = (spec, Path('profiles') / kit, Path('runs') / kit, 'tri-run')
                if spec.receiver:
                    with self.assertRaises(Blocked):
                        arguments(*params)
                    continue
                args = parser.parse_args(arguments(*params))
                self.assertEqual(args.run_id, args.confirm_run_id)
                self.assertTrue(args.allow_write)
