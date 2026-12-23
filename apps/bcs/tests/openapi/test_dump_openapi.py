"""Tests for the deterministic BCN OpenAPI JSON export."""

import json
import sys
import tempfile
import unittest
from pathlib import Path


BCS_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_ROOT = BCS_ROOT / "api-contracts" / "v1"
sys.path.insert(0, str(BCS_ROOT))

from scripts.dump_openapi import dump_contract  # noqa: E402


HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
COLLABORATION_TAGS = [
    "Collaboration / Users",
    "Authentication",
    "Collaboration / Bots",
    "Collaboration / Friendships",
    "Collaboration / Groups",
    "Collaboration / Sessions",
    "Collaboration / Register",
    "Collaboration / Invitations",
    "Collaboration / Invite Codes",
    "Collaboration / Channels",
    "Collaboration / Event Subscriptions",
]


def _references(value: object):
    if isinstance(value, list):
        for item in value:
            yield from _references(item)
    elif isinstance(value, dict):
        if "$ref" in value:
            yield value["$ref"]
        for item in value.values():
            yield from _references(item)


class DumpOpenApiTests(unittest.TestCase):
    def test_dump_contract_writes_a_deterministic_self_contained_document(self) -> None:
        """Catches a non-deterministic, incomplete, or wrongly scoped Gateway artifact."""
        with tempfile.TemporaryDirectory() as directory:
            first_output = Path(directory) / "first.json"
            second_output = Path(directory) / "second.json"

            self.assertEqual(
                dump_contract(CONTRACT_ROOT, first_output),
                first_output,
            )
            dump_contract(CONTRACT_ROOT, second_output)

            self.assertEqual(
                first_output.read_bytes(),
                second_output.read_bytes(),
            )
            contract = json.loads(first_output.read_text(encoding="utf-8"))

        self.assertEqual(contract["openapi"], "3.1.0")
        operations = [
            (method, path)
            for path, path_item in contract["paths"].items()
            for method in path_item
            if method.lower() in HTTP_METHODS
        ]
        # 83 minus the six retired V1 friendship operations (retire-legacy-friendship spec §2.1),
        # including the two dedicated Owner-only bot policy sub-resource operations.
        self.assertEqual(len(operations), 77)
        collection = contract["paths"][
            "/openapi/v1/collaboration/sessions/{session_id}/collect"
        ]
        self.assertEqual(set(collection), {"post", "delete"})
        self.assertTrue(
            all(
                path.startswith("/openapi/v1/collaboration/")
                or path.startswith("/openapi/v1/auth/")
                for _, path in operations
            )
        )
        self.assertTrue(all(reference.startswith("#/") for reference in _references(contract)))

        self.assertEqual(
            [tag["name"] for tag in contract["tags"]],
            COLLABORATION_TAGS + ["Group Context"],
        )
        operation_tags = [
            operation.get("tags")
            for path_item in contract["paths"].values()
            for method, operation in path_item.items()
            if method.lower() in HTTP_METHODS
        ]
        self.assertTrue(all(len(tags or []) == 1 for tags in operation_tags))
        self.assertEqual(
            {tags[0] for tags in operation_tags},
            set(COLLABORATION_TAGS + ["Group Context"]),
        )

    def test_dump_internal_contract_writes_only_internal_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "internal.json"

            self.assertEqual(
                dump_contract(
                    CONTRACT_ROOT,
                    output,
                    entrypoint="internal.yaml",
                    path_prefix="/api/v1/collaboration/",
                ),
                output,
            )
            contract = json.loads(output.read_text(encoding="utf-8"))

        operations = [
            (method, path)
            for path, path_item in contract["paths"].items()
            for method in path_item
            if method.lower() in HTTP_METHODS
        ]
        # 40 existing internal operations plus three directed relationship operations.
        self.assertEqual(len(operations), 43)
        self.assertTrue(
            all(path.startswith("/api/v1/collaboration/") for _, path in operations)
        )
        self.assertIn(
            "/api/v1/collaboration/sessions/{session_id}/files",
            contract["paths"],
        )
        self.assertIn(
            "/api/v1/collaboration/bots/{bot_id}/candidates/search",
            contract["paths"],
        )
        self.assertIn("/api/v1/collaboration/templates", contract["paths"])
        self.assertIn(
            "/api/v1/collaboration/templates/{template_id}",
            contract["paths"],
        )
