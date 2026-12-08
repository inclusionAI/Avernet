"""Real ASGI authorization and envelope tests for the shared device-retry ability."""
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.publishing import BotPublishRepositoryProtocol
from agentclaw.community.core.service_bot.baas_service_errors import BaasDeviceRetryError
from agentclaw.community.core.service_bot.services.publish_flow.errors import PublishFlowServiceError
from agentclaw.community.core.service_bot.services.publish_flow_service import PublishFlowService
from tests.community.endpoints.test_openapi_service_publications import _HEADERS, _OWNER, _seed_verifier

_BOT = "retry-bot"


def result(**changes):
    return {"publication_id": 1, "baas_publish_id": 81, "publish_id": 81,
            "requested": 2, "accepted_count": 1, "skipped_count": 1,
            "accepted": [{"record_id": 5, "device_uuid": "DEVICE-a", "publish_manual_retry_count": 1}],
            "skipped": [{"record_id": 6, "device_uuid": "DEVICE-b", "error_code": "MANUAL_RETRY_EXHAUSTED", "message": "budget exhausted"}],
            "max_manual_retries": 3, "coordination_status": "pending", **changes}


@pytest.fixture
def retry_api(app_with_testing_modules, world):
    _seed_verifier(world)
    bots = world.get(BotRepository)
    bot = bots.insert({"bot_id": _BOT, "bot_name": "Retry Bot", "owner_id": _OWNER,
        "entity_id": _OWNER, "entity_type": "user", "creator_id": _OWNER,
        "bot_type": "service", "status": "ACTIVE", "active_engine": "openclaw"})
    publication = world.get(BotPublishRepositoryProtocol).insert({
        "source_bot_pk": bot["id"], "source_bot_id": _BOT, "publish_bot_id": _BOT,
        "name": "Failed publication", "owner_id": _OWNER, "permission_owner": _OWNER,
        "status": "failed", "version": 1, "ext": {"source_status": "online_pub", "publish": {"online": 81}},
    })
    flow = world.get(PublishFlowService)
    retry = Mock(return_value=result(publication_id=publication.id))
    flow.retry_failed_devices = retry
    with TestClient(app_with_testing_modules, raise_server_exceptions=False) as client:
        yield client, retry, publication.id, world


def call(retry_api, *, body=None, publication_id=None, params=None, headers=None):
    client, _, pid, _ = retry_api
    return client.post(f"/openapi/v1/bots/{_BOT}/lifecycle/{pid if publication_id is None else publication_id}/devices/retry-failed",
        params={"user_id": _OWNER, "entity_id": _OWNER, **(params or {})},
        headers=_HEADERS if headers is None else headers, json=body)


def test_default_and_explicit_budget_reuse_trusted_actor(retry_api):
    for body, budget in [(None, 3), ({}, 3), ({"max_manual_retries": 1}, 1), ({"max_manual_retries": 10}, 10)]:
        response = call(retry_api, body=body, params={"operator": "forged", "tenant": "forged"})
        assert response.status_code == 200, response.text
        assert response.json()["code"] == 200000
        assert response.json()["data"]["accepted"][0]["device_uuid"] == "DEVICE-a"
        retry_api[1].assert_called_with(retry_api[2], operator=_OWNER, max_manual_retries=budget)


@pytest.mark.parametrize("body", [{"max_manual_retries": 0}, {"max_manual_retries": 11},
    {"max_manual_retries": True}, {"max_manual_retries": "3"}, {"tenant": "forged"}, {"operator": "forged"}])
def test_invalid_budget_or_body_identity_has_no_side_effect(retry_api, body):
    response = call(retry_api, body=body)
    assert response.status_code == 422
    retry_api[1].assert_not_called()


def test_foreign_publication_has_no_side_effect(retry_api):
    client, retry, _, world = retry_api
    bots = world.get(BotRepository)
    other = bots.insert({"bot_id": "other-bot", "bot_name": "Other", "owner_id": _OWNER,
        "entity_id": _OWNER, "entity_type": "user", "creator_id": _OWNER,
        "bot_type": "service", "status": "ACTIVE", "active_engine": "openclaw"})
    publication = world.get(BotPublishRepositoryProtocol).insert({"source_bot_pk": other["id"],
        "source_bot_id": "other-bot", "publish_bot_id": "other-bot", "name": "Other publication",
        "owner_id": _OWNER, "permission_owner": _OWNER, "status": "failed", "version": 1, "ext": {}})
    response = call(retry_api, publication_id=publication.id)
    assert response.status_code == 404
    assert response.json()["code"] == 404000
    retry.assert_not_called()


def test_principal_cannot_spoof_user(retry_api):
    response = call(retry_api, params={"user_id": "forged"})
    assert response.status_code == 403
    retry_api[1].assert_not_called()


def test_missing_principal_is_rejected(retry_api):
    assert call(retry_api, headers={}).status_code == 401
    retry_api[1].assert_not_called()


def test_coordination_failure_preserves_accepted_summary(retry_api):
    expected = result(coordination_status="failed")
    retry_api[1].return_value = expected
    response = call(retry_api)
    assert response.status_code == 409
    assert response.json()["code"] == 409000
    assert response.json()["data"] == expected
    assert "accepted" in response.json()["message"].lower()


@pytest.mark.parametrize("error,status", [(PublishFlowServiceError("no workflow"), 409),
    (BaasDeviceRetryError("PUBLISH_NOT_FOUND", 404), 404), (BaasDeviceRetryError("PUBLISH_TERMINAL", 409), 409),
    (BaasDeviceRetryError("token=never-log", 502), 502)])
def test_domain_errors_use_public_envelope_without_credentials(retry_api, error, status):
    retry_api[1].side_effect = error
    with patch("agentclaw.community.adapters.http.openapi_v1.service_publications.router.get_logger") as get_logger:
        response = call(retry_api)
    assert response.status_code == status, response.text
    assert response.json()["code"] == status * 1000
    assert "never-log" not in response.text
    logs = str(get_logger.return_value.method_calls)
    assert "never-log" not in logs
    assert "service_publication.device_retry.request" in logs
    assert "service_publication.device_retry.failed" in logs


def test_success_boundary_logs_identifiers_and_result_without_principal(retry_api):
    with patch("agentclaw.community.adapters.http.openapi_v1.service_publications.router.get_logger") as get_logger:
        response = call(retry_api)
    assert response.status_code == 200
    logs = str(get_logger.return_value.method_calls)
    assert "service_publication.device_retry.request" in logs
    assert "service_publication.device_retry.response" in logs
    assert "publication_id" in logs and "DEVICE-a" in logs and _BOT in logs
    assert _HEADERS["X-Avernet-Principal"] not in logs


def test_edit_lock_refuses_before_retry(retry_api):
    from types import SimpleNamespace
    from agentclaw.community.api.collaborator_lock_service import CollaboratorLockServiceProtocol
    locks = retry_api[3].get(CollaboratorLockServiceProtocol)
    locks.get_lock_info = Mock(return_value=SimpleNamespace(has_collaborators=True, lock=None))
    response = call(retry_api)
    assert response.status_code == 423, response.text
    retry_api[1].assert_not_called()


def test_app_without_addressed_bot_grant_is_refused(retry_api):
    import time
    import jwt
    from tests.community.endpoints.test_openapi_service_publications import _KEY
    now = int(time.time())
    principal = jwt.encode({"iss": "gateway", "aud": "backend", "iat": now, "exp": now + 300,
        "principals": [{"type": "app", "tenant": "teamclaw", "app": {
            "app_id": 575, "app_name": "ungranted", "owners": _OWNER, "tenant": "teamclaw"}}]},
        _KEY, algorithm="HS256")
    response = call(retry_api, headers={"X-Avernet-Principal": principal})
    assert response.status_code == 404, response.text
    retry_api[1].assert_not_called()


def test_schema_documents_strict_optional_budget_and_identity_queries(retry_api):
    document = retry_api[0].app.openapi()
    operation = document["paths"]["/openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/devices/retry-failed"]["post"]
    assert operation["requestBody"].get("required") is not True
    schema = document["components"]["schemas"]["LifecycleDeviceRetryRequest"]
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) == {"max_manual_retries"}
    budget = schema["properties"]["max_manual_retries"]
    assert (budget["default"], budget["minimum"], budget["maximum"]) == (3, 1, 10)
    params = {row["name"] for row in operation["parameters"]}
    assert {"bot_id", "publication_id", "user_id", "entity_id"} <= params
    assert "423" in operation["responses"]


def test_failed_device_retry_is_exposed_only_through_public_lifecycle(retry_api):
    client, retry, publication_id, _ = retry_api
    paths = {path for path in client.app.openapi()["paths"] if path.endswith("/devices/retry-failed")}
    assert paths == {"/openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/devices/retry-failed"}
    response = client.post(
        f"/api/service-bot/publish/{publication_id}/devices/retry-failed",
        headers=_HEADERS,
    )
    assert response.status_code == 404
    retry.assert_not_called()
