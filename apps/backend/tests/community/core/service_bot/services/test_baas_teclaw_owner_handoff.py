"""Historical TeClaw artifacts authorize as the live Owner on every delivery."""
from copy import deepcopy

import pytest

from agentclaw.community.core.service_bot.services.baas_service import BaasService


class _Response:
    def raise_for_status(self):
        pass

    def json(self):
        return {"code": 0, "data": {"bot_uuid": "runtime", "publish_id": 9}}


class _Http:
    def __init__(self):
        self.calls = []

    def post(self, path, **kwargs):
        self.calls.append((path, kwargs["json"]))
        return _Response()


@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize("stage", ["draft", "canary", "release", "eval", "eval-default"])
@pytest.mark.parametrize("stored_owner", ["old-owner", "intermediate-owner", None])
def test_historical_delivery_uses_live_owner_without_mutating_snapshot(operation, stage, stored_owner):
    svc = object.__new__(BaasService)
    svc._http = _Http()
    svc._tenant = "test"
    svc._default_ttl_minutes = 60
    artifact = {
        "engine_type": "teclaw", "version": 7,
        "engine_ext": {"bot_id": "bot", "stage": stage, "opaque": {"value": 1}},
        "resources": [{"store": "bot-data", "path": "staff_old-owner/bot/file"}],
        "skills": [{"name": "skill", "path": "frozen/v7"}],
        "engine_overrides": {"channels": {"dingtalk": {"enabled": True}}},
    }
    if stored_owner is not None:
        artifact["engine_ext"]["owner_id"] = stored_owner
    original = deepcopy(artifact)
    bot = {"bot_id": "bot", "entity_id": "old-owner", "owner_id": "new-owner"}
    kwargs = dict(bot=bot, owner_id="historical-operator", request_id="req",
                  config_artifact=artifact, template_uuid="template")
    if operation == "create":
        svc.create_teclaw_bot(**kwargs)
    else:
        svc.update_teclaw_bot(bot_uuid="runtime", **kwargs)
    path, payload = svc._http.calls[0]
    assert path == ("/api/v1/bots" if operation == "create" else "/api/v1/bots/runtime/update")
    delivered = payload["config"]["deploy_config"]["teclaw_bot_config"]
    expected = deepcopy(original)
    expected["engine_ext"]["owner_id"] = "new-owner"
    assert delivered == expected
    assert artifact == original
    assert payload["config"]["entity_id"] == "old-owner"
    assert payload["operator"] == "historical-operator"
    assert len(svc._http.calls) == 1


@pytest.mark.parametrize("artifact,bot", [
    ({"engine_type": "openclaw", "engine_ext": {"owner_id": "legacy"}}, {"owner_id": "new"}),
    ({"artifact": True}, {"owner_id": "new"}),
    ({"engine_type": "teclaw", "engine_ext": {"owner_id": "legacy"}}, {"entity_id": "old"}),
])
def test_legacy_incomplete_or_other_engine_payload_is_unchanged(artifact, bot):
    svc = object.__new__(BaasService)
    svc._default_ttl_minutes = 60
    original = deepcopy(artifact)
    payload = svc._build_teclaw_payload(bot, "operator", "req", artifact,
                                      template_uuid="template", device_count=1,
                                      ttl_in_minutes=None)
    assert payload["config"]["deploy_config"]["teclaw_bot_config"] == original
    assert artifact == original


def test_same_historical_version_uses_each_current_owner_on_redelivery():
    svc = object.__new__(BaasService)
    svc._http = _Http()
    svc._tenant = "test"
    svc._default_ttl_minutes = 60
    artifact = {
        "engine_type": "teclaw", "version": 7,
        "engine_ext": {"owner_id": "original-owner", "stage": "release"},
    }
    original = deepcopy(artifact)
    for current_owner in ("second-owner", "third-owner"):
        svc.update_teclaw_bot(
            bot_uuid="runtime",
            bot={"bot_id": "bot", "entity_id": "original-owner", "owner_id": current_owner},
            owner_id="operator", request_id=current_owner,
            config_artifact=artifact, template_uuid="template",
        )
    assert [
        body["config"]["deploy_config"]["teclaw_bot_config"]["engine_ext"]["owner_id"]
        for _, body in svc._http.calls
    ] == ["second-owner", "third-owner"]
    assert artifact == original
