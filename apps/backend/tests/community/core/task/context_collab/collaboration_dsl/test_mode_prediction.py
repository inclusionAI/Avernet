"""Consumer evidence for configured assistant selection and untrusted output."""

import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    RolloutIdentityPort,
    ExecutionIdentity,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.mode_prediction import (
    TodoModePredictor,
    SCHEMA,
    LEGACY_SCHEMA,
    parse_prediction,
)
from agentclaw.community.core.task.context_collab.runtime_logging import (
    new_runtime_logging,
)
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)


def make_predictor(value, run):
    configs = Mock(spec=TaskConfigRepositoryProtocol)
    configs.get_by_name.return_value = SimpleNamespace(
        config_type="set", config_value=json.dumps(value)
    )
    delivery = Mock(spec=OpenApiBotDeliveryPort)
    delivery.send_and_wait_async = AsyncMock(return_value=run)
    identities = Mock(spec=RolloutIdentityPort)
    identities.resolve.return_value = ExecutionIdentity(
        "assistant", "actual-owner", "online"
    )
    return (
        TodoModePredictor(configs, delivery, identities),
        configs,
        delivery,
        identities,
    )


@pytest.mark.asyncio
async def test_predictor_queries_config_resolves_random_bot_and_requests_skill(
    monkeypatch, caplog
):
    raw = {
        "schema": SCHEMA,
        "mode": "CollabModeOpen",
        "parameters": {
            "discussion_mode": "group",
            "min_participants": 1,
            "max_participants": 3,
            "completion": "quorum",
            "quorum": 2,
        },
    }
    predictor, configs, delivery, identities = make_predictor(
        ["bot-a", "bot-b"],
        {"status": "COMPLETED", "result": {"content": json.dumps(raw)}},
    )
    monkeypatch.setattr(
        "agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.mode_prediction.random.choice",
        lambda values: values[-1],
    )
    with caplog.at_level(logging.INFO, logger="start"):
        with new_runtime_logging():
            assert await predictor.predict("task objective", Mock()) == raw
    message = next(
        record.getMessage()
        for record in caplog.records
        if "mode_decision.assistant_result" in record.getMessage()
    )
    assert message.startswith("CONTEXT_COLLAB_NEW， ")
    logged = json.loads(message.split("fields=", 1)[1])
    assert logged["bot_id"] == "assistant"
    assert json.loads(logged["assistant_result"]) == raw
    assert (
        configs.get_by_name.call_args.kwargs["config_name"]
        == "context_collab_assistants"
    )
    assert identities.resolve.call_args.args[0].agent_id == "bot-b"
    sent = delivery.send_and_wait_async.call_args.kwargs
    assert sent["bot_id"] == "assistant:actual-owner"
    assert "context_collab_mode_predict" in sent["message"]
    assert "task objective" in sent["message"]
    assert sent["metadata"]["skill_name"] == "context_collab_mode_predict"


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [[], "bot-id", [1], [""]])
async def test_invalid_config_never_dispatches(value):
    predictor, _, delivery, _ = make_predictor(value, {})
    with pytest.raises(ValueError):
        await predictor.predict("objective", Mock())
    delivery.send_and_wait_async.assert_not_called()


@pytest.mark.parametrize(
    "result",
    [
        {"status": "FAILED", "result": {}},
        {"status": "COMPLETED", "result": "malformed"},
    ],
)
@pytest.mark.asyncio
async def test_bad_bot_run_is_not_a_valid_decision(result):
    predictor, _, delivery, _ = make_predictor(["assistant"], result)
    with pytest.raises(ValueError):
        await predictor.predict("objective", Mock())
    delivery.send_and_wait_async.assert_awaited_once()


def test_unknown_prediction_schema_fails_validation():
    with pytest.raises(ValueError):
        parse_prediction(
            {"schema": "context-collab/mode-prediction@unknown", "parameters": {}}
        )


@pytest.mark.parametrize(
    "parameters",
    [
        {"discussion_mode": "single", "min_participants": 4, "max_participants": 2},
        {
            "discussion_mode": "group",
            "min_participants": 1,
            "max_participants": 2,
            "completion": "quorum",
            "quorum": 3,
        },
    ],
)
def test_invalid_discussion_bounds(parameters):
    with pytest.raises(ValueError):
        parse_prediction(
            {"schema": SCHEMA, "mode": "CollabModeOpen", "parameters": parameters}
        )


def test_legacy_pending_template_prediction_normalizes_to_mode():
    legacy = {
        "schema": LEGACY_SCHEMA,
        "template_id": "relay_distributed",
        "parameters": {},
    }

    assert parse_prediction(legacy) == {
        "schema": SCHEMA,
        "mode": "CollabModeHandOff",
        "parameters": {},
    }


def test_distributed_prediction_accepts_bounded_relay_chain_budget():
    prediction = {
        "schema": SCHEMA,
        "mode": "CollabModeHandOff",
        "parameters": {
            "max_rollout_num": 1,
            "max_stages": 5,
            "stage_mode": ["single", "open"],
        },
    }

    assert parse_prediction(prediction) == prediction
