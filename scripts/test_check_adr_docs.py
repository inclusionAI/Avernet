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

VALID_README = """# BaaS Architecture Decision Records

| Number | Title | Status | Applies to | Summary |
| ------ | ----- | ------ | ---------- | ------- |
| [0001](0001-durable-decision.md) | A durable decision | accepted | all | Short summary |

## Writing the next ADR

1. Next number: **0002**. Use the template.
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

    def write_index(
        self,
        app="baas",
        filename="0001-durable-decision.md",
        title="A durable decision",
        status="accepted",
        applies="all",
        next_number="0002",
    ):
        readme = (
            "# Architecture Decision Records\n\n"
            "| Number | Title | Status | Applies to | Summary |\n"
            "| ------ | ----- | ------ | ---------- | ------- |\n"
            f"| [{filename[:4]}]({filename}) | {title} | {status} "
            f"| {applies} | Short summary |\n\n"
            "## Writing the next ADR\n\n"
            f"1. Next number: **{next_number}**. Use the template.\n"
        )
        self.write(f"apps/{app}/docs/adr/README.md", readme)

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
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Checked 1 app ADRs", result.stdout)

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

    def test_readme_is_not_validated_as_an_adr(self):
        self.write("apps/baas/docs/adr/README.md", VALID_README)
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
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_extra_section_is_allowed_after_required_sections(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "\n## Alternatives\n\nA rejected option.\n",
        )
        self.write_index()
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
        self.write_index(status="superseded by ADR-0002", applies="enterprise")
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_backend_adr_is_checked(self):
        self.write("apps/backend/docs/adr/0001-backend-decision.md", VALID)
        self.write_index(
            app="backend",
            filename="0001-backend-decision.md",
            title="A durable decision",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Checked 1 app ADRs", result.stdout)

    def test_next_number_is_reported(self):
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("baas next 0002", result.stdout)

    def test_readme_index_and_next_number_pass(self):
        self.write("apps/baas/docs/adr/README.md", VALID_README)
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_stale_readme_next_number_fails(self):
        self.write(
            "apps/baas/docs/adr/README.md",
            VALID_README.replace("**0002**", "**0003**"),
        )
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("next number is 0003, expected 0002", result.stderr)

    def test_readme_missing_index_row_fails(self):
        readme = VALID_README.replace(
            "| [0001](0001-durable-decision.md) | A durable decision | accepted "
            "| all | Short summary |\n",
            "",
        )
        self.write("apps/baas/docs/adr/README.md", readme)
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "missing index row for 0001-durable-decision.md", result.stderr
        )

    def test_readme_row_number_mismatch_fails(self):
        readme = VALID_README.replace(
            "[0001](0001-durable-decision.md)",
            "[0002](0001-durable-decision.md)",
        )
        self.write("apps/baas/docs/adr/README.md", readme)
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "row number 0002 does not match filename 0001-durable-decision.md",
            result.stderr,
        )

    def test_readme_status_mismatch_fails(self):
        self.write("apps/baas/docs/adr/README.md", VALID_README)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace("\naccepted\n", "\nproposed\n"),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "status 'accepted' does not match ADR status 'proposed'",
            result.stderr,
        )

    def test_readme_applies_to_mismatch_fails(self):
        readme = VALID_README.replace(
            "| accepted | all |", "| accepted | community |"
        )
        self.write("apps/baas/docs/adr/README.md", readme)
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "applies-to 'community' does not match ADR applies-to 'all'",
            result.stderr,
        )

    def test_readme_broken_link_fails(self):
        self.write(
            "apps/baas/docs/adr/README.md",
            VALID_README + "\nSee [Missing](missing.md).\n",
        )
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing relative link: missing.md", result.stderr)

    def test_readme_undocumented_duplicate_number_fails(self):
        readme = VALID_README.replace(
            "| [0001](0001-durable-decision.md) | A durable decision | accepted "
            "| all | Short summary |\n",
            "| [0001](0001-durable-decision.md) | A durable decision | accepted "
            "| all | Short summary |\n"
            "| [0001](0001-other-decision.md) | Another decision | accepted "
            "| all | Other summary |\n",
        )
        self.write("apps/baas/docs/adr/README.md", readme)
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        self.write(
            "apps/baas/docs/adr/0001-other-decision.md",
            VALID.replace("# ADR-0001: A durable decision", "# ADR-0001: Another decision"),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("duplicate ADR numbers need a Number collision note", result.stderr)

    def test_readme_documented_duplicate_number_passes(self):
        readme = VALID_README.replace(
            "| [0001](0001-durable-decision.md) | A durable decision | accepted "
            "| all | Short summary |\n",
            "| [0001](0001-durable-decision.md) | A durable decision | accepted "
            "| all | Short summary |\n"
            "| [0001](0001-other-decision.md) | Another decision | accepted "
            "| all | Other summary |\n",
        )
        readme += (
            "\n**Number collision:** `0001-durable-decision.md` and "
            "`0001-other-decision.md` intentionally share 0001.\n"
        )
        self.write("apps/baas/docs/adr/README.md", readme)
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        self.write(
            "apps/baas/docs/adr/0001-other-decision.md",
            VALID.replace("# ADR-0001: A durable decision", "# ADR-0001: Another decision"),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_missing_readme_fails_when_adr_exists(self):
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing ADR README index", result.stderr)

    def test_readme_missing_index_table_fails(self):
        self.write("apps/baas/docs/adr/README.md", "# Index\n")
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing index table with columns", result.stderr)

    def test_readme_malformed_separator_fails(self):
        self.write(
            "apps/baas/docs/adr/README.md",
            VALID_README.replace(
                "| ------ | ----- | ------ | ---------- | ------- |",
                "| -- | -- | -- | -- | -- |",
            ),
        )
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("index table is missing its separator row", result.stderr)

    def test_readme_table_inside_fence_does_not_count(self):
        self.write(
            "apps/baas/docs/adr/README.md",
            VALID_README.replace(
                "| Number | Title | Status | Applies to | Summary |\n"
                "| ------ | ----- | ------ | ---------- | ------- |\n"
                "| [0001](0001-durable-decision.md) | A durable decision | accepted "
                "| all | Short summary |\n",
                "```markdown\n"
                "| Number | Title | Status | Applies to | Summary |\n"
                "| ------ | ----- | ------ | ---------- | ------- |\n"
                "| [0001](0001-durable-decision.md) | A durable decision | accepted "
                "| all | Short summary |\n"
                "```\n",
            ),
        )
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing index table with columns", result.stderr)

    def test_readme_duplicate_index_row_fails(self):
        row = (
            "| [0001](0001-durable-decision.md) | A durable decision | accepted "
            "| all | Short summary |\n"
        )
        self.write(
            "apps/baas/docs/adr/README.md",
            VALID_README.replace(row, row + row),
        )
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("duplicate index row for 0001-durable-decision.md", result.stderr)

    def test_readme_wrong_column_count_fails(self):
        readme = VALID_README.replace(
            "| [0001](0001-durable-decision.md) | A durable decision | accepted "
            "| all | Short summary |",
            "| [0001](0001-durable-decision.md) | A durable decision | accepted | all |",
        )
        self.write("apps/baas/docs/adr/README.md", readme)
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("index row must have 5 columns", result.stderr)

    def test_readme_missing_next_number_claim_fails(self):
        readme = VALID_README.replace(
            "1. Next number: **0002**. Use the template.\n", ""
        )
        self.write("apps/baas/docs/adr/README.md", readme)
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("README must state Next number: 0002", result.stderr)

    def test_readme_external_index_target_fails(self):
        readme = VALID_README.replace(
            "[0001](0001-durable-decision.md)",
            "[0001](https://example.com/0001-durable-decision.md)",
        )
        self.write("apps/baas/docs/adr/README.md", readme)
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("index row must link a local ADR file", result.stderr)

    def test_readme_index_target_escaping_directory_fails(self):
        readme = VALID_README.replace(
            "[0001](0001-durable-decision.md)",
            "[0001](../0001-durable-decision.md)",
        )
        self.write("apps/baas/docs/adr/README.md", readme)
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("index row link escapes the ADR directory", result.stderr)

    def test_readme_superseded_link_match_passes(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "\naccepted\n",
                "\nsuperseded by [ADR-0002](0002-next.md)\n",
            ),
        )
        self.write(
            "apps/baas/docs/adr/0002-next.md",
            VALID.replace("# ADR-0001: A durable decision", "# ADR-0002: Next decision"),
        )
        self.write_index(status="superseded by [ADR-0002](0002-next.md)", next_number="0003")
        readme = self.root / "apps/baas/docs/adr/README.md"
        text = readme.read_text(encoding="utf-8")
        text = text.replace(
            "| ------ | ----- | ------ | ---------- | ------- |\n",
            "| ------ | ----- | ------ | ---------- | ------- |\n"
            "| [0002](0002-next.md) | Next decision | accepted | all | Other |\n",
        )
        readme.write_text(text, encoding="utf-8")
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_readme_superseded_link_mismatch_fails(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "\naccepted\n",
                "\nsuperseded by [ADR-0002](0002-next.md)\n",
            ),
        )
        self.write_index(status="superseded by [ADR-0003](0003-other.md)")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "superseded link in README does not match ADR status link",
            result.stderr,
        )

    def test_readme_links_in_fences_and_inline_code_are_ignored(self):
        self.write(
            "apps/baas/docs/adr/README.md",
            VALID_README
            + "\n```\n[missing](missing-fenced.md)\n```\n"
            + "`[missing](missing-inline.md)`\n"
            + "<!-- [missing](missing-commented.md) -->\n",
        )
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_readme_external_and_anchor_links_are_ignored(self):
        self.write(
            "apps/baas/docs/adr/README.md",
            VALID_README
            + "\n[external](https://example.com/x.md) "
            + "[anchor](#writing-the-next-adr) "
            + "[angle](<0001-durable-decision.md>)\n",
        )
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_readme_collision_note_must_name_every_duplicate(self):
        readme = VALID_README.replace(
            "| [0001](0001-durable-decision.md) | A durable decision | accepted "
            "| all | Short summary |\n",
            "| [0001](0001-durable-decision.md) | A durable decision | accepted "
            "| all | Short summary |\n"
            "| [0001](0001-other-decision.md) | Another decision | accepted "
            "| all | Other summary |\n",
        )
        readme += (
            "\n**Number collision:** `0001-durable-decision.md` is one of two.\n"
        )
        self.write("apps/baas/docs/adr/README.md", readme)
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        self.write(
            "apps/baas/docs/adr/0001-other-decision.md",
            VALID.replace(
                "# ADR-0001: A durable decision",
                "# ADR-0001: Another decision",
            ),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Number collision note does not mention 0001-other-decision.md",
            result.stderr,
        )


    def test_fenced_and_inline_next_number_examples_are_ignored(self):
        self.write(
            "apps/baas/docs/adr/README.md",
            VALID_README
            + "\n```\nNext number: 0001\n```\n"
            + "Example: `Next number: 0001`.\n",
        )
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_collision_note_in_fence_does_not_satisfy_check(self):
        row = (
            "| [0001](0001-durable-decision.md) | A durable decision | accepted "
            "| all | Short summary |\n"
        )
        readme = VALID_README.replace(
            row,
            row
            + "| [0001](0001-other-decision.md) | Another decision | accepted "
            "| all | Other summary |\n",
        )
        readme += (
            "\n```\n**Number collision:** `0001-durable-decision.md` and "
            "`0001-other-decision.md`\n```\n"
        )
        self.write("apps/baas/docs/adr/README.md", readme)
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        self.write(
            "apps/baas/docs/adr/0001-other-decision.md",
            VALID.replace(
                "# ADR-0001: A durable decision",
                "# ADR-0001: Another decision",
            ),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("duplicate ADR numbers need a Number collision note", result.stderr)

    def test_collision_phrase_before_table_does_not_capture_rows(self):
        row = (
            "| [0001](0001-durable-decision.md) | A durable decision | accepted "
            "| all | Short summary |\n"
        )
        readme = VALID_README.replace(
            row,
            row
            + "| [0001](0001-other-decision.md) | Another decision | accepted "
            "| all | Other summary |\n",
        )
        readme = readme.replace(
            "# BaaS Architecture Decision Records\n",
            "# BaaS Architecture Decision Records\n\n"
            "Note: this file records a number collision somewhere.\n",
        )
        self.write("apps/baas/docs/adr/README.md", readme)
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        self.write(
            "apps/baas/docs/adr/0001-other-decision.md",
            VALID.replace(
                "# ADR-0001: A durable decision",
                "# ADR-0001: Another decision",
            ),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Number collision note does not mention 0001-durable-decision.md",
            result.stderr,
        )

    def test_collision_note_allows_path_qualified_filenames(self):
        row = (
            "| [0001](0001-durable-decision.md) | A durable decision | accepted "
            "| all | Short summary |\n"
        )
        readme = VALID_README.replace(
            row,
            row
            + "| [0001](0001-other-decision.md) | Another decision | accepted "
            "| all | Other summary |\n",
        )
        readme += (
            "\n**Number collision:** "
            "`apps/baas/docs/adr/0001-durable-decision.md` and "
            "`apps/baas/docs/adr/0001-other-decision.md` share 0001.\n"
        )
        self.write("apps/baas/docs/adr/README.md", readme)
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        self.write(
            "apps/baas/docs/adr/0001-other-decision.md",
            VALID.replace(
                "# ADR-0001: A durable decision",
                "# ADR-0001: Another decision",
            ),
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_readme_trailing_status_text_fails(self):
        self.write(
            "apps/baas/docs/adr/README.md",
            VALID_README.replace("| accepted |", "| accepted (stale) |"),
        )
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "status 'accepted (stale)' does not match ADR status 'accepted'",
            result.stderr,
        )

    def test_readme_non_link_superseded_target_mismatch_fails(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "\naccepted\n",
                "\nsuperseded by ADR-0017\n",
            ),
        )
        self.write_index(status="superseded by ADR-0099")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "status 'superseded by ADR-0099' does not match ADR status "
            "'superseded by ADR-0017'",
            result.stderr,
        )

    def test_readme_row_pointing_to_missing_adr_fails(self):
        self.write(
            "apps/baas/docs/adr/README.md",
            VALID_README.replace(
                "[0001](0001-durable-decision.md)",
                "[0001](0001-missing.md)",
            ),
        )
        self.write("apps/baas/docs/adr/0001-durable-decision.md", VALID)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("links missing ADR file: 0001-missing.md", result.stderr)

    def test_adr_directory_without_readme_fails(self):
        (self.root / "apps/baas/docs/adr").mkdir(parents=True)
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/baas/docs/adr/README.md: missing ADR README index",
            result.stderr,
        )

    def test_unlinked_root_adr_fails(self):
        self.write("docs/adr/0026-root-decision.md", "# Root decision\n")
        self.write("docs/adr/README.md", "# Architecture decisions\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "docs/adr/0026-root-decision.md: root ADR is not linked from "
            "docs/adr/README.md",
            result.stderr,
        )

    def test_root_adr_directory_without_readme_fails(self):
        self.write("docs/adr/0026-root-decision.md", "# Root decision\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "docs/adr/README.md: missing ADR README index",
            result.stderr,
        )

    def test_fenced_or_inline_root_adr_link_does_not_count(self):
        self.write("docs/adr/0026-root-decision.md", "# Root decision\n")
        self.write(
            "docs/adr/README.md",
            "# Architecture decisions\n\n"
            "```md\n"
            "- [Root decision](0026-root-decision.md)\n"
            "```\n"
            "`[Root decision](0026-root-decision.md)`\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "docs/adr/0026-root-decision.md: root ADR is not linked from "
            "docs/adr/README.md",
            result.stderr,
        )

    def test_root_adr_linked_from_root_readme_passes(self):
        self.write("docs/adr/0026-root-decision.md", "# Root decision\n")
        self.write(
            "docs/adr/README.md",
            "# Architecture decisions\n\n"
            "- [Root decision](0026-root-decision.md)\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_root_adr_linked_only_from_app_readme_fails(self):
        self.write("docs/adr/0026-root-decision.md", "# Root decision\n")
        self.write("docs/adr/README.md", "# Architecture decisions\n")
        self.write(
            "apps/backend/docs/adr/README.md",
            "# Backend decisions\n\n"
            "- [Root decision](../../../../docs/adr/0026-root-decision.md)\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "docs/adr/0026-root-decision.md: root ADR is not linked from "
            "docs/adr/README.md",
            result.stderr,
        )

    def test_prose_and_commented_root_adr_links_do_not_count(self):
        self.write("docs/adr/0026-root-decision.md", "# Root decision\n")
        self.write(
            "docs/adr/README.md",
            "# Architecture decisions\n\n"
            "See [Root decision](0026-root-decision.md) for context.\n\n"
            "<!--\n"
            "- [Root decision](0026-root-decision.md)\n"
            "-->\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "docs/adr/0026-root-decision.md: root ADR is not linked from "
            "docs/adr/README.md",
            result.stderr,
        )

    def test_reference_style_root_adr_link_passes(self):
        self.write("docs/adr/0026-root-decision.md", "# Root decision\n")
        self.write(
            "docs/adr/README.md",
            "# Architecture decisions\n\n"
            "- [Root decision][root]\n\n"
            "[root]: 0026-root-decision.md\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_reference_style_image_root_adr_link_does_not_count(self):
        self.write("docs/adr/0026-root-decision.md", "# Root decision\n")
        self.write(
            "docs/adr/README.md",
            "# Architecture decisions\n\n"
            "- ![Root decision][root]\n\n"
            "[root]: 0026-root-decision.md\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "docs/adr/0026-root-decision.md: root ADR is not linked from "
            "docs/adr/README.md",
            result.stderr,
        )

    def test_malformed_root_adr_filename_fails(self):
        self.write("docs/adr/0026_Bad_Name.md", "# Root decision\n")
        self.write("docs/adr/README.md", "# Architecture decisions\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "docs/adr/0026_Bad_Name.md: filename must be NNNN-kebab-title.md",
            result.stderr,
        )

    def test_malformed_root_translation_filename_fails(self):
        self.write(
            "docs/adr/0026_Bad_Name.zh-CN.md", "# Root decision\n"
        )
        self.write("docs/adr/README.md", "# Architecture decisions\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "docs/adr/0026_Bad_Name.zh-CN.md: translation filename must be "
            "<NNNN-kebab-title>.zh-CN.md",
            result.stderr,
        )

    def test_root_readme_broken_link_fails(self):
        self.write(
            "docs/adr/README.md",
            "# Architecture decisions\n\n"
            "- [Missing](0026-missing-decision.md)\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "docs/adr/README.md:3: missing relative link: "
            "0026-missing-decision.md",
            result.stderr,
        )

    def test_root_adr_translation_is_not_required_in_index(self):
        self.write("docs/adr/0019-root-decision.md", "# Root decision\n")
        self.write(
            "docs/adr/0019-root-decision.zh-CN.md", "# Root decision\n"
        )
        self.write(
            "docs/adr/README.md",
            "# Architecture decisions\n\n"
            "- [Root decision](0019-root-decision.md)\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("zh-CN", result.stderr)


if __name__ == "__main__":
    unittest.main()
