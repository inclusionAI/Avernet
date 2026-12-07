"""Public extension schema and wire examples; these are not runner/host tests."""

import json
import re
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator


ROOT = Path(__file__).resolve().parents[4]
PUBLICATION_SPEC = ROOT / "apps/bcs/specs/2026-12-01-group-a2a-publication"
EXTENSION_ASSETS = ROOT / "apps/bcs/assets/group-a2a"
URI_PREFIX = "https://github.com/inclusionAI/Avernet/blob/dev/"


def extension(name):
    spec = EXTENSION_ASSETS / f"{name}.v1.md"
    schema_file = EXTENSION_ASSETS / f"{name}.v1.schema.json"
    schema = json.loads(schema_file.read_text())
    Draft202012Validator.check_schema(schema)
    assert schema["$id"] == URI_PREFIX + str(schema_file.relative_to(ROOT))
    uri = URI_PREFIX + str(spec.relative_to(ROOT))
    assert f"`{uri}`" in spec.read_text()
    return uri, Draft202012Validator(schema)


def test_send_and_list_examples_match_the_advertised_contracts():
    caller_uri, caller = extension("group-caller")
    progress_uri, progress = extension("call-metadata")
    examples = (EXTENSION_ASSETS / "group-caller.v1.md").read_text()
    send_headers, list_headers = re.findall(r"```http\n(.*?)\n```", examples, re.S)
    assert f"A2A-Extensions: {caller_uri}, {progress_uri}" in send_headers
    assert f"A2A-Extensions: {caller_uri}" in list_headers and progress_uri not in list_headers
    request = json.loads(re.search(r"```json\n(.*?)\n```", examples, re.S)[1])
    metadata = request["metadata"]
    caller.validate(metadata[caller_uri])
    progress.validate(metadata)
    assert metadata["includeProgress"] is True
    assert metadata[caller_uri]["caller"]["id"] == "order-service"
    assert not {"caller", "includeProgress", "tenant", "sessionId"}.intersection(request)
    params = json.loads(list_headers.split("BCS-Group-Caller-Params: ")[1])
    caller.validate(params)
    assert params["caller"]["id"] == metadata[caller_uri]["caller"]["id"]


@pytest.mark.parametrize("value", [None, "old-string", {}, {"name": "no ID"},
                                   {"id": " "}, {"id": 1}, {"id": "app", "name": None}])
def test_ambiguous_or_incomplete_caller_is_not_an_identity(value):
    _, schema = extension("group-caller")
    assert not schema.is_valid({"caller": value})
    assert not schema.is_valid({})


@pytest.mark.parametrize(("metadata", "valid"), [({}, True), ({"includeProgress": False}, True),
                         ({"includeProgress": True}, True), ({"includeProgress": 1}, False),
                         ({"includeProgress": "true"}, False), ({"includeProgress": None}, False)])
def test_progress_is_an_optional_strict_boolean(metadata, valid):
    _, schema = extension("call-metadata")
    assert schema.schema["properties"]["includeProgress"]["default"] is False
    assert schema.is_valid(metadata) == valid


def test_no_executor_example_is_a_typed_http_error_not_a_fake_task():
    spec = (PUBLICATION_SPEC / "spec.md").read_text()
    payloads = [json.loads(body) for body in re.findall(r"```json\n(.*?)\n```", spec, re.S)]
    error, = (p["error"] for p in payloads if "error" in p and p["error"]["code"] == 503)
    assert error["status"] == "UNAVAILABLE" and error["message"]
    detail, = error["details"]
    assert detail == {"@type": "type.googleapis.com/google.rpc.ErrorInfo",
                      "reason": "GROUP_EXECUTION_NOT_CONFIGURED", "domain": "bcs.avernet.com"}
    assert not {"taskId", "contextId"}.intersection(detail.get("metadata", {}))
