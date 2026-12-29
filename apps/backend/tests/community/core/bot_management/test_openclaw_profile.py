"""OpenClaw variants are selected by name, not by accepting an image from the UI."""
from dataclasses import replace
from unittest.mock import Mock

import pytest

from agentclaw.community.core.bot_inventory.policies.combo_policy import assert_service_upgrade
from agentclaw.community.core.bot_management.create_context import (
    BotCreateContext, BotCreateDeploymentMode, BotCreateSpec,
)
from agentclaw.community.core.bot_management.create_flow import _prepare_create
from agentclaw.community.core.bot_management.engines.registry import resolve_baas_engine_bucket
from agentclaw.community.core.bot_management.errors import (
    BotCombinationUnsupportedError, BotTemplateInvalidError,
)
from agentclaw.community.core.devices.services.baas_template_resolver import (
    BaasTemplateResolveError, SystemConfigBaasTemplateResolver,
)
from agentclaw.community.core.workspace import runtime_identity

pytestmark = pytest.mark.unit
PROFILE = "openclaw_demo"
SPEC = BotCreateSpec(
    entity_id="staff_u1", engine_type="openclaw", bot_type="personal", bot_name="Demo",
    engine_properties={"template_type": PROFILE, "template_config": {}},
)
CONTEXT = BotCreateContext(deployment_mode=BotCreateDeploymentMode.CLOUD, space_kind="personal")


@pytest.fixture(autouse=True)
def profiles(monkeypatch):
    monkeypatch.setattr(runtime_identity, "_OPENCLAW_PROFILES", set())
    runtime_identity.register_openclaw_profile(PROFILE)


def prepare(spec, context=CONTEXT):
    return _prepare_create(spec=spec, context=context, bot_service=Mock())


def test_authorization_replay_keeps_profile_and_native_engine():
    spec = prepare(SPEC)
    assert spec.engine_type == "openclaw"
    assert spec.template_type == PROFILE
    assert spec.engine_properties == {} and spec.template_config is None
    assert prepare(spec) == spec
    assert resolve_baas_engine_bucket(engine_type="openclaw", template_type=None) == "openclaw"
    assert resolve_baas_engine_bucket(engine_type="hermes", template_type=PROFILE) == "hermes"


def test_profile_disallows_service_upgrade_without_changing_native_openclaw():
    assert assert_service_upgrade("openclaw").ok
    assert not assert_service_upgrade("openclaw", template_type=PROFILE).ok


def test_profile_rejects_overrides_and_non_personal_deployment():
    with pytest.raises(BotCombinationUnsupportedError):
        prepare(replace(SPEC, bot_type="service"))
    with pytest.raises(BotCombinationUnsupportedError):
        prepare(SPEC, replace(CONTEXT, deployment_mode=BotCreateDeploymentMode.LOCAL))
    with pytest.raises(BotCombinationUnsupportedError):
        prepare(replace(SPEC, engine_properties={"template_type": "openclaw_unknown", "template_config": {}}))
    with pytest.raises(BotTemplateInvalidError):
        prepare(replace(SPEC, engine_properties={
            "template_type": PROFILE, "template_config": {"template_uid": "untrusted"},
        }))
    with pytest.raises(BotTemplateInvalidError):
        prepare(replace(prepare(SPEC), template_config={"template_uid": "untrusted"}))


def test_template_is_dedicated_and_does_not_fall_back_to_plain_image():
    config = Mock()
    selectors = [{"engine": "openclaw", "template_uid": "plain"}]
    config.get_config.return_value = {
        "selectors": selectors,
        "templates": {
            "plain": {"template_uuid": "TEMPLATE-plain"},
            "variant": {"template_uuid": "TEMPLATE-variant"},
        },
    }
    resolver = SystemConfigBaasTemplateResolver(config)
    args = dict(env="pre", bot_type="personal", engine_type="openclaw", template_config=None)
    with pytest.raises(BaasTemplateResolveError, match="selector not configured"):
        resolver.resolve_template(template_type=PROFILE, **args)
    selectors.append({"engine": PROFILE, "bot_type": "personal", "template_uid": "variant"})
    assert resolver.resolve_template(template_type=PROFILE, **args).template_uuid == "TEMPLATE-variant"
    assert resolver.resolve_template(template_type=None, **args).template_uuid == "TEMPLATE-plain"
