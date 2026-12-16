"""Unit tests for service-Bot scale allowlist and CPU capacity policy."""

from __future__ import annotations

import logging
from unittest.mock import Mock

import pytest

from agentclaw.community.core.service_bot.errors import (
    ServiceBotScaleCapacityExceededError,
    ServiceBotScaleNotAllowedError,
)
from agentclaw.community.core.service_bot.services.scale_capacity_policy import (
    DEFAULT_SERVICE_BOT_INSTANCE_CPU,
    ScaleCapacityDecision,
    ScaleCapacityPolicy,
    parse_positive_cpu,
)
from agentclaw.community.core.user_list.models import UserListEntry
from agentclaw.community.core.user_list.server_managed import (
    SERVICE_BOT_SCALE_USER_LIST_TYPE,
)


def _entry(
    business_ext: str | None,
    *,
    bot_type: str = "service",
    entity_id: str = "bot-1:entity-1",
    env: str = "dev",
) -> UserListEntry:
    return UserListEntry(
        entity_id=entity_id,
        subject_type="bot",
        bot_type=bot_type,
        user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
        env=env,
        business_ext=business_ext,
    )


def _bot(
    *,
    bot_id: str = "bot-1",
    entity_id: str = "entity-1",
    owner_id: str = "owner-changed",
    ext: object = None,
) -> dict:
    return {
        "id": 10,
        "bot_id": bot_id,
        "entity_id": entity_id,
        "owner_id": owner_id,
        "bot_type": "service",
        "ext": ext,
    }


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (1, 1),
        (32, 32),
        ("8", 8),
        ("32c", 32),
        ("32C", 32),
        (" 16c ", 16),
        (0, None),
        (-4, None),
        (True, None),
        (False, None),
        (2.5, None),
        ("0", None),
        ("0c", None),
        ("-8", None),
        ("2.5", None),
        ("32gb", None),
        ("abc", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_positive_cpu(raw, expected):
    assert parse_positive_cpu(raw) == expected


def test_evaluate_allows_explicit_cpu_using_authoritative_entity_id_not_owner_id(caplog):
    repo = Mock()
    repo.get_entry.return_value = _entry('{"capacity": "32c"}', bot_type="service")
    policy = ScaleCapacityPolicy(repo)

    with caplog.at_level(logging.INFO):
        decision = policy.evaluate(
            bot=_bot(ext={"service_bot_config": {"cpu": "8C", "memory": "16"}}),
            target_count=4,
            env="dev",
        )

    assert decision == ScaleCapacityDecision(
        whitelist_entity_id="bot-1:entity-1",
        matched_bot_type="service",
        target_count=4,
        per_instance_cpu=8,
        cpu_source="bot_config",
        required_cpu=32,
        capacity_cpu=32,
    )
    repo.get_entry.assert_called_once_with(
        entity_id="bot-1:entity-1",
        user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
        env="dev",
        subject_type="bot",
        bot_types=("service", "all"),
    )
    assert "service_bot.scale_capacity.decision" in caplog.text
    assert "allowed=True" in caplog.text
    assert "reason=allowed" in caplog.text


def test_evaluate_falls_back_to_default_cpu_when_missing_or_none():
    repo = Mock()
    repo.get_entry.return_value = _entry('{"capacity": 16}', bot_type="all")
    policy = ScaleCapacityPolicy(repo)

    for ext in (
        None,
        "",
        "   ",
        {},
        {"service_bot_config": {}},
        {"service_bot_config": {"cpu": None}},
        "{}",
    ):
        decision = policy.evaluate(bot=_bot(ext=ext), target_count=3, env="dev")
        assert decision.per_instance_cpu == DEFAULT_SERVICE_BOT_INSTANCE_CPU == 2
        assert decision.cpu_source == "default"
        assert decision.required_cpu == 6
        assert decision.capacity_cpu == 16
        assert decision.matched_bot_type == "all"


def test_evaluate_rejects_not_in_whitelist():
    repo = Mock()
    repo.get_entry.return_value = None
    policy = ScaleCapacityPolicy(repo)

    with pytest.raises(ServiceBotScaleNotAllowedError) as exc_info:
        policy.evaluate(bot=_bot(), target_count=2, env="dev")
    assert exc_info.value.reason == "not_in_whitelist"


@pytest.mark.parametrize(
    ("business_ext", "expected_reason"),
    [
        (None, "invalid_business_ext"),
        ("", "invalid_business_ext"),
        ("   ", "invalid_business_ext"),
        ("not-json", "invalid_business_ext"),
        ("[]", "invalid_business_ext"),
        ("123", "invalid_business_ext"),
        ("{}", "invalid_capacity"),
        ('{"capacity": 0}', "invalid_capacity"),
        ('{"capacity": -8}', "invalid_capacity"),
        ('{"capacity": true}', "invalid_capacity"),
        ('{"capacity": 2.5}', "invalid_capacity"),
        ('{"capacity": "abc"}', "invalid_capacity"),
        ('{"capacity": "32gb"}', "invalid_capacity"),
    ],
)
def test_evaluate_rejects_invalid_business_ext_or_capacity(business_ext, expected_reason, caplog):
    repo = Mock()
    repo.get_entry.return_value = _entry(business_ext)
    policy = ScaleCapacityPolicy(repo)

    with caplog.at_level(logging.INFO):
        with pytest.raises(ServiceBotScaleNotAllowedError) as exc_info:
            policy.evaluate(bot=_bot(), target_count=2, env="dev")
    assert exc_info.value.reason == expected_reason
    assert f"reason={expected_reason}" in caplog.text


@pytest.mark.parametrize(
    "bad_ext",
    [
        {"service_bot_config": {"cpu": 0}},
        {"service_bot_config": {"cpu": -2}},
        {"service_bot_config": {"cpu": True}},
        {"service_bot_config": {"cpu": 2.5}},
        {"service_bot_config": {"cpu": ""}},
        {"service_bot_config": {"cpu": "abc"}},
        {"service_bot_config": {"cpu": "8gb"}},
        {"service_bot_config": "not-a-dict"},
        "broken-json",
        ["not-a-dict"],
    ],
)
def test_evaluate_fails_closed_on_invalid_explicit_bot_cpu_without_default_fallback(bad_ext):
    repo = Mock()
    repo.get_entry.return_value = _entry('{"capacity": 100}')
    policy = ScaleCapacityPolicy(repo)

    with pytest.raises(ServiceBotScaleNotAllowedError) as exc_info:
        policy.evaluate(bot=_bot(ext=bad_ext), target_count=1, env="dev")
    assert exc_info.value.reason == "invalid_bot_cpu"


def test_evaluate_rejects_when_required_cpu_exceeds_capacity():
    repo = Mock()
    repo.get_entry.return_value = _entry('{"capacity": 16}')
    policy = ScaleCapacityPolicy(repo)

    with pytest.raises(ServiceBotScaleCapacityExceededError) as exc_info:
        policy.evaluate(
            bot=_bot(ext={"service_bot_config": {"cpu": "8"}}),
            target_count=3,
            env="dev",
        )
    assert exc_info.value.reason == "capacity_exceeded"


def test_evaluate_fails_closed_on_db_error_and_does_not_leak_secrets(caplog):
    repo = Mock()
    repo.get_entry.side_effect = RuntimeError("db err with tok-secret-placeholder")
    policy = ScaleCapacityPolicy(repo)

    with caplog.at_level(logging.INFO):
        with pytest.raises(ServiceBotScaleNotAllowedError) as exc_info:
            policy.evaluate(bot=_bot(), target_count=2, env="dev")
    assert exc_info.value.reason == "whitelist_query_error"
    assert "tok-secret-placeholder" not in caplog.text
    assert "reason=whitelist_query_error" in caplog.text


def test_evaluate_rejects_missing_bot_identity_or_invalid_count():
    repo = Mock()
    policy = ScaleCapacityPolicy(repo)

    with pytest.raises(ServiceBotScaleNotAllowedError) as exc_identity:
        policy.evaluate(bot=_bot(entity_id=""), target_count=2, env="dev")
    assert exc_identity.value.reason == "invalid_bot_identity"

    with pytest.raises(ServiceBotScaleNotAllowedError) as exc_count:
        policy.evaluate(bot=_bot(), target_count=0, env="dev")
    assert exc_count.value.reason == "invalid_target_count"

    with pytest.raises(ServiceBotScaleNotAllowedError) as exc_bool:
        policy.evaluate(bot=_bot(), target_count=True, env="dev")  # type: ignore[arg-type]
    assert exc_bool.value.reason == "invalid_target_count"
    repo.get_entry.assert_not_called()
