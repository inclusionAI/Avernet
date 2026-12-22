"""Real HTTP response models preserve safe failure details after a fresh read."""
import json

import pytest
from fastapi.testclient import TestClient

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.publishing import BotPublishRepositoryProtocol
from agentclaw.community.core.service_bot.services.publish_flow.publish_failure import from_progress
from agentclaw.community.utils.env_utils import get_current_env
from tests.community.endpoints.test_openapi_failed_publication_reset import (
    _ACTOR, _BOT, _ENTITY, seed_failed,
)
from tests.community.endpoints.test_openapi_service_publications import _HEADERS


@pytest.mark.parametrize("engine_preflight", [False, True])
def test_lifecycle_http_failure_is_durable_safe_and_current(app_with_testing_modules, world, engine_preflight):
    seed_failed(world, second_entity=False)
    bots = world.get(BotRepository)
    repo = world.get(BotPublishRepositoryProtocol)
    bot = bots.get_by_id_and_entity(_BOT, _ENTITY)
    row = repo.get_by_source_bot_and_version(bot["id"], 3, get_current_env())
    if engine_preflight:
        ext = {"restart": {"engine": "aicoding", "operation_id": "a" * 32, "status": "FAILED", "phase": "BACKING_UP", "message": "secret-value"}}
        status = "success"
        expected = "BACKUP_FAILED"
    else:
        ext = {"publish": {"online": 71}, "source_status": "online_pub", "error_message": "secret-value"}
        failure = from_progress({"failed_devices": [{"device_id": 3, "result_message": json.dumps({"exit_code": 1, "stderr": "rsync failed secret-value"})}]}, "online_pub", ext, 71)
        ext["failure"] = failure.model_dump(mode="json")
        status = "failed"
        expected = "FILE_SYNC_FAILED"
    repo.compare_and_set_status_with_ext(publish_id=row.id, source_status="failed", target_status=status, expected_ext=row.ext, ext=ext)
    with TestClient(app_with_testing_modules) as client:
        for _ in range(2):
            response = client.get(f"/openapi/v1/bots/{_BOT}/lifecycle", params={"user_id": _ACTOR, "entity_id": _ENTITY}, headers=_HEADERS)
            assert response.status_code == 200, response.text
            card = response.json()["data"]["items"][0]
            if engine_preflight:
                assert card["deployment"] is None
                assert card["ext"]["aicoding"]["restart"]["status"] == "FAILED"
                assert "快盘备份失败" in card["ext"]["aicoding"]["restart"]["message"]
            else:
                assert card["deployment"]["failure"]["code"] == expected
                assert card["deployment"]["error_message"] == card["deployment"]["failure"]["message"]
            assert card["internal_status"] == status
            assert "secret-value" not in response.text
