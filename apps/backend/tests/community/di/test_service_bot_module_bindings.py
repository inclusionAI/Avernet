"""Service-Bot evaluation DI bindings used by the community runner."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from agentclaw.community.api.service_bot_eval import ServiceBotEvalServiceProtocol
from agentclaw.community.core.devices.repository.record import DeviceBindingRecord
from agentclaw.community.core.repository.protocols.devices import DeviceBindingRepository
from agentclaw.community.core.service_bot.services.bot_publish_service import BotPublishService
from agentclaw.community.core.service_bot.services.service_bot_eval_service import (
    ServiceBotEvalService,
)
from agentclaw.community.di import DeployProfile, build_injector


def test_service_bot_eval_protocol_exposes_the_concrete_service(test_injector) -> None:
    service = test_injector.get(ServiceBotEvalService)
    protocol = test_injector.get(ServiceBotEvalServiceProtocol)

    assert protocol is service


def _binding(binding_id: int, device_props: dict) -> DeviceBindingRecord:
    return DeviceBindingRecord(
        id=binding_id,
        entity_id="owner",
        entity_type="staff",
        device_id=f"DEVICE-{binding_id}",
        device_provider="baas",
        status="ACTIVE",
        env="dev",
        device_props=device_props,
        apply_reason="test",
        applied_by="u1",
        release_reason=None,
        released_by=None,
        released_at=None,
        last_alive_at=None,
        gmt_create=None,
        gmt_modified=None,
    )


def test_community_eval_lookup_keeps_legacy_main_but_never_guesses_an_explicit_target(monkeypatch):
    injector = build_injector(profile=DeployProfile.COMMUNITY)
    repository = injector.get(DeviceBindingRepository)
    props = {"AGENTCLAW_DEFAULT_TAG": "eval", "bot_id": "bot"}
    named = _binding(1, {**props, "env_name": "eval-test"})
    main = _binding(2, props)
    lookup = Mock(return_value=(2, [named, main]))
    monkeypatch.setattr(repository, "list_bindings", lookup)
    service = injector.get(BotPublishService)
    target = dict(bot_id="bot", owner_id="owner", default_tag="eval")

    assert service._find_eval_binding_by_default_tag(**target) is main
    assert service._find_eval_binding_by_default_tag(**target, eval_env_id="missing") is None
    assert lookup.call_count == 1


@pytest.mark.parametrize("profile", [DeployProfile.TEST, DeployProfile.SINGLEBOX])
def test_noop_eval_resolver_keeps_legacy_tag_lookup(profile, monkeypatch):
    injector = build_injector(profile=profile)
    repository = injector.get(DeviceBindingRepository)
    props = {"AGENTCLAW_DEFAULT_TAG": "eval", "bot_id": "bot"}
    main = _binding(2, props)
    monkeypatch.setattr(repository, "list_bindings", Mock(return_value=(1, [main])))
    service = injector.get(BotPublishService)

    assert (
        service._find_eval_binding_by_default_tag(
            bot_id="bot", owner_id="owner", default_tag="eval"
        )
        is main
    )
