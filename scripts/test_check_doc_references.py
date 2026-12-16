"""Regression tests for the app documentation reference gate."""

import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

REPO_ROOT = Path(__file__).resolve().parents[1]
CHECKER = REPO_ROOT / "scripts" / "check_doc_references.py"


class CheckDocReferencesTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "scripts").mkdir()
        shutil.copy(CHECKER, self.root / "scripts")
        for app in ("backend", "baas"):
            self.write(f"apps/{app}/README.md", "# App\n")
            self.write(f"apps/{app}/tests/README.md", "# Tests\n")
            for sub, page in (("flows", "flow"), ("diagnostics", "diagnostic")):
                self.write(
                    f"apps/{app}/docs/{sub}/README.md",
                    f"# Index\n\n- [{page}]({page}.md)\n",
                )
                self.write(f"apps/{app}/docs/{sub}/{page}.md", "# Page\n")

    def write(self, filename: str, content: str):
        path = self.root / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def run_gate(self):
        return subprocess.run(
            [sys.executable, "-I", "scripts/check_doc_references.py"],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_valid_tree_passes(self):
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("4 app navigation indexes", result.stdout)

    def test_unlinked_flow_page_fails(self):
        self.write("apps/backend/docs/flows/new-flow.md", "# New\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/backend/docs/flows/README.md: does not link new-flow.md",
            result.stderr,
        )

    def test_unlinked_diagnostic_page_fails(self):
        self.write("apps/baas/docs/diagnostics/new-diagnostic.md", "# New\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/baas/docs/diagnostics/README.md: does not link new-diagnostic.md",
            result.stderr,
        )

    def test_link_with_anchor_counts_as_indexed(self):
        self.write(
            "apps/backend/docs/flows/README.md",
            "# Index\n\n- [Flow](flow.md#trigger)\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_reference_style_link_counts_as_indexed(self):
        self.write(
            "apps/backend/docs/flows/README.md",
            "# Index\n\n- [Flow][flow]\n\n[flow]: flow.md\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_html_link_counts_as_indexed(self):
        self.write(
            "apps/backend/docs/flows/README.md",
            '# Index\n\n<a href="flow.md">Flow</a>\n',
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_unrelated_suffix_is_not_a_path_token(self):
        self.write("apps/baas/tests/unit/test_ok.py", "# test\n")
        self.write(
            "apps/baas/tests/README.md",
            "# Tests\n\n`tests/unit/test_ok.py.bak`\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_fenced_link_does_not_count_as_indexed(self):
        self.write(
            "apps/backend/docs/flows/README.md",
            "# Index\n\n```\n[Flow](flow.md)\n```\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/backend/docs/flows/README.md: does not link flow.md",
            result.stderr,
        )

    def test_missing_index_readme_fails(self):
        (self.root / "apps/backend/docs/flows/README.md").unlink()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/backend/docs/flows/README.md: navigation index README is missing",
            result.stderr,
        )

    def test_missing_navigation_directory_fails(self):
        shutil.rmtree(self.root / "apps/backend/docs/flows")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/backend/docs/flows: required navigation directory is missing",
            result.stderr,
        )

    def test_missing_app_directory_fails(self):
        shutil.rmtree(self.root / "apps/baas")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("apps/baas: app directory is missing", result.stderr)

    def test_broken_example_path_fails(self):
        self.write(
            "apps/baas/tests/README.md",
            "# Tests\n\n```bash\nuv run pytest tests/nope/test_x.py -v\n```\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "apps/baas/tests/README.md:4: example path does not exist: "
            "tests/nope/test_x.py",
            result.stderr,
        )

    def test_example_resolves_from_app_root_or_repository_root(self):
        self.write("apps/baas/tests/unit/test_ok.py", "# test\n")
        self.write("tests/e2e/cli.py", "# cli\n")
        self.write(
            "apps/baas/tests/README.md",
            "# Tests\n\n"
            "```bash\n"
            "uv run pytest tests/unit/test_ok.py -v\n"
            "python3 tests/e2e/cli.py check-map\n"
            "```\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_dot_slash_and_node_suffix_resolve(self):
        self.write("apps/baas/tests/unit/test_ok.py", "# test\n")
        self.write(
            "apps/baas/tests/README.md",
            "# Tests\n\n`./tests/unit/test_ok.py::TestOk::test_case`\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_external_url_path_is_ignored(self):
        self.write(
            "apps/baas/tests/README.md",
            "# Tests\n\nhttps://example.com/tests/missing/test_x.py\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
