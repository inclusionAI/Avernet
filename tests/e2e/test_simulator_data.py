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
    request.getfixturevalue.assert_called_once_with("golden_bot_path")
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
    request.getfixturevalue.assert_called_once_with("golden_bot_path")
    provider.reserve_context.assert_called_once_with(
        resource_registry, body["objective"]
    )
    provider.reserve_context.return_value.assert_called_once_with(result)


def test_context_reserved_before_lost_response(data, resource_registry):
    provider = Mock()
    request = Mock()
    request.getfixturevalue.return_value = "/openapi/v1/bots/owned"

    def post(method, route, *, body):
        if route.endswith("/initialize"):
            return {"space_id": 17}
        provider.reserve_context.assert_called_once_with(
            resource_registry, body["objective"]
        )
        raise TimeoutError

    with pytest.raises(TimeoutError):
        data.collaboration_context.__wrapped__(
            provider, None, request, resource_registry, Mock(staff_id="actor"), post
        )


def test_disabled_rule_uses_protected_baseline(data, resource_registry):
    request = Mock()
    request.getfixturevalue.return_value = "/openapi/v1/bots/owned"
    data.disabled_import_rule.__wrapped__(
        Mock(),
        None,
        request,
        resource_registry,
        Mock(staff_id="actor"),
        Mock(return_value={"space_id": 17}),
    )
    request.getfixturevalue.assert_called_once_with("golden_bot_path")


@pytest.mark.parametrize(
    ("snapshot", "runtime"),
    [
        (
            {"status": "ACTIVE", "is_ready": False, "device_id": "private"},
            "ACTIVE, is_ready=False",
        ),
        (TimeoutError("private"), "unavailable"),
    ],
)
def test_data_init_timeout_receipt(monkeypatch, snapshot, runtime):
    from avernet_e2e.recorder import E2ERecorder

    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "apps/backend/tests/e2e"))
    case = importlib.import_module("test_bot_metadata").test_bot_initialization
    recorder = E2ERecorder(case_id="BACKEND-INIT-001", layer="simulator")
    path = "/openapi/v1/bots/owned"
    api = Mock(
        side_effect=[
            {"status": "in_progress"},
            {"status": "pending_init"},
            {"status": "in_progress", "detail": "private"},
            snapshot,
        ]
    )

    def wait(probe, *, timeout, interval, desc):
        assert 450 < timeout <= 600
        assert interval == 3
        assert probe() == (False, "pending_init")
        assert probe() == (False, "in_progress")
        raise TimeoutError("private")

    with pytest.raises(TimeoutError) as exc:
        case(None, path, api, Mock(wait_until=wait), recorder)
    api.assert_called_with("GET", path + "/status")
    failure = recorder.assertions[-1]
    assert not failure.passed
    assert (
        f"in_progress -> pending_init -> in_progress, runtime={runtime}"
        in failure.actual
    )
    assert failure.actual in str(exc.value)
    assert "private" not in str(exc.value)
