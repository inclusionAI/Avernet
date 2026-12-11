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
        self.write("apps/backend/skill_center/README.md", "# Context Boundary\n")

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


if __name__ == "__main__":
    unittest.main()
