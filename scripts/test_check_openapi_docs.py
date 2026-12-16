"""Regression tests for the documented-OpenAPI-operation gate."""

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

DOC = "apps/backend/docs/openapi-v1/service-bot-openapi-contract.zh-CN.md"


class CheckOpenApiDocsTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "scripts").mkdir()
        shutil.copy(
            Path(__file__).with_name("check_openapi_docs.py"), self.root / "scripts"
        )
        self.write(
            DOC,
            "# Contract\n\n## 接口清单\n\n"
            "| Method | URL | 用途 |\n| --- | --- | --- |\n"
            "| GET | `/all` | list |\n"
            "| POST | `/{bot_id}/build-ignore` | ignore |\n"
            "| GET | `/{bot_id}/lifecycle` | lifecycle |\n"
            "| GET | `/{bot_id}/edit-lock` | lock |\n"
            "\n## Other\n\n| GET | `/not-a-table` | text |\n",
        )
        self.spec = {
            "paths": {
                "/openapi/v1/bots/all": {"get": {}},
                "/openapi/v1/bots/{bot_id}/build-ignore": {"post": {}},
                "/openapi/v1/bots/{bot_id}/lifecycle": {"get": {}},
                "/openapi/v1/bots/{bot_id}/edit-lock": {"get": {}},
            }
        }

    def write(self, filename, content):
        path = self.root / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def run_gate(self):
        spec = self.root / "spec.json"
        spec.write_text(json.dumps(self.spec), encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-I", "scripts/check_openapi_docs.py", "--spec", str(spec)],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_matching_docs_pass(self):
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Checked 4 documented operations", result.stdout)

    def test_missing_path_fails(self):
        del self.spec["paths"]["/openapi/v1/bots/{bot_id}/build-ignore"]
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "documented POST /openapi/v1/bots/{bot_id}/build-ignore is absent",
            result.stderr,
        )

    def test_wrong_method_fails(self):
        self.spec["paths"]["/openapi/v1/bots/{bot_id}/build-ignore"] = {"get": {}}
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "documented POST /openapi/v1/bots/{bot_id}/build-ignore is not an "
            "operation (spec has: get)",
            result.stderr,
        )

    def test_undocumented_spec_operation_fails(self):
        self.spec["paths"]["/openapi/v1/bots/{bot_id}/lifecycle/teleport"] = {
            "post": {}
        }
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "spec operation POST /openapi/v1/bots/{bot_id}/lifecycle/teleport "
            "is not documented",
            result.stderr,
        )

    def test_undocumented_extra_method_fails(self):
        self.spec["paths"]["/openapi/v1/bots/{bot_id}/build-ignore"] = {
            "post": {},
            "delete": {},
        }
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "spec operation DELETE /openapi/v1/bots/{bot_id}/build-ignore "
            "is not documented",
            result.stderr,
        )

    def test_missing_document_fails(self):
        (self.root / DOC).unlink()
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"{DOC}: document is missing", result.stderr)

    def test_fenced_example_is_not_an_operation(self):
        self.write(
            DOC,
            "# Contract\n\n## 接口清单\n\n"
            "| Method | URL | 用途 |\n| --- | --- | --- |\n"
            "| GET | `/all` | list |\n"
            "| POST | `/{bot_id}/build-ignore` | ignore |\n"
            "| GET | `/{bot_id}/lifecycle` | lifecycle |\n"
            "| GET | `/{bot_id}/edit-lock` | lock |\n"
            "\n```text\n| POST | `/ghost` | example only |\n```\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Checked 4 documented operations", result.stdout)

    def test_missing_section_fails(self):
        self.write(DOC, "# Contract\n\nNo table here.\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing section: ## 接口清单", result.stderr)

    def test_empty_section_fails(self):
        self.write(DOC, "# Contract\n\n## 接口清单\n\nNothing yet.\n")
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("no operations found under ## 接口清单", result.stderr)

    def test_duplicate_operation_fails(self):
        self.write(
            DOC,
            "# Contract\n\n## 接口清单\n\n"
            "| Method | URL | 用途 |\n| --- | --- | --- |\n"
            "| GET | `/all` | one |\n| GET | `/all` | two |\n",
        )
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "duplicate documented GET /openapi/v1/bots/all", result.stderr
        )

    def test_spec_without_paths_fails(self):
        self.spec = {}
        result = self.run_gate()
        self.assertEqual(result.returncode, 1)
        self.assertIn("OpenAPI spec has no paths", result.stderr)

    def test_unreadable_spec_exits_two(self):
        result = subprocess.run(
            [sys.executable, "-I", "scripts/check_openapi_docs.py", "--spec", "/no/such.json"],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("cannot read OpenAPI spec", result.stderr)


if __name__ == "__main__":
    unittest.main()
