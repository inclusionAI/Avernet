"""Only the evaluation selector crosses the public boundary, never raw target credentials."""

from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from agentclaw.community.adapters.http.openapi_v1.service_eval.schemas import (
    ServiceBotStandardEvalEnvironmentCreateForm,
)
from agentclaw.community.core.service_bot.services.bot_publish_service import (
    BotPublishService,
)
from agentclaw.community.core.service_bot.services.standard_eval_snapshots import (
    public_standard_environment,
)


def test_public_eval_environment_selector_and_snapshot():
    data = ServiceBotStandardEvalEnvironmentCreateForm(
        env_name="eval-test", instance_count=3
    )
    assert data.env_name == "eval-test" and data.instance_count == 3
    with pytest.raises(ValidationError):
        ServiceBotStandardEvalEnvironmentCreateForm(eval_env_id="client")
    result = public_standard_environment(
        {
            **data.model_dump(),
            "eval_env_id": "id",
            "bot_uuid": "hidden",
            "binding_id": 42,
            "ready_instance_count": 2,
        }
    )
    assert result["eval_env_id"] == "id" and result["ready_instance_count"] == 2
    assert "bot_uuid" not in result and "binding_id" not in result


def test_eval_stage_never_falls_back_on_miss():
    service = object.__new__(BotPublishService)
    resolver = MagicMock()
    service._eval_resolver_provider = lambda: resolver
    service._device_binding_repo = MagicMock()
    resolver.resolve_eval_binding.return_value = None
    assert (
        service._find_eval_binding_by_default_tag(
            bot_id="bot", owner_id="owner", default_tag="eval", eval_env_id="old"
        )
        is None
    )
    assert resolver.resolve_eval_binding.call_args.kwargs["eval_env_id"] == "old"
    service._device_binding_repo.list_bindings.assert_not_called()
