"""Contract tests for the BCN OpenAPI V1 State Machine Run surface."""

import sys
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator


BCS_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_ROOT = BCS_ROOT / "api-contracts" / "v1"
sys.path.insert(0, str(BCS_ROOT))

from scripts.validate_openapi_contract import load_contract, validate_contract  # noqa: E402


RERUN_PATH = "/api/v1/collaboration/state-machine-runs/{run_id}/reruns"
RUN_PATH = "/api/v1/collaboration/state-machine-runs/{run_id}"


def _contract():
    return load_contract(CONTRACT_ROOT, entrypoint="internal.yaml")


def test_rerun_operation_declares_empty_request_and_create_replay_responses() -> None:
    operation = _contract()["paths"][RERUN_PATH]["post"]

    assert "requestBody" not in operation
    assert operation["x-avernet-security"] == {"user": "required"}
    assert "failed" in operation["summary"].lower()
    assert "failed" in operation["description"].lower()
    assert {"200", "201", "400", "401", "403", "404", "409", "500"} == set(
        operation["responses"]
    )

    for status in ["200", "201"]:
        response = operation["responses"][status]["content"]["application/json"][
            "schema"
        ]
        payload = response["properties"]["data"]
        assert payload["required"] == ["run", "nodes", "idempotent_replay"]
        assert payload["properties"]["idempotent_replay"] == {"type": "boolean"}


def test_run_response_declares_optional_rerun_lineage_and_activation() -> None:
    response = _contract()["paths"][RUN_PATH]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]
    run = response["properties"]["data"]["properties"]["run"]

    assert run["additionalProperties"] is False
    assert "root_run_id" not in run["required"]
    assert "rerun_of" not in run["required"]
    assert "session_activation_count" not in run["required"]
    assert run["properties"]["root_run_id"] == {"type": "string", "minLength": 1}
    assert run["properties"]["rerun_of"] == {"type": "string", "minLength": 1}
    assert run["properties"]["session_activation_count"] == {
        "type": "integer",
        "minimum": 1,
    }


def test_internal_state_machine_contract_is_valid() -> None:
    assert validate_contract(
        _contract(),
        path_prefix="/api/v1/collaboration/",
    ) == []


def test_cancel_documents_the_chat_publication_conflict() -> None:
    operation = _contract()["paths"][RUN_PATH + "/cancel"]["post"]
    assert "409" in operation["responses"]
    assert "publication" in operation["description"]
    assert "original creator Bot" in operation["description"]


def test_native_creator_queries_only_project_owned_run_facts() -> None:
    contract = yaml.safe_load(
        (BCS_ROOT / "api-contracts/collaboration-creator/v1.yaml").read_text()
    )
    assert contract["security"] == [{"BotToken": []}, {"BotTokenHeader": []}]
    for path, operation in contract["paths"].items():
        assert list(operation) == ["get"]
        assert "requestBody" not in operation["get"]
        assert "security" not in operation["get"]
        if path == "/sessions/{session_id}/state-machine-permission":
            assert {"200", "400", "401", "500"} <= set(operation["get"]["responses"])
        else:
            assert {"200", "401", "403", "404", "500"} <= set(operation["get"]["responses"])
        assert "/api/v1/collaboration" + path not in _contract()["paths"]

    schemas = contract["components"]["schemas"]
    result = Draft202012Validator(schemas["CreatorRunResult"])
    receipt = Draft202012Validator(schemas["CreatorSubmission"])
    scope = {"run_id": "sm-run", "group_id": "group", "session_id": "chat"}
    notice = dict(
        scope, creator_bot_id="bot", status="failed", reason="human_timeout",
        workflow="Review", node_id="review", attempt=0, completed_nodes=[],
    )
    result.validate(notice)
    result.validate(dict(notice, status="aborted", reason="user_aborted", node_id=None, attempt=None))
    result.validate(dict(notice, reason="publication_failed", node_id=None, attempt=None))
    assert not result.is_valid(dict(notice, reason="user_aborted"))
    assert not result.is_valid(dict(notice, reason="startup_failed"))
    assert not result.is_valid(dict(notice, attempt=-1))
    run = dict(scope, created_by="bot")
    receipt.validate({"run": run})
    receipt.validate({"run": dict(run, completed=True)})
    assert not receipt.is_valid({"run": dict(run, completed=False)})
    assert not receipt.is_valid({"run": dict(run, completed=1)})
    for key in ("input", "output", "error", "artifact", "submission_id", "nodes"):
        assert not result.is_valid({**notice, key: "sentinel"})
        assert not receipt.is_valid({"run": {**run, key: "sentinel"}})


def test_launch_rejection_and_creator_lookup_share_the_original_uuid4() -> None:
    contract = yaml.safe_load((BCS_ROOT / "api-contracts/collaboration-creator/v1.yaml").read_text())
    operation = contract["paths"]["/state-machine-runs/{run_id}/submissions/{submission_id}"]["get"]
    description = operation["description"]
    assert "POST /sessions/{session_id}/state-machine-runs" in description
    assert "rejected_submission_id" in description
    assert "input.submission_id exactly" in description
    assert "unconfirmed, even on a 4xx" in description
    validator = Draft202012Validator(operation["parameters"][1]["schema"])
    validator.validate("cec4c251c6b44d56b12872c126c7063b")
    validator.validate("cec4c251-c6b4-4d56-b128-72c126c7063b")
    validator.validate("CEC4C251-C6B4-4D56-B128-72C126C7063B")
    assert not validator.is_valid("cec4c251-c6b4-1d56-b128-72c126c7063b")
    assert not validator.is_valid("cec4c251c6b44d56712872c126c7063b")
    assert not validator.is_valid("invalid")


def test_permission_only_extends_the_active_slot_with_a_minimal_attempt() -> None:
    contract = yaml.safe_load((BCS_ROOT / "api-contracts/collaboration-creator/v1.yaml").read_text())
    response = contract["paths"]["/sessions/{session_id}/state-machine-permission"]["get"]["responses"]["200"]
    assert response["content"]["application/json"]["schema"]["$ref"] == "#/components/schemas/SessionPermission"
    permission = Draft202012Validator(contract["components"]["schemas"]["SessionPermission"])
    base = dict(session_id="chat", group_id="group", caller_bot_id="bot", group_owner_bot_id="bot",
                policy_version="session_state_machine_v1", group_strategy="chat", message="busy",
                allowed=False, reason_code="state_machine_run_active")
    node = dict(node_id="collect", attempt=0)
    busy = dict(base, active_run_id="run")
    permission.validate(busy)
    permission.validate(dict(busy, active_creator_node=node))
    assert not permission.is_valid(dict(base, active_creator_node=node))
    assert not permission.is_valid(dict(busy, reason_code="caller_not_group_owner", active_creator_node=node))
    for invalid in (dict(node, attempt=-1), dict(node, attempt=False), dict(node, artifact="secret"), {}):
        assert not permission.is_valid(dict(busy, active_creator_node=invalid))
