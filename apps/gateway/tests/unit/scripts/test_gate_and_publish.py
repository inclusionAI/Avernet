"""Tests for the gate-and-publish helper."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_SCRIPT = (
    Path(__file__).resolve().parents[3] / "scripts" / "gate_and_publish_openapi.py"
)
_spec = importlib.util.spec_from_file_location("gate_and_publish_openapi", _SCRIPT)
assert _spec is not None and _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
gate = _mod.gate
main = _mod.main

_BCN_ARTIFACT = (
    Path(__file__).resolve().parents[3] / "configs" / "schemas" / "bcn.openapi.json"
)
_BCN_INTERNAL_ARTIFACT = (
    Path(__file__).resolve().parents[3]
    / "configs"
    / "schemas"
    / "bcn.internal.openapi.json"
)


def _write(path: Path, paths: dict[str, object]) -> None:
    path.write_text(json.dumps({"openapi": "3.1.0", "paths": paths}), encoding="utf-8")


def test_gate_passes_on_additive(tmp_path: Path) -> None:
    published = tmp_path / "pub.json"
    candidate = tmp_path / "cand.json"
    _write(published, {"/openapi/v1/bots": {"get": {}}})
    _write(candidate, {"/openapi/v1/bots": {"get": {}, "post": {}}})
    assert gate(published, candidate, allow_breaking=False) == []


def test_gate_blocks_breaking(tmp_path: Path) -> None:
    published = tmp_path / "pub.json"
    candidate = tmp_path / "cand.json"
    _write(published, {"/openapi/v1/bots": {"get": {}, "post": {}}})
    _write(candidate, {"/openapi/v1/bots": {"get": {}}})
    with pytest.raises(SystemExit) as exc:
        gate(published, candidate, allow_breaking=False)
    assert exc.value.code == 1


def test_allow_breaking_overrides(tmp_path: Path) -> None:
    published = tmp_path / "pub.json"
    candidate = tmp_path / "cand.json"
    _write(published, {"/openapi/v1/bots": {"get": {}, "post": {}}})
    _write(candidate, {"/openapi/v1/bots": {"get": {}}})
    breaks = gate(published, candidate, allow_breaking=True)
    assert breaks  # reported but not blocking


def test_missing_published_treated_as_empty(tmp_path: Path) -> None:
    published = tmp_path / "absent.json"
    candidate = tmp_path / "cand.json"
    _write(candidate, {"/openapi/v1/bots": {"get": {}}})
    assert gate(published, candidate, allow_breaking=False) == []


def test_main_publishes_on_pass(tmp_path: Path) -> None:
    published = tmp_path / "pub.json"
    candidate = tmp_path / "cand.json"
    _write(published, {"/openapi/v1/bots": {"get": {}}})
    _write(candidate, {"/openapi/v1/bots": {"get": {}, "post": {}}})
    assert main([str(published), str(candidate)]) == 0
    assert (
        json.loads(published.read_text())["paths"]
        == json.loads(candidate.read_text())["paths"]
    )


def test_checked_in_bcn_artifacts_split_public_and_internal_operations() -> None:
    public_document = json.loads(_BCN_ARTIFACT.read_text(encoding="utf-8"))
    internal_document = json.loads(_BCN_INTERNAL_ARTIFACT.read_text(encoding="utf-8"))
    methods = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
    public_operations = sum(
        len(methods.intersection(item)) for item in public_document["paths"].values()
    )
    internal_operations = sum(
        len(methods.intersection(item)) for item in internal_document["paths"].values()
    )

    assert public_document["openapi"] == "3.1.0"
    assert internal_document["openapi"] == "3.1.0"
    assert public_operations == 75
    assert internal_operations == 25
    assert public_operations + internal_operations == 100
    agent_self_path = "/api/v1/collaboration/agents/me"
    assert set(internal_document["paths"][agent_self_path]) == {"get"}
    assert agent_self_path.replace("/api/", "/openapi/") not in public_document["paths"]
    assert (
        "get"
        in public_document["paths"][
            "/openapi/v1/collaboration/channels/conversations/by-session"
        ]
    )
    assert all(
        path.startswith("/openapi/v1/collaboration/")
        or path.startswith("/openapi/v1/auth/")
        for path in public_document["paths"]
    )
    assert all(
        path.startswith("/api/v1/collaboration/") for path in internal_document["paths"]
    )

    assert (
        "post"
        in public_document["paths"][
            "/openapi/v1/collaboration/sessions/{session_id}/token"
        ]
    )
    collection = public_document["paths"][
        "/openapi/v1/collaboration/sessions/{session_id}/collect"
    ]
    assert set(collection) == {"delete", "post"}
    for operation in collection.values():
        assert operation["x-avernet-security"] == {
            "user": "required",
            "app": "required",
        }
    websocket = public_document["paths"]["/openapi/v1/collaboration/messages/ws"]["get"]
    assert websocket["x-avernet-protocol"] == "websocket"
    assert websocket["x-avernet-security"] == {}
    assert (
        "get"
        in public_document["paths"][
            "/openapi/v1/collaboration/bots/{bot_id}/candidates"
        ]
    )
    assert (
        "post"
        in public_document["paths"][
            "/openapi/v1/collaboration/friend-connections/requests"
        ]
    )
    assert (
        "delete"
        in public_document["paths"]["/openapi/v1/collaboration/friend-connections"]
    )
    assert (
        "/openapi/v1/collaboration/sessions/{session_id}/files/{file_id}/content"
        not in public_document["paths"]
    )

    candidate_search = internal_document["paths"][
        "/api/v1/collaboration/bots/{bot_id}/candidates/search"
    ]["get"]
    assert candidate_search["x-avernet-security"] == {
        "user": "optional",
        "app": "optional",
        "bot": "optional",
    }
    provider_path = "/api/v1/collaboration/providers/by-slug/{slug}"
    assert set(internal_document["paths"][provider_path]) == {"get"}
    provider = internal_document["paths"][provider_path]["get"]
    assert provider["operationId"] == "get_provider_by_slug"
    assert provider["security"] == []
    assert provider["x-avernet-security"] == {}
    assert provider["x-avernet-raw-response"] is True
    assert provider_path not in public_document["paths"]
    rerun_path = "/api/v1/collaboration/state-machine-runs/{run_id}/reruns"
    assert set(internal_document["paths"][rerun_path]) == {"post"}
    assert rerun_path not in public_document["paths"]
    assert (
        "put"
        in internal_document["paths"][
            "/api/v1/collaboration/sessions/{session_id}/files/{file_id}/content"
        ]
    )
    assert (
        "post"
        in internal_document["paths"]["/api/v1/collaboration/definitions/validate"]
    )
    assert (
        "/api/v1/collaboration/bots/{bot_id}/candidates"
        not in internal_document["paths"]
    )
