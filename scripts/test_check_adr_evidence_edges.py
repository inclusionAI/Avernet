"""Evidence syntax, labeling, and brace-expansion edge tests for the ADR gate."""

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

class CheckAdrEvidenceEdgeTest(unittest.TestCase):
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

    def test_slash_ending_multiline_span_with_and_separator_is_validated(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- community: `src/secbaas/community/\n"
            + "  and src/secbaas/community/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/missing.py' does not exist",
            result.stderr,
        )


    def test_uppercase_separators_split_code_span_paths(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- community: `src/secbaas/community/alpha.py "
            + "AND src/secbaas/community/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/missing.py' does not exist",
            result.stderr,
        )


    def test_named_markdown_fragment_is_stripped_before_resolution(self):
        self.write("docs/adr/README.md", "# Index\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `docs/adr/README.md#writing-the-next-adr`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_fenced_block_inside_labeled_entry_keeps_app_root_restriction(self):
        self.write("apps/backend/src/agentclaw/feature.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- Surface detail:\n"
            + "  - community: `src/secbaas/community/`\n"
            + "```\n"
            + "example\n"
            + "```\n"
            + "  plus `apps/backend/src/agentclaw/feature.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'apps/backend/src/agentclaw/feature.py' does not exist",
            result.stderr,
        )


    def test_documented_evidence_exclusions_are_not_checked(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- community: `/absolute/missing.py` "
            + "`https://example.com/missing.py` "
            + "`plugins/missing.py` `core/repository/missing.py` "
            + "`unknown-first/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_nested_brace_expansion_deduplicates_paths(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `{src/secbaas/community/missing.py,"
            + "{src/secbaas/community/missing.py,"
            + "src/secbaas/community/other.py}}`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr.count("missing.py"), 1)


    def test_top_level_brace_forms_are_expanded(self):
        self.write("README.md", "readme\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `README.{md,txt}`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Evidence path 'README.txt' does not exist", result.stderr)
        self.write("README.txt", "readme\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_bold_enterprise_label_stays_informational(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- **enterprise:** `src/secbaas/community/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_indented_code_after_non_evidence_prose_is_ignored(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "\nBackground:\n\n    - `src/secbaas/community/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_wrapped_multi_dot_path_is_joined(self):
        self.write("apps/baas/src/secbaas/community/archive.tar.gz", "x\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `src/secbaas/community/archive.tar.\n"
            + "  gz`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_numeric_brace_prose_is_not_an_evidence_path(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `{1.2,1.3}`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_trailing_period_line_does_not_concatenate_paths(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `src/secbaas/community/alpha.py.\n"
            + "  src/secbaas/community/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/missing.py'", result.stderr
        )


    def test_brace_with_spaced_missing_alternative_is_not_skipped(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `{src/secbaas/community/alpha.py, missing.py}`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'missing.py' does not exist",
            result.stderr,
        )


    def test_brace_wrapped_line_suffixes_are_stripped_per_expansion(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `src/secbaas/community/alpha.py:{12,14}`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_brace_absolute_alternative_is_ignored_after_expansion(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `{/absolute/missing.py,src/secbaas/community/alpha.py}`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_newline_separated_paths_are_each_validated(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `src/secbaas/community/alpha.py\n"
            + "  src/secbaas/community/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/missing.py' does not exist",
            result.stderr,
        )


    def test_newline_absolute_continuation_is_not_concatenated(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `src/secbaas/community/alpha.py\n"
            + "  /absolute/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_indented_fence_hides_evidence_paths(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "    ```\n"
            + "    - community: `src/missing.py`\n"
            + "    ```\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_known_top_level_files_with_fragment_and_line_suffix_are_checked(self):
        self.write("README.md", "readme\n")
        self.write("justfile", "default:\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `README.md#intro`, `README.md:12`, and `justfile:12`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_standalone_prose_braces_and_wildcards_are_not_evidence_paths(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `{debug,release}`, `**kwargs`, `*args`, `${HOME}/src/missing.py`, "
            + "and `src/{{app}}/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_indented_fence_in_context_does_not_hide_decision_heading(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "The context that makes the decision necessary.",
                "    ```\n    sample",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_four_space_continuation_under_labeled_item_is_validated(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "\n    Continues with `src/missing.py`.\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/missing.py' does not exist", result.stderr
        )


    def test_six_space_indented_code_bullet_under_item_is_ignored(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "\n      - `src/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_bracket_index_field_access_is_not_a_top_level_path(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `principals[0].app.bot_id`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_top_level_bracket_glob_with_literal_prefix_matches(self):
        self.write("apps/baas/fooa.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `foo[ab].py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_blank_line_indented_labeled_child_under_labeled_parent_is_validated(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "\n    - community: `src/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/missing.py' does not exist", result.stderr
        )


    def test_blank_line_nested_paths_under_unlabeled_item_are_validated(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "- community: `src/secbaas/community/`\n",
                "- `src/secbaas/community/alpha.py`\n\n"
                "    - `src/secbaas/community/missing.py`\n",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/missing.py' does not exist",
            result.stderr,
        )


    def test_blank_line_nested_labeled_child_under_unlabeled_item_is_validated(self):
        self.write("apps/backend/src/agentclaw/feature.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "- community: `src/secbaas/community/`\n",
                "- `src/secbaas/community/`\n\n"
                "    - community: `apps/backend/src/agentclaw/feature.py`\n",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'apps/backend/src/agentclaw/feature.py' does not exist",
            result.stderr,
        )


    def test_blank_line_nested_child_under_labeled_parent_without_colon_is_validated(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "- community: `src/secbaas/community/`\n",
                "- community `src/secbaas/community/`\n\n"
                "    - enterprise: `src/secbaas/community/missing.py`\n"
                "    - community: `src/secbaas/community/missing.py`\n",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/missing.py' does not exist",
            result.stderr,
        )


    def test_blank_line_nested_child_under_surface_detail_is_validated(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- Surface detail:\n\n"
            + "    - enterprise: `src/secbaas/community/missing.py`\n"
            + "    - community: `src/secbaas/community/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/missing.py' does not exist",
            result.stderr,
        )


    def test_mixed_labels_on_one_line_are_applied_per_path(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- community: `src/secbaas/community/alpha.py`; "
            + "enterprise: `src/secbaas/community/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- enterprise: `src/secbaas/community/missing.py`; "
            + "community: `src/secbaas/community/missing.py`\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/missing.py' does not exist",
            result.stderr,
        )


    def test_brace_alternative_with_internal_whitespace_is_rejected(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `{src/secbaas/community/alpha.py, missing dir/x.py}`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing dir/x.py", result.stderr)


    def test_mid_token_multiline_wrap_is_joined(self):
        self.write("apps/baas/src/secbaas/community/long-name.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `src/secbaas/community/long-\n"
            + "  name.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_indented_nested_bullet_after_label_colon_is_validated(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "- community: `src/secbaas/community/`\n",
                "- community:\n\n"
                "    - `src/secbaas/community/missing.py`\n",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not exist under its allowed root", result.stderr)


    def test_unbalanced_bracket_does_not_suppress_later_path(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "- community: `src/secbaas/community/`\n",
                "- community: `[bad, src/secbaas/community/missing.py`\n",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing.py", result.stderr)


    def test_bare_bracket_prose_is_not_an_evidence_path(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `[note]` and `[x]`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_indented_fence_ends_before_lower_indent_evidence(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "    ```\n"
            + "    sample\n\n"
            + "- community: `src/secbaas/community/missing.py`\n"
            + "    ```\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing.py", result.stderr)


    def test_interior_wildcard_prose_is_not_an_evidence_path(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `bot_id='*'` and `ready?`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_semicolon_and_underscore_dot_continuations(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "alpha.py").write_text("x = 1\n", encoding="utf-8")
        (community / "long_name.py").write_text("x = 1\n", encoding="utf-8")
        (community / "foo.md").write_text("x = 1\n", encoding="utf-8")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- community: `src/secbaas/community/alpha.py; "
            + "src/secbaas/community/long_\n"
            + "  name.py` and `src/secbaas/community/foo.\n"
            + "  md`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_wrapped_span_ending_and_keeps_continuation_path(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "alpha.py").write_text("x = 1\n", encoding="utf-8")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- community: `src/secbaas/community/alpha.py and\n"
            + "  src/secbaas/community/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/missing.py'", result.stderr
        )


    def test_brace_expansion_ignores_trailing_prose(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "alpha.py").write_text("x = 1\n", encoding="utf-8")
        (community / "beta.py").write_text("x = 1\n", encoding="utf-8")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- community: `{src/secbaas/community/alpha.py,"
            + "src/secbaas/community/beta.py}` (see note)\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_literal_bracket_filename_is_not_treated_as_glob(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "[id].md").write_text("x = 1\n", encoding="utf-8")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/[id].md",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_unbalanced_open_brace_still_splits_paths(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- community: `{bad, src/secbaas/community/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/missing.py'",
            result.stderr,
        )


    def test_multidot_continuation_with_long_extension_is_joined(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "archive.tar.gz").write_text("x = 1\n", encoding="utf-8")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- community: `src/secbaas/community/archive.tar.\n"
            + "  gz`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_brace_expansion_cap_reports_error(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `src/{a,b}{a,b}{a,b}{a,b}{a,b}{a,b}{a,b}{a,b}{a,b}.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("brace expansion exceeds", result.stderr)


    def test_blank_line_indented_nested_bullet_is_validated(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "- community: `src/secbaas/community/`\n",
                "- community: `src/secbaas/community/alpha.py`\n\n"
                "    - `src/secbaas/community/missing.py`\n",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/missing.py' does not exist",
            result.stderr,
        )


    def test_brace_alternative_suffix_is_stripped_before_validation(self):
        self.write("apps/baas/src/secbaas/community/README.md", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `src/secbaas/community/{README.md,missing.md}:12`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/missing.md' does not exist",
            result.stderr,
        )


    def test_brace_bracket_comma_alternative_is_not_split(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "a.py").write_text("x = 1\n", encoding="utf-8")
        (community / "[b,c].py").write_text("x = 1\n", encoding="utf-8")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/{a,[b,c]}.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
