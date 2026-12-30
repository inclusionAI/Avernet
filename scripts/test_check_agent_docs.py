"""Regression tests for the active agent documentation gate."""

import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


class CheckAgentDocsTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "scripts").mkdir()
        shutil.copy(
            Path(__file__).with_name("check_agent_docs.py"), self.root / "scripts"
        )
        self.write(
            "AGENTS.md", "[Skills](docs/agents/development.md#skills-architecture)\n"
        )
        self.write("CLAUDE.md", "# Claude\n")
        self.write("CONTEXT-MAP.md", "# Context map\n")
        self.write("REVIEW.md", "# Review rules\n")
        self.write(
            "docs/agents/development.md",
            "## Skills Architecture\n\n"
            "[Skill Center](../../apps/backend/skill_center/README.md#context-boundary)\n",
        )
        self.write("apps/backend/skill_center/README.md", "## Context Boundary\n")

    def write(self, filename: str, content: str):
        path = self.root / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def run_gate(self):
        return subprocess.run(
            [sys.executable, "-I", "scripts/check_agent_docs.py"],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_broken_link_in_development_guide_fails(self):
        self.write(
            "docs/agents/development.md",
            "## Skills Architecture\n\n[Skill Center](../../missing.md)\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "docs/agents/development.md:3: missing relative link: ../../missing.md",
            result.stderr,
        )

    def test_broken_link_in_app_local_agent_guide_fails(self):
        self.write(
            "apps/backend/docs/agents/knowledge-standard.md",
            "[Missing](missing.md)\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/backend/docs/agents/knowledge-standard.md:1: "
            "missing relative link: missing.md",
            result.stderr,
        )

    def test_broken_anchor_in_root_agents_fails(self):
        self.write("AGENTS.md", "[Skills](docs/agents/development.md#nonexistent)\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "AGENTS.md:1: missing Markdown anchor: docs/agents/development.md#nonexistent",
            result.stderr,
        )

    def test_valid_navigation_passes(self):
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_same_file_anchors_use_rendered_headings_and_unique_suffixes(self):
        self.write(
            "AGENTS.md",
            "# What's new in `foo_bar()`?\n"
            "# What's new in `foo_bar()`?\n"
            "# What's new in `foo_bar()`?\n"
            "\n"
            "More Details\n"
            "------------\n"
            "\n"
            "[First](#whats-new-in-foo_bar)\n"
            "[Second](#whats-new-in-foo_bar-1)\n"
            "[Third](#whats-new-in-foo_bar-2)\n"
            "[Details](#more-details)\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_heading_in_fenced_example_does_not_resolve_anchor(self):
        self.write(
            "docs/agents/development.md",
            "````markdown\n```\n```\n## Skills Architecture\n````\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "AGENTS.md:1: missing Markdown anchor: docs/agents/development.md#skills-architecture",
            result.stderr,
        )

    def test_broken_link_in_root_review_rules_fails(self):
        self.write("REVIEW.md", "[Missing](docs/missing.md)\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "REVIEW.md:1: missing relative link: docs/missing.md",
            result.stderr,
        )

    def test_broken_link_in_app_local_review_rules_fails(self):
        self.write("apps/backend/REVIEW.md", "[Missing](missing.md)\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/backend/REVIEW.md:1: missing relative link: missing.md",
            result.stderr,
        )

    def test_broken_link_in_app_module_readme_fails(self):
        self.write(
            "apps/backend/pkg/README.md", "# Pkg\n\n[Missing](missing.py)\n"
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/backend/pkg/README.md:3: missing relative link: missing.py",
            result.stderr,
        )

    def test_broken_link_in_baas_app_reference_doc_fails(self):
        self.write("apps/baas/docs/guide.md", "[Missing](../missing.md)\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/baas/docs/guide.md:1: missing relative link: ../missing.md",
            result.stderr,
        )

    def test_broken_anchor_in_app_reference_doc_fails(self):
        self.write("apps/backend/pkg/guide.md", "# Guide\n")
        self.write(
            "apps/backend/docs/guide.md",
            "[Guide](../pkg/guide.md#missing-section)\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/backend/docs/guide.md:1: missing Markdown anchor: "
            "../pkg/guide.md#missing-section",
            result.stderr,
        )

    def test_historical_specs_and_app_tests_are_not_link_gated(self):
        self.write("apps/backend/specs/old/spec.md", "[Missing](../../missing.md)\n")
        self.write("apps/backend/tests/README.md", "[Missing](../missing.md)\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_other_apps_are_not_link_gated(self):
        self.write("apps/gateway/README.md", "[Missing](missing.md)\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_reference_docs_are_link_only(self):
        self.write(
            "apps/backend/pkg/README.md",
            "`scripts/missing.sh`\n\nCurrent: 1389 tests.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_root_review_rules_exceeding_budget_fails(self):
        self.write("REVIEW.md", "# Review rules\n" + "x" * 8000 + "\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "REVIEW.md: 8016 bytes exceeds 8000-byte budget",
            result.stderr,
        )

    def test_adr_next_number_claim_must_match_files(self):
        self.write("apps/baas/docs/adr/0001-decision.md", "# Decision\n")
        self.write("apps/baas/docs/adr/0002-decision.md", "# Decision\n")
        self.write("apps/baas/AGENTS.md", "The next number is 0004.\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/baas/AGENTS.md: ADR next number is 0004, expected 0003",
            result.stderr,
        )

    def test_adr_number_gap_fails(self):
        self.write("apps/baas/docs/adr/0001-first.md", "# First\n")
        self.write("apps/baas/docs/adr/0003-third.md", "# Third\n")
        self.write("apps/baas/AGENTS.md", "# BaaS\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/baas/docs/adr: missing ADR number(s) 0002",
            result.stderr,
        )

    def test_adr_reference_must_resolve(self):
        self.write("apps/baas/docs/adr/0001-first.md", "# First\n")
        self.write("apps/baas/AGENTS.md", "Read ADR-0005 before this change.\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/baas/AGENTS.md: references missing ADR-0005",
            result.stderr,
        )

    def test_consistent_adr_set_passes(self):
        self.write("apps/baas/docs/adr/0001-first.md", "# First\n")
        self.write("apps/baas/docs/adr/0002-second.md", "# Second\n")
        self.write(
            "apps/baas/AGENTS.md",
            "The current set is ADR-0001 … ADR-0002; the next number is 0003.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_qualified_thresholds_are_rules(self):
        self.write(
            "AGENTS.md",
            "Currently the gate requires 1,000 tests.\n"
            "Today coverage must reach 87.5%.\n"
            "Coverage: >=90%.\nThe current gate requires 87.5% coverage.\n"
            "As of today the minimum is 90% branch coverage.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_broken_link_in_boundary_readme_fails(self):
        self.write(
            "apps/backend/skill_center/README.md",
            "# Skill Center\n\n## Context Boundary\n\n"
            "[Missing](missing-test.py)\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/backend/skill_center/README.md:5: missing relative link: "
            "missing-test.py",
            result.stderr,
        )
        self.assertEqual(result.stderr.count("missing relative link"), 1)

    def test_broken_anchor_in_boundary_readme_fails(self):
        self.write("apps/backend/skill_center/guide.md", "# Guide\n")
        self.write(
            "apps/backend/skill_center/README.md",
            "## Context Boundary\n\n[Guide](guide.md#missing-section)\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/backend/skill_center/README.md:3: missing Markdown anchor: "
            "guide.md#missing-section",
            result.stderr,
        )

    def test_missing_script_in_boundary_readme_fails(self):
        self.write(
            "apps/backend/skill_center/README.md",
            "# Skill Center\n\n## Context Boundary\n\n"
            "```bash\nbash scripts/missing.sh\n```\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/backend/skill_center/README.md:6: missing script: "
            "scripts/missing.sh",
            result.stderr,
        )

    def test_snapshot_test_count_in_boundary_readme_fails(self):
        self.write(
            "apps/backend/skill_center/README.md",
            "# Skill Center\n\n## Context Boundary\n\nCurrent: 1389 tests.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/backend/skill_center/README.md:5: volatile snapshot metric; "
            "read test counts and coverage from CI",
            result.stderr,
        )

    def test_snapshot_coverage_in_boundary_readme_fails(self):
        self.write(
            "apps/backend/skill_center/README.md",
            "## Context Boundary\n\n96.83% branch coverage.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/backend/skill_center/README.md:3: volatile snapshot metric; "
            "read test counts and coverage from CI",
            result.stderr,
        )

    def test_integer_coverage_threshold_and_fenced_snapshot_are_allowed(self):
        self.write(
            "apps/backend/skill_center/README.md",
            "## Context Boundary\n\n"
            "The gate requires 90% branch coverage.\n\n"
            "```text\nCurrent: 1389 tests, 96.83% branch coverage.\n```\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_coverage_before_percentage_is_a_snapshot(self):
        self.write(
            "apps/backend/skill_center/README.md",
            "## Context Boundary\n\nBranch coverage: 96.83%.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("volatile snapshot metric", result.stderr)

    def test_count_threshold_is_allowed(self):
        self.write(
            "apps/backend/skill_center/README.md",
            "## Context Boundary\n\nThe merge gate requires 1,000 tests.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_qualifier_after_rule_marker_is_still_a_snapshot(self):
        self.write(
            "apps/backend/skill_center/README.md",
            "## Context Boundary\n\n"
            "Gate ≥90%; current: 1389 tests, 96.83% branch coverage.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("volatile snapshot metric", result.stderr)

    def test_second_snapshot_on_a_line_fails(self):
        self.write(
            "apps/backend/skill_center/README.md",
            "## Context Boundary\n\n"
            "The merge gate requires 1,000 tests; today the suite has 1,389 tests.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("volatile snapshot metric", result.stderr)

    def test_positional_above_does_not_exempt_a_count(self):
        self.write(
            "apps/backend/skill_center/README.md",
            "## Context Boundary\n\nAs noted above, the suite has 879 tests.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("volatile snapshot metric", result.stderr)

    def test_year_before_bare_tests_is_not_a_count(self):
        self.write(
            "apps/backend/skill_center/README.md",
            "## Context Boundary\n\n"
            "As of 2024, tests in this module cover the public API.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_modified_test_count_and_coverage_are_snapshots(self):
        self.write(
            "apps/backend/skill_center/README.md",
            "## Context Boundary\n\n"
            "There are 1,389 unit tests and 94% test coverage.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr.count("volatile snapshot metric"), 1)

    def test_year_after_date_preposition_before_tests_is_not_a_count(self):
        self.write(
            "apps/backend/skill_center/README.md",
            "## Context Boundary\n\n"
            "Since 2023 tests have been required for every adapter.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_historical_test_path_boundary_readme_is_not_gated(self):
        self.write(
            "apps/backend/tests/fixtures/README.md",
            "## Context Boundary\n\n[Missing](gone.md) 96.83% coverage.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_dependency_directory_boundary_readme_is_not_gated(self):
        self.write(
            "apps/backend/node_modules/pkg/README.md",
            "## Context Boundary\n\n[Missing](gone.md) 96.83% coverage.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_snapshot_in_active_doc_fails(self):
        self.write("AGENTS.md", "# Agents\n\nCurrent: 1389 tests.\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "AGENTS.md:3: volatile snapshot metric; read test counts and "
            "coverage from CI",
            result.stderr,
        )

    def test_active_boundary_doc_reports_snapshot_once(self):
        self.write(
            "apps/backend/README.md",
            "## Context Boundary\n\n96.83% branch coverage.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr.count("volatile snapshot metric"), 1)

    def test_decimal_coverage_threshold_is_allowed(self):
        self.write(
            "apps/backend/scratch/README.md",
            "## Context Boundary\n\nRequires 87.5% coverage to merge.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_fenced_boundary_heading_does_not_enable_linting(self):
        self.write(
            "apps/backend/scratch/README.md",
            "```markdown\n## Context Boundary\n```\n\n96.83% branch coverage.\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
