"""Exercise the backend's public fixture contract without a cluster."""

import importlib
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture
def data(monkeypatch):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "apps/backend/tests/e2e"))
    return importlib.import_module("simulator_data")


def test_explicit_baselines_do_not_create_bots(data):
    request = Mock()
    legacy = {"SIM_TEST_TRACE_ID": "trace", "SIM_DISABLED_IMPORT_RULE_ID": "rule"}
    assert data.trace_id.__wrapped__(None, legacy.get, request, None, None) == "trace"
    assert (
        data.disabled_import_rule.__wrapped__(
            None, legacy.get, request, None, None, None
        )
        == "rule"
    )
    request.getfixturevalue.assert_not_called()


def test_trace_tracks_disposable_bot_before_cleanup(data, resource_registry):
    provider = Mock()
    request = Mock()
    request.getfixturevalue.return_value = "/openapi/v1/bots/new-bot"
    provider.trace.return_value = "trace"
    owner = Mock(staff_id="owner")
    assert (
        data.trace_id.__wrapped__(provider, None, request, resource_registry, owner)
        == "trace"
    )
    provider.trace.assert_called_once_with(resource_registry, "owner", "new-bot")


def test_context_is_created_for_the_current_actor_and_tracked(data, resource_registry):
    provider = Mock()
    request = Mock()
    request.getfixturevalue.return_value = "/openapi/v1/bots/owned"
    api = Mock(side_effect=[{"space_id": 17}, {"collab_context_id": "created"}])
    owner = Mock(staff_id="actor")
    result = data.collaboration_context.__wrapped__(
        provider, None, request, resource_registry, owner, api
    )
    assert result == "created"
    body = api.call_args.kwargs["body"]
    assert body["space"]["space_id"] == "17"
    assert body["principal_ref"]["principal_id"] == "actor"
    assert body["executor_ref"]["agent_id"] == "owned"
    provider.track_context.assert_called_once_with(
        resource_registry, result, body["objective"]
    )
