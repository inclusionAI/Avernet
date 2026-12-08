"""Registered wire coverage for the failed-device retry lifecycle endpoint."""
from agentclaw.community.api.service_publication_facade import ServicePublicationFacadeProtocol
from tests.community.endpoints.test_openapi_service_publications import _HEADERS, _OWNER, _seed_verifier
from tests.community.factories.bot_collaborator import make_bot
from tests.community.framework import CaseInput, ExpectError, ExpectSuccess, bind_overrides, endpoint_test

_PATH = "/openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/devices/retry-failed"


def _seed(world):
    _seed_verifier(world)
    make_bot(world, bot_id="device-retry-bot", owner_id=_OWNER)
    def retry(_self, bot_id, publication_id, *, actor_id, owner_id, max_manual_retries):
        return {"bot_id": bot_id, "publication_id": publication_id,
                "operator": actor_id, "max_manual_retries": max_manual_retries,
                "accepted_count": 1, "coordination_status": "pending"}
    bind_overrides(world, ServicePublicationFacadeProtocol, {"retry_failed_devices": retry})


@endpoint_test(method="POST", path=_PATH, scenario="openapi_device_retry_default_budget",
    input=CaseInput(path_params={"bot_id": "device-retry-bot", "publication_id": 7},
                    query_params={"user_id": _OWNER}, headers=_HEADERS),
    seed=_seed,
    expect=ExpectSuccess(json_contains={"code": 200000, "data": {
        "bot_id": "device-retry-bot", "publication_id": 7, "operator": _OWNER,
        "max_manual_retries": 3, "accepted_count": 1, "coordination_status": "pending"}}))
def openapi_device_retry_default_budget():
    """The actual wire carries the authorized actor and default budget to the facade."""


@endpoint_test(method="POST", path=_PATH, scenario="openapi_device_retry_rejects_actor_override",
    input=CaseInput(path_params={"bot_id": "device-retry-bot", "publication_id": 7},
                    query_params={"user_id": _OWNER}, headers=_HEADERS,
                    json_body={"operator": "forged"}),
    seed=_seed, expect=ExpectError(status=422))
def openapi_device_retry_rejects_actor_override():
    """The request DTO cannot impersonate another operator."""
