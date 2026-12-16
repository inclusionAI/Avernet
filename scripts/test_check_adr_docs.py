"""Regression tests for the Backend/BaaS ADR structure gate."""

import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

VALID = """# ADR-0001: A durable decision

## Status

accepted

## Date

2026-12-12

## Applies to

all

## Context

The context that makes the decision necessary.

## Decision

The decision and its consequences.

## Consequences

**Positive:** the reason to accept it.

**Negative:** the cost that comes with it.

**Risks:** what can still go wrong.

## Evidence

- community: `src/secbaas/community/`
"""


class CheckAdrDocsTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "scripts").mkdir()
        shutil.copy(
            Path(__file__).with_name("check_adr_docs.py"), self.root / "scripts"
        )

    def write(self, filename, content):
        path = self.root / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def run_gate(self):
        return subprocess.run(
            [sys.executable, "-I", "scripts/check_adr_docs.py"],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_valid_adr_passes(self):
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Checked 1 ADRs", result.stdout)

    def test_missing_section_fails(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace("## Evidence\n\n- community: `src/secbaas/community/`\n", ""),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("expected exactly one ## Evidence section, found 0", result.stderr)

    def test_out_of_order_sections_fail(self):
        swapped = VALID.replace(
            "## Context\n\nThe context that makes the decision necessary.\n\n"
            "## Decision\n\nThe decision and its consequences.\n",
            "## Decision\n\nThe decision and its consequences.\n\n"
            "## Context\n\nThe context that makes the decision necessary.\n",
        )
        self.write("apps/baas/docs/adr/0001-durable-decision.md", swapped)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("sections must be", result.stderr)

    def test_title_number_must_match_filename(self):
        self.write(
            "apps/baas/docs/adr/0002-durable-decision.md",
            VALID.replace("ADR-0001", "ADR-0003"),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("heading says ADR-0003", result.stderr)

    def test_unknown_status_fails(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace("\naccepted\n", "\ndone\n"),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("status 'done'", result.stderr)

    def test_invalid_date_fails(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace("2026-12-12", "2026-13-40"),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("is not a real calendar date", result.stderr)

    def test_unknown_applies_to_fails(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace("\nall\n", "\nboth\n"),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("applies-to 'both'", result.stderr)

    def test_missing_risks_fails(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace("**Risks:** what can still go wrong.\n", ""),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing **Risks:**", result.stderr)

    def test_overlong_adr_fails(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "\n" + "filler\n" * 130,
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("line limit", result.stderr)

    def test_non_kebab_filename_fails(self):
        self.write("apps/baas/docs/adr/1_Short.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("filename must be NNNN-kebab-title.md", result.stderr)

    def test_readme_is_not_an_adr(self):
        self.write("apps/baas/docs/adr/README.md", "# Index\n")
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_heading_inside_fence_does_not_count(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "## Evidence\n",
                "```markdown\n## Evidence\n```\n",
            ),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("expected exactly one ## Evidence", result.stderr)

    def test_subheading_inside_section_is_allowed(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace("accepted\n", "accepted\n\n### Lifecycle\n"),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_extra_section_is_allowed_after_required_sections(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "\n## Alternatives\n\nA rejected option.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_compact_date_fails(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace("2026-12-12", "20261212"),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("is not YYYY-MM-DD", result.stderr)

    def test_consequence_markers_inside_fence_do_not_count(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "**Positive:** the reason to accept it.",
                "```\n**Positive:** the reason to accept it.\n```",
            ),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing **Positive:**", result.stderr)

    def test_superseded_status_and_enterprise_scope_pass(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace("\naccepted\n", "\nsuperseded by ADR-0002\n").replace(
                "\nall\n", "\nenterprise\n"
            ),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_backend_adr_is_checked(self):
        self.write("apps/backend/docs/adr/0001-backend-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Checked 1 ADRs", result.stdout)

    def test_next_number_is_reported(self):
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("baas next 0002", result.stdout)


if __name__ == "__main__":
    unittest.main()
