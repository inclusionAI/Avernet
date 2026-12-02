"""HTTP validation, persistence and diagnostic evidence for failed resets."""
from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.publishing import BotPublishRepositoryProtocol
from tests.community.endpoints.test_openapi_failed_publication_reset import (
    _ACTOR, _BOT, _ENTITY, seed_failed,
)
from tests.community.endpoints.test_openapi_service_publications import _HEADERS
from agentclaw.community.utils.env_utils import get_current_env

_PATH = f"/openapi/v1/bots/{_BOT}/lifecycle/reset-to-draft"


@pytest.fixture
def reset_client(app_with_testing_modules, world):
    seed_failed(world)
    with TestClient(app_with_testing_modules) as client:
        yield client


def _post(client, *, body=None, entity=_ENTITY):
    params = {"user_id": _ACTOR}
    if entity is not None:
        params["entity_id"] = entity
    return client.post(_PATH, params=params, headers=_HEADERS,
                       json={"version": 3} if body is None else body)


@pytest.mark.parametrize("body", [{}, {"version": 0}, {"version": -1}, {"version": "3"},
                                  {"version": True}, {"version": 1.5},
                                  {"version": 3, "target_status": "success"}])
def test_reset_rejects_invalid_version_or_overrides(reset_client, body):
    response = _post(reset_client, body=body)
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("entity", [None, ""])
def test_reset_requires_explicit_entity(app_with_testing_modules, world, entity):
    # Keep the absent address unambiguous so schema validation, rather than the
    # existing authorization ambiguity refusal, owns this response.
    seed_failed(world, second_entity=False)
    with TestClient(app_with_testing_modules) as client:
        response = _post(client, entity=entity)
    assert response.status_code == 422, response.text


def test_reset_is_exact_and_repeated_reset_conflicts(reset_client, world, caplog):
    repo = world.get(BotPublishRepositoryProtocol)
    bots = world.get(BotRepository)
    target = bots.get_by_id_and_entity(_BOT, _ENTITY)
    publication = repo.get_by_source_bot_and_version(target["id"], 3, get_current_env())
    original_ext = {**publication.ext, "Authorization": "test-private-placeholder"}
    repo.compare_and_set_status_with_ext(
        publish_id=publication.id, source_status="failed", target_status="failed",
        expected_ext=publication.ext, ext=original_ext,
    )
    with caplog.at_level(logging.INFO):
        success = _post(reset_client)
        conflict = _post(reset_client)
    assert success.status_code == 200, success.text
    assert success.json()["data"]["publication_id"] == publication.id
    assert success.json()["data"]["status"] == "draft"
    assert conflict.status_code == 409, conflict.text
    stored = repo.get_by_id(publication.id)
    assert stored.ext == {**original_ext, "source_status": ""}
    messages = caplog.text
    for event in ("request", "succeeded", "failed"):
        assert f"service_publication.reset.{event}" in messages
    for value in (_BOT, _ENTITY, "reset_failed_to_draft", "elapsed_ms", "publication_id"):
        assert value in messages
    assert "test-private-placeholder" not in messages
    assert _HEADERS[next(iter(_HEADERS))] not in messages


def test_reset_unknown_entity_never_falls_back(reset_client):
    response = _post(reset_client, entity="missing-entity")
    assert response.status_code == 404, response.text


def test_legacy_owner_entity_collision_remains_fail_closed(reset_client, world):
    bots = world.get(BotRepository)
    bots.insert({
        "bot_id": _BOT, "bot_name": "Collision", "owner_id": _ENTITY,
        "entity_id": "collision-entity", "entity_type": "user", "creator_id": _ENTITY,
        "bot_type": "service", "status": "ACTIVE", "active_engine": "openclaw",
    })
    response = _post(reset_client)
    assert response.status_code == 404, response.text
    target = bots.get_by_id_and_entity(_BOT, _ENTITY)
    record = world.get(BotPublishRepositoryProtocol).get_by_source_bot_and_version(
        target["id"], 3, get_current_env()
    )
    assert record.status == "failed"
    assert record.ext["source_status"] == "building"


def test_reset_http_cas_race_preserves_concurrent_ext(reset_client, world, monkeypatch):
    repo = world.get(BotPublishRepositoryProtocol)
    original = type(repo).compare_and_set_status_with_ext
    writes = []

    def concurrent_write_then_cas(self, **kwargs):
        # A real same-status database write wins after the facade's snapshot read.
        concurrent_ext = {**kwargs["expected_ext"], "concurrent_write": True}
        won = original(self, **{**kwargs, "target_status": "failed", "ext": concurrent_ext})
        assert won is not None
        writes.append(won.id)
        return original(self, **kwargs)

    monkeypatch.setattr(type(repo), "compare_and_set_status_with_ext", concurrent_write_then_cas)
    response = _post(reset_client)
    assert response.status_code == 409, response.text
    assert len(writes) == 1
    stored = repo.get_by_id(writes[0])
    assert stored.status == "failed"
    assert stored.ext == {"source_status": "building", "preserved": {"value": True}, "concurrent_write": True}
