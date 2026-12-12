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


# ── 版本最新性守卫（OpenSpec add-reset-draft-newer-version-guard，design D1/D2）──
# 宽口径：failed → draft 仅 max(version, id) 记录可退；旧失败记录是「新者胜」
# 机制下的历史行，翻回草稿只会产生被动作解析静默忽略的僵尸草稿。


def _seed_versions(world, versions, status, *, entity=_ENTITY):
    """Same bot/publication chain, one record per ``(version, status)`` pair."""
    from tests.community.endpoints.test_openapi_service_publications import _seed_verifier

    _seed_verifier(world)
    bots = world.get(BotRepository)
    bot = bots.insert({
        "bot_id": _BOT, "bot_name": "Guard Bot", "owner_id": _ACTOR,
        "entity_id": entity, "entity_type": "user", "creator_id": _ACTOR,
        "bot_type": "service", "status": "ACTIVE", "active_engine": "openclaw",
    })
    repo = world.get(BotPublishRepositoryProtocol)
    for version, state in zip(versions, status):
        repo.insert({
            "source_bot_pk": bot["id"], "source_bot_id": _BOT,
            "publish_bot_id": f"{_BOT}-{entity}-v{version}", "name": "Guard publication",
            "owner_id": _ACTOR, "permission_owner": _ACTOR, "status": state,
            "version": version, "ext": {"source_status": "building"},
        })


@pytest.fixture
def guarded_stale_client(app_with_testing_modules, world):
    # v2 是历史失败行，v4 是版本链前移后的更新记录（draft）。
    _seed_versions(world, [2, 4], ["failed", "draft"])
    with TestClient(app_with_testing_modules) as client:
        yield client


def test_reset_rejects_stale_failed_record(guarded_stale_client, world):
    response = _post(guarded_stale_client, body={"version": 2})
    assert response.status_code == 409, response.text
    assert "已有更新的版本 v4" in response.text
    # 状态未被翻动：守卫拒绝不得留下任何写入。
    bot = world.get(BotRepository).get_by_id_and_entity(_BOT, _ENTITY)
    record = world.get(BotPublishRepositoryProtocol).get_by_source_bot_and_version(
        bot["id"], 2, get_current_env()
    )
    assert record.status == "failed"
    assert record.ext["source_status"] == "building"


@pytest.fixture
def guarded_multi_failed_client(app_with_testing_modules, world):
    # 多条 failed 并存：仅最新的 v3 可退，v2 是历史失败行。
    _seed_versions(world, [2, 3], ["failed", "failed"])
    with TestClient(app_with_testing_modules) as client:
        yield client


def test_actions_and_reset_share_freshness_criterion(guarded_multi_failed_client, world):
    """availableActions 下发与接口兜底同源：先 GET 断言动作可见性，再以同一
    记录集验证 409/200 的接口行为，两处判定不得漂移。"""
    client = guarded_multi_failed_client
    lifecycle = client.get(
        f"/openapi/v1/bots/{_BOT}/lifecycle",
        params={"user_id": _ACTOR, "entity_id": _ENTITY},
        headers=_HEADERS,
    )
    assert lifecycle.status_code == 200, lifecycle.text
    cards = {item["version"]: item for item in lifecycle.json()["data"]["items"]}
    assert "reset_to_draft" not in cards[2]["available_actions"]
    assert "reset_to_draft" in cards[3]["available_actions"]

    # v2 历史失败行：接口兜底同样拒绝且状态不变。
    stale = _post(client, body={"version": 2})
    assert stale.status_code == 409, stale.text
    assert "已有更新的版本 v3" in stale.text

    # v3 最新失败行：守卫放行，走到既有 CAS 翻 draft。
    latest = _post(client, body={"version": 3})
    assert latest.status_code == 200, latest.text
    assert latest.json()["data"]["status"] == "draft"
