"""Regression tests for ADR Evidence path validation."""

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


class CheckAdrEvidenceTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "scripts").mkdir()
        for script in ("check_adr_docs.py", "adr_evidence.py"):
            shutil.copy(Path(__file__).with_name(script), self.root / "scripts")
        for app in ("backend", "baas"):
            (
                self.root / "apps" / app / "src" / "secbaas" / "community"
            ).mkdir(parents=True)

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
            timeout=20,
        )

    def test_missing_community_evidence_path_fails(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/missing.py",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/missing.py' does not exist",
            result.stderr,
        )

    def test_enterprise_evidence_path_is_informational(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- enterprise: `src/secbaas/enterprise/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_unlabeled_repo_root_evidence_path_passes(self):
        self.write("apps/backend/src/agentclaw/feature.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `apps/backend/src/agentclaw/feature.py` — shared contract\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_unlabeled_evidence_path_fails(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `apps/backend/src/agentclaw/missing.py` — shared contract\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'apps/backend/src/agentclaw/missing.py' does not exist",
            result.stderr,
        )

    def test_brace_expanded_community_paths_pass(self):
        for name in ("alpha.py", "beta.py"):
            self.write(f"apps/baas/src/secbaas/community/{name}", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/{alpha,beta}.py",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_brace_expanded_community_path_reports_missing_member(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/{alpha,beta}.py",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/beta.py' does not exist",
            result.stderr,
        )

    def test_community_evidence_path_cannot_escape_app_root(self):
        self.write("apps/outside.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/../../outside.py",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("escapes its allowed root", result.stderr)

    def test_community_description_code_span_is_not_a_path(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "- community: `src/secbaas/community/`\n",
                "- community: `src/secbaas/community/` — implementations "
                "(+ `_stub.py` per provider)\n",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_evidence_paths_inside_fence_are_ignored(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "```\n- community: `src/secbaas/community/missing.py`\n```\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_evidence_glob_matching_nothing_fails(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/*.missing",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("matches no files", result.stderr)

    def test_enterprise_continuation_line_stays_informational(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- enterprise: `src/secbaas/community/missing-one.py`\n"
            + "  and `src/secbaas/community/missing-two.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_community_continuation_line_keeps_app_root_restriction(self):
        self.write("apps/backend/src/agentclaw/feature.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "  plus `apps/backend/src/agentclaw/feature.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'apps/backend/src/agentclaw/feature.py' does not exist",
            result.stderr,
        )

    def test_multiline_evidence_code_span_is_validated(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `src/secbaas/community/\n  missing.py` — wrapped path\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/missing.py' does not exist",
            result.stderr,
        )

    def test_multiline_evidence_code_span_passes_when_file_exists(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `src/secbaas/community/\n  alpha.py` — wrapped path\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_multiline_and_separated_code_span_validates_each_path(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `src/secbaas/community/alpha.py\n"
            + "  and src/secbaas/community/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/missing.py' does not exist",
            result.stderr,
        )

    def test_or_separated_code_span_validates_each_path(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- community: `src/secbaas/community/alpha.py or "
            + "src/secbaas/community/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/missing.py' does not exist",
            result.stderr,
        )

    def test_empty_brace_alternative_is_expanded_and_checked(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/{alpha,}.py",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/.py' does not exist",
            result.stderr,
        )

    def test_line_anchor_suffix_is_stripped(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/alpha.py#L12-L14`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_top_level_wildcard_without_slash_is_validated(self):
        self.write("apps/baas/pyproject.toml", "[project]\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `*.toml`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_dangling_symlink_glob_match_is_not_existing(self):
        self.write("apps/baas/docs/.keep", "")
        link = self.root / "apps/baas/src/secbaas/community/dangling.py"
        link.symlink_to("missing-target.py")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/*.py",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot be resolved", result.stderr)

    def test_question_mark_glob_matches_single_character(self):
        self.write("apps/baas/src/secbaas/community/alpha1.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/alpha?.py",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_question_mark_glob_reports_missing_match(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/alpha?.py",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("matches no files", result.stderr)

    def test_recursive_glob_matches_nested_directory(self):
        self.write("apps/baas/src/secbaas/community/deep/nested.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/**/*.py",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_actual_top_level_directories_and_known_files_are_recognized(self):
        self.write("customdir/design.md", "design\n")
        self.write("README.md", "readme\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `customdir/design.md` and `README.md`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `customdir/missing.md`\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'customdir/missing.md' does not exist",
            result.stderr,
        )

    def test_dot_relative_paths_are_validated_and_contained(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `./src/secbaas/community/alpha.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- community: `../outside.py`\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("escapes its allowed root", result.stderr)

    def test_symlink_loop_in_evidence_does_not_crash(self):
        link = self.root / "apps/baas/src/secbaas/community/loop"
        link.symlink_to("loop")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/loop",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("Evidence path 'src/secbaas/community/loop'", result.stderr)

    def test_closing_brace_does_not_silently_skip_path(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/{}",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not exist", result.stderr)

    def test_literal_single_brace_remains_literal(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/{alpha}.py",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not exist", result.stderr)

    def test_multiple_paths_in_one_code_span_are_validated(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `src/secbaas/community/alpha.py, "
            + "src/secbaas/community/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/missing.py' does not exist",
            result.stderr,
        )

    def test_line_and_column_suffix_is_stripped(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `src/secbaas/community/alpha.py:12:4`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_backend_adr_evidence_is_checked_under_backend_app_root(self):
        self.write("apps/backend/src/agentclaw/feature.py", "x = 1\n")
        self.write(
            "apps/backend/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/agentclaw/feature.py",
            ),
        )
        self.write("apps/backend/docs/adr/README.md", VALID_README)
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_loose_list_continuation_keeps_app_root_restriction(self):
        self.write("apps/backend/src/agentclaw/feature.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "\n  plus `apps/backend/src/agentclaw/feature.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'apps/backend/src/agentclaw/feature.py' does not exist",
            result.stderr,
        )

    def test_loose_nested_label_continuation_keeps_restriction(self):
        self.write("apps/backend/src/agentclaw/feature.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- Surface detail:\n"
            + "  - community: `src/secbaas/community/`\n\n"
            + "  plus `apps/backend/src/agentclaw/feature.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'apps/backend/src/agentclaw/feature.py' does not exist",
            result.stderr,
        )

    def test_nested_enterprise_label_is_informational(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- Surface detail:\n"
            + "  - enterprise: `src/secbaas/community/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_nested_community_label_keeps_app_root_restriction(self):
        self.write("apps/backend/src/agentclaw/feature.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- Surface detail:\n"
            + "  - community: `apps/backend/src/agentclaw/feature.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'apps/backend/src/agentclaw/feature.py' does not exist",
            result.stderr,
        )

    def test_numbered_and_plus_labels_are_recognized(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "- community: `src/secbaas/community/`\n",
                "1. Community: `src/secbaas/community/`\n",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "+ enterprise: `src/secbaas/community/missing.py`\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_leading_wildcard_paths_are_validated(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `*/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Evidence path '*/missing.py' matches no files", result.stderr)

    def test_leading_brace_paths_are_validated_and_reported(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `{src,missing}/secbaas/community/alpha.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Evidence path 'missing/secbaas/community/alpha.py'", result.stderr)

    def test_hidden_top_level_directory_is_recognized(self):
        self.write(".github/workflows/ci.yml", "name: ci\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `.github/workflows/ci.yml`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `.github/workflows/missing.yml`\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path '.github/workflows/missing.yml' does not exist",
            result.stderr,
        )

    def test_bare_top_level_directory_names_are_not_paths(self):
        self.write("tools/README.md", "tools\n")
        self.write("packages/README.md", "packages\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- community: `src/secbaas/community/` — shared with "
            + "`tools` and `packages`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_unlabeled_agent_doc_names_resolve_under_repo_root(self):
        self.write("CLAUDE.md", "instructions\n")
        self.write("CONTEXT.md", "context\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `CLAUDE.md` and `CONTEXT.md`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_later_brace_group_expands_with_literal_braces(self):
        self.write("apps/baas/src/secbaas/community/{routes}/v1/handler.py", "x = 1\n")
        self.write("apps/baas/src/secbaas/community/{routes}/v2/handler.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/{routes}/{v1,v2}/handler.py",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_known_top_level_file_missing_is_reported(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `pyproject.toml`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Evidence path 'pyproject.toml' does not exist", result.stderr)

    def test_symlink_escaping_app_root_is_reported(self):
        self.write("outside.py", "x = 1\n")
        link = self.root / "apps/baas/src/secbaas/community/outside.py"
        link.symlink_to(self.root / "outside.py")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/outside.py",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("escapes its allowed root", result.stderr)

    def test_glob_escape_is_reported_before_matching(self):
        self.write("outside.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- community: `../outside*.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("escapes its allowed root", result.stderr)

    def test_line_range_suffix_is_stripped(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/alpha.py:12-14`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_glob_parent_step_escape_not_masked_by_sibling(self):
        app = self.root / "apps/baas"
        (app / "src/a").mkdir(parents=True)
        (app / "src/README.md").write_text("x\n", encoding="utf-8")
        (app / "src/up").symlink_to("..", target_is_directory=True)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/*/../README.md",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("escapes its allowed root", result.stderr)

    def test_glob_parent_step_escape_only_reports_escape(self):
        app = self.root / "apps/baas"
        (app / "src/a").mkdir(parents=True)
        (app / "src/up").symlink_to("..", target_is_directory=True)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/*/../../x.py",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("escapes its allowed root", result.stderr)

    def test_unresolved_intermediate_glob_not_masked_by_sibling(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "loop").symlink_to("loop")
        (community / "ok").mkdir()
        (community / "ok/file.py").write_text("x\n", encoding="utf-8")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/*/file.py",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot be resolved", result.stderr)


if __name__ == "__main__":
    unittest.main()
