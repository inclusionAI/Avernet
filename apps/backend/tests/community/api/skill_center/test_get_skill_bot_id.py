"""``GET /api/skills/{skill_id}`` reports the Bot that owns the skill."""

from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector, Module

from agentclaw.community.adapters.http.skill_center.skills_asset_routes import (
    router as skills_asset_router,
)
from agentclaw.community.api.skill_service_factory import SkillServiceFactoryProtocol

pytestmark = pytest.mark.unit


def _skill(**overrides):
    skill = {
        "id": 42,
        "name": "report-writer",
        "description": "Writes reports",
        "git_path": "local://skills-local/report-writer",
        "link_name": "report-writer",
        "category": "general",
        "tags": "[]",
        "input_schema": None,
        "output_schema": None,
        "is_public": False,
        "is_builtin": False,
        "user_id": "u1",
        "bolt_id": "bot-7",
        "gmt_created": "2026-01-01 00:00:00",
        "gmt_modified": "2026-01-02 00:00:00",
    }
    skill.update(overrides)
    return skill


def _client(service):
    factory = MagicMock()
    factory.create.return_value = service

    class _Bindings(Module):
        def configure(self, binder):
            binder.bind(SkillServiceFactoryProtocol, to=factory)

    app = FastAPI()
    app.include_router(skills_asset_router)
    attach_injector(app, Injector([_Bindings()]))
    return TestClient(app)


def test_get_skill_by_numeric_id_returns_owning_bot_id():
    service = MagicMock()
    service.get_skill.return_value = _skill()

    response = _client(service).get("/api/skills/42")

    assert response.status_code == 200
    assert response.json()["data"]["bot_id"] == "bot-7"
    service.get_skill.assert_called_once_with("42", user_id=None)
    service.get_skill_by_link_name.assert_not_called()


def test_get_skill_by_link_name_returns_owning_bot_id():
    service = MagicMock()
    service.get_skill_by_link_name.return_value = _skill()

    response = _client(service).get("/api/skills/report-writer")

    assert response.status_code == 200
    assert response.json()["data"]["bot_id"] == "bot-7"
    service.get_skill.assert_not_called()
    service.get_skill_by_link_name.assert_called_once_with("report-writer")


@pytest.mark.parametrize("stored_bot_id", ["default", None, ""])
def test_get_skill_on_default_bot_returns_default(stored_bot_id):
    service = MagicMock()
    service.get_skill.return_value = _skill(bolt_id=stored_bot_id)

    response = _client(service).get("/api/skills/42")

    assert response.status_code == 200
    assert response.json()["data"]["bot_id"] == "default"
