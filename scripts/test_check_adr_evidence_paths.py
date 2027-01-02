"""Evidence path resolution, containment, and glob traversal edge tests."""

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

class CheckAdrEvidencePathsTest(unittest.TestCase):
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

    def test_bracket_glob_comma_is_not_split_and_matches(self):
        self.write("apps/baas/src/secbaas/community/a.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/[a,b].py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_leading_bracket_glob_missing_is_reported(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `[a-z]*.missing`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Evidence path '[a-z]*.missing' matches no files", result.stderr)


    def test_top_level_directory_is_app_specific(self):
        self.write("apps/baas/sqls/schema.sql", "-- schema\n")
        self.write(
            "apps/backend/docs/adr/0001-durable-decision.md",
            VALID + "- community: `sqls/schema.sql`\n",
        )
        self.write_index(app="backend")
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_top_level_file_prefix_is_rejected_as_a_directory_path(self):
        self.write("AGENTS.md", "instructions\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- community: `AGENTS.md/foo.md`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'AGENTS.md/foo.md' does not exist", result.stderr
        )


    def test_all_named_top_level_files_are_recognized_and_checked(self):
        names = (
            "README.md",
            "README.zh-CN.md",
            "justfile",
            "pyproject.toml",
            "pytest.ini",
            "uv.lock",
        )
        for name in names:
            self.write(f"apps/baas/{name}", "x\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- community: " + " ".join(f"`{name}`" for name in names) + "\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        (self.root / "apps/baas/uv.lock").unlink()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'uv.lock' does not exist under its allowed root",
            result.stderr,
        )


    def test_leading_segment_glob_is_validated(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src*/secbaas/community/missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src*/secbaas/community/missing.py' matches no files",
            result.stderr,
        )


    def test_bare_top_level_globs_and_files_are_validated(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write("README.md", "readme\n")
        self.write("CONTEXT-MAP.md", "map\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src*` `README.*` `CONTEXT-MAP.md`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src*` `missing*`\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Evidence path 'missing*' matches no files", result.stderr)


    def test_glob_parent_traversal_stays_within_root(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write("apps/baas/src/secbaas/other/readme.txt", "x\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/*/../community/alpha.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_loop_only_glob_reports_unresolved(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "loop.py").symlink_to("loop.py")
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


    def test_unlabeled_parent_relative_path_inside_repo_root_passes(self):
        self.write("apps/backend/src/agentclaw/feature.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `../backend/src/agentclaw/feature.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_unlabeled_parent_relative_path_escaping_repo_root_fails(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `../../../outside.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("escapes its allowed root", result.stderr)


    def test_community_parent_relative_path_cannot_cross_app_root(self):
        self.write("apps/backend/src/agentclaw/feature.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- community: `../backend/src/agentclaw/feature.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("escapes its allowed root", result.stderr)


    def test_missing_known_top_level_file_with_line_suffix_is_reported(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `justfile:5`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Evidence path 'justfile' does not exist", result.stderr)


    def test_symlink_loop_reports_resolution_failure(self):
        link = self.root / "apps/baas/src/secbaas/community/loop"
        link.symlink_to("loop")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/loop/file.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot be resolved", result.stderr)


    def test_recursive_glob_flags_external_symlink_directory(self):
        outside_dir = TemporaryDirectory()
        self.addCleanup(outside_dir.cleanup)
        outside_file = Path(outside_dir.name) / "secret.py"
        outside_file.write_text("x = 1\n", encoding="utf-8")
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "alpha.py").write_text("x = 1\n", encoding="utf-8")
        (community / "external").symlink_to(
            Path(outside_dir.name), target_is_directory=True
        )
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/**/*.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("escapes its allowed root", result.stderr)


    def test_recursive_glob_terminates_on_symlink_cycle(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "alpha.py").write_text("x = 1\n", encoding="utf-8")
        (community / "loop").symlink_to(community, target_is_directory=True)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/**/*.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_glob_escape_under_one_root_is_not_suppressed(self):
        outside_dir = TemporaryDirectory()
        self.addCleanup(outside_dir.cleanup)
        outside_file = Path(outside_dir.name) / "secret.py"
        outside_file.write_text("x = 1\n", encoding="utf-8")
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write("src/community/keep.py", "x = 1\n")
        (self.root / "src/community/evil.py").symlink_to(outside_file)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/**/*.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("escapes its allowed root", result.stderr)


    def test_glob_with_valid_and_loop_symlink_match_fails_unresolved(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "alpha.py").write_text("x = 1\n", encoding="utf-8")
        (community / "loop.py").symlink_to("loop.py")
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


    def test_glob_with_trailing_slash_requires_directories(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "alpha.py").write_text("x = 1\n", encoding="utf-8")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/*.py/",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("matches no files", result.stderr)


    def test_recursive_glob_keeps_valid_paths_after_other_branch(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "a" / "b").mkdir(parents=True)
        (community / "a" / "b" / "x.py").write_text("x = 1\n", encoding="utf-8")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/**/*/*.py",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_dangling_external_symlink_match_is_escape(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "alpha.py").write_text("x = 1\n", encoding="utf-8")
        outside = TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        (community / "evil.py").symlink_to(Path(outside.name) / "missing.py")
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
        self.assertIn("escapes its allowed root", result.stderr)


    def test_missing_prefix_before_parent_segment_cannot_match(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "alpha.py").write_text("x = 1\n", encoding="utf-8")
        (community / "src").mkdir()
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/src/missing/../*.py",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("matches no files", result.stderr)


    def test_escaped_symlink_in_first_root_not_masked_by_second(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "alpha.py").write_text("x = 1\n", encoding="utf-8")
        outside = TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = Path(outside.name) / "outside.md"
        target.write_text("outside\n", encoding="utf-8")
        (self.root / "apps/baas/ESCAPE.md").symlink_to(target)
        (self.root / "ESCAPE.md").write_text("ok\n", encoding="utf-8")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `ESCAPE.md`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("escapes its allowed root", result.stderr)


    def test_loop_only_non_final_glob_segment_is_unresolved(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "loop").symlink_to("loop")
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


    def test_non_glob_trailing_slash_rejects_regular_file(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "alpha.py").write_text("x = 1\n", encoding="utf-8")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID.replace(
                "src/secbaas/community/",
                "src/secbaas/community/alpha.py/",
            ),
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not exist", result.stderr)


    def test_parent_symlink_escape_with_missing_leaf_not_masked_by_other_root(self):
        outside = TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        (self.root / "apps/baas/link").symlink_to(
            Path(outside.name), target_is_directory=True
        )
        self.write("link/newfile.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `link/newfile.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("escapes its allowed root", result.stderr)


    def test_literal_glob_target_does_not_hide_escaping_sibling(self):
        outside = TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        outside_file = Path(outside.name) / "secret.py"
        outside_file.write_text("x = 1\n", encoding="utf-8")
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "*.py").write_text("x = 1\n", encoding="utf-8")
        (community / "evil.py").symlink_to(outside_file)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/*.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("escapes its allowed root", result.stderr)


    def test_recursive_glob_ignores_unrelated_escaping_file_symlink(self):
        outside = TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        outside_file = Path(outside.name) / "secret.txt"
        outside_file.write_text("secret\n", encoding="utf-8")
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "alpha.py").write_text("x = 1\n", encoding="utf-8")
        (community / "vendor.txt").symlink_to(outside_file)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/**/*.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_recursive_directory_glob_ignores_escaping_file_symlink(self):
        outside = TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        outside_file = Path(outside.name) / "secret.txt"
        outside_file.write_text("secret\n", encoding="utf-8")
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "alpha.py").write_text("x = 1\n", encoding="utf-8")
        (community / "vendor.txt").symlink_to(outside_file)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/**/`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_non_final_glob_ignores_escaping_file_symlink(self):
        outside = TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        outside_file = Path(outside.name) / "secret.txt"
        outside_file.write_text("secret\n", encoding="utf-8")
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "ok").mkdir()
        (community / "ok" / "file.py").write_text("x = 1\n", encoding="utf-8")
        (community / "vendor.txt").symlink_to(outside_file)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/*/file.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_parent_only_tokens_are_stripped_without_losing_dot_segments(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- community: `..`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Evidence path '..' escapes its allowed root", result.stderr)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- community: `src/../..`\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/../..' escapes its allowed root", result.stderr
        )
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- community: `src/../..:12`\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/../..' escapes its allowed root", result.stderr
        )


    def test_missing_prefix_before_parent_is_not_silently_ignored(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- community: `missing/..`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'missing/..' does not exist under its allowed root",
            result.stderr,
        )


    def test_brace_alternative_with_parent_traversal_is_validated(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- community: `{src/../..,src/secbaas/community/}`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/../..' escapes its allowed root", result.stderr
        )


    def test_unrecognized_prefix_with_internal_parent_is_not_a_path(self):
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- community: `plugins/x/../missing.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- community: `src/secbaas/community/../missing.py`\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'src/secbaas/community/../missing.py' "
            "does not exist under its allowed root",
            result.stderr,
        )


    def test_dangling_static_glob_prefix_reports_unresolved(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "broken").symlink_to(
            self.root / "apps/baas/missing-target"
        )
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/broken/*.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot be resolved", result.stderr)


    def test_dangling_app_prefix_is_not_masked_by_repo_root_match(self):
        (self.root / "apps/baas/broken").symlink_to(
            self.root / "apps/baas/missing-target"
        )
        self.write("broken/alpha.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `broken/*.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot be resolved", result.stderr)


    def test_terminal_recursive_glob_flags_internal_dangling_symlink(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "alpha.py").write_text("x = 1\n", encoding="utf-8")
        (community / "broken.py").symlink_to(self.root / "apps/baas/missing.py")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/**`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot be resolved", result.stderr)


    def test_terminal_recursive_directory_glob_flags_internal_dangling_symlink(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "ok").mkdir()
        (community / "broken").symlink_to(self.root / "apps/baas/missing-dir")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/**/`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot be resolved", result.stderr)


    def test_terminal_recursive_directory_glob_flags_external_dangling_symlink(self):
        outside = TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "ok").mkdir()
        (community / "broken").symlink_to(Path(outside.name) / "missing-dir")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/**/`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("escapes its allowed root", result.stderr)


    def test_nonfinal_wildcard_internal_dangling_symlink_with_sibling_is_unresolved(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "ok").mkdir()
        (community / "ok" / "file.py").write_text("x = 1\n", encoding="utf-8")
        (community / "broken").symlink_to(
            self.root / "apps/baas/missing-dir"
        )
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/*/file.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot be resolved", result.stderr)


    def test_nonfinal_wildcard_internal_dangling_symlink_alone_is_unresolved(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "broken").symlink_to(
            self.root / "apps/baas/missing-dir"
        )
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/*/file.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot be resolved", result.stderr)


    def test_nonfinal_wildcard_external_dangling_symlink_escapes(self):
        outside = TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "broken").symlink_to(Path(outside.name) / "missing-dir")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/*/file.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("escapes its allowed root", result.stderr)


    def test_nonfinal_recursive_internal_dangling_symlink_is_unresolved(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "ok").mkdir()
        (community / "ok" / "file.py").write_text("x = 1\n", encoding="utf-8")
        (community / "broken").symlink_to(
            self.root / "apps/baas/missing-dir"
        )
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/**/file.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot be resolved", result.stderr)


    def test_nonfinal_recursive_external_dangling_symlink_escapes(self):
        outside = TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "broken").symlink_to(Path(outside.name) / "missing-dir")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/**/file.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("escapes its allowed root", result.stderr)


    def test_directory_only_glob_symlink_to_existing_file_matches_no_files(self):
        community = self.root / "apps/baas/src/secbaas/community"
        (community / "target.py").write_text("x = 1\n", encoding="utf-8")
        (community / "link").symlink_to(community / "target.py")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `src/secbaas/community/*/`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("matches no files", result.stderr)
        self.assertNotIn("cannot be resolved", result.stderr)


    def test_dangling_first_segment_internal_is_validated(self):
        (self.root / "apps/baas/broken").symlink_to(
            self.root / "apps/baas/missing-target"
        )
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `broken/file.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not exist under its allowed root", result.stderr)


    def test_dangling_first_segment_external_escapes(self):
        outside = TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        (self.root / "apps/baas/broken").symlink_to(
            Path(outside.name) / "missing-target"
        )
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `broken/file.py`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("escapes its allowed root", result.stderr)


    def test_fragments_inside_brace_expansion_are_stripped_per_alternative(self):
        self.write("apps/baas/src/secbaas/community/alpha.py", "x = 1\n")
        self.write("apps/baas/src/secbaas/community/beta.py", "x = 1\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID
            + "- `{src/secbaas/community/alpha.py#frag,"
            + "src/secbaas/community/beta.py}`\n"
            + "- `{src/secbaas/community/alpha.py,"
            + "src/secbaas/community/beta.py#frag}`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_single_segment_top_level_files_follow_label_roots(self):
        self.write("CONTEXT-MAP.md", "map\n")
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- community: `CONTEXT-MAP.md`\n",
        )
        self.write_index()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Evidence path 'CONTEXT-MAP.md' does not exist under its allowed root",
            result.stderr,
        )
        self.write("apps/baas/CONTEXT-MAP.md", "map\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.write(
            "apps/baas/docs/adr/0001-durable-decision.md",
            VALID + "- `CONTEXT-MAP.md`\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
