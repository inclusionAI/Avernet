"""Tests for PUT /api/skills/{skill_id} auth, ownership, and local rename guard."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector, Module

from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.skill_center.schemas import UpdateSkillRequest
from agentclaw.community.adapters.http.skill_center.skills import router as skills_router
from agentclaw.community.adapters.http.skill_center.skills_asset_routes import (
    update_skill as update_skill_endpoint,
)
from agentclaw.community.api.skill_service_factory import SkillServiceFactoryProtocol
from agentclaw.community.core.auth.models import AuthenticatedIdentity
from agentclaw.community.core.models import BotSkillInstallation
from agentclaw.community.core.repository.protocols.skill_center import SkillRepository
from agentclaw.community.core.skill_center.errors import SkillRuntimeNameConflictError
from agentclaw.community.core.skill_center.factories import SkillServiceFactory
from agentclaw.community.core.skill_center.services.skill_service import SkillService
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.env_utils import get_current_env
from tests.community.framework.fixtures import app_with_testing_modules, world  # noqa: F401


def _make_client(
    world,
    *,
    user: AuthenticatedIdentity | None,
) -> TestClient:
    app = FastAPI()
    app.include_router(skills_router)
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: user
    attach_injector(app, world.injector)
    return TestClient(app, raise_server_exceptions=(user is not None))


def _real_skill_service(world) -> SkillService:
    return SkillService(
        skill_repo=world.get(SkillRepository),
        skill_repo_sync=MagicMock(),
        category_repo=MagicMock(),
        active_dir=MagicMock(),
        repo_dir=MagicMock(),
        local_dir=MagicMock(),
        market_cache=MagicMock(),
        device_fs_factory=MagicMock(),
        git_sync_service_factory=MagicMock(),
    )


def _seed_local_skill(
    world,
    *,
    name: str,
    git_path: str,
    user_id: str = "100011",
    bolt_id: str = "bot-1",
) -> dict:
    return world.get(SkillRepository).create(
        {
            "name": name,
            "description": f"desc-{name}",
            "git_path": git_path,
            "category": "general",
            "user_id": user_id,
            "bolt_id": bolt_id,
            "is_public": False,
        }
    )


def test_put_skill_rejects_unauthenticated_request(world, app_with_testing_modules) -> None:
    skill = _seed_local_skill(world, name="alpha", git_path="local://skills-local/alpha")
    client = TestClient(app_with_testing_modules, raise_server_exceptions=False)

    resp = client.put(f"/api/skills/{skill['id']}", json={"description": "hacked"})
    assert resp.status_code in (401, 403), resp.text
    assert world.get(SkillRepository).get_by_id(str(skill["id"]))["description"] == "desc-alpha"


def test_put_skill_rejects_non_owner_even_with_spoofed_user_id(world) -> None:
    skill = _seed_local_skill(
        world,
        name="alpha",
        git_path="local://skills-local/alpha",
        user_id="100011",
        bolt_id="bot-1",
    )
    intruder = AuthenticatedIdentity(
        id="2", operatorName="intruder", outUserNo="200022", nickName="Intruder"
    )
    service = _real_skill_service(world)
    endpoint = getattr(update_skill_endpoint, "__wrapped__", update_skill_endpoint)

    with pytest.raises(HTTPException) as exc_info:
        import asyncio

        asyncio.run(
            endpoint(
                skill_id=str(skill["id"]),
                request=UpdateSkillRequest(
                    name="alpha-renamed",
                    user_id="100011",  # Attempt to spoof owner in request body
                ),
                user=intruder,
                http_request=SimpleNamespace(state=SimpleNamespace()),
                skill_service_factory=MagicMock(create=MagicMock(return_value=service)),
            )
        )

    assert exc_info.value.status_code == 403
    reloaded = world.get(SkillRepository).get_by_id(str(skill["id"]))
    assert reloaded["name"] == "alpha"


def test_put_skill_rejects_non_admin_for_shared_market_skill(world) -> None:
    shared = world.get(SkillRepository).create(
        {
            "name": "market-skill",
            "description": "shared",
            "git_path": "git://shared/market-skill",
            "category": "general",
            "user_id": None,
            "bolt_id": "default",
            "is_public": True,
        }
    )
    regular_user = AuthenticatedIdentity(
        id="3", operatorName="u3", outUserNo="300033", nickName="U3"
    )
    admin_user = AuthenticatedIdentity(
        id="9", operatorName="admin", outUserNo="900099", nickName="Admin"
    )
    service = _real_skill_service(world)
    endpoint = getattr(update_skill_endpoint, "__wrapped__", update_skill_endpoint)

    import asyncio

    with patch(
        "agentclaw.community.adapters.http.skill_center.skills_asset_routes.skill_admin",
        return_value={"900099"},
    ):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(
                endpoint(
                    skill_id=str(shared["id"]),
                    request=UpdateSkillRequest(description="tampered"),
                    user=regular_user,
                    http_request=SimpleNamespace(state=SimpleNamespace()),
                    skill_service_factory=MagicMock(create=MagicMock(return_value=service)),
                )
            )
        assert exc_info.value.status_code == 403

        res = asyncio.run(
            endpoint(
                skill_id=str(shared["id"]),
                request=UpdateSkillRequest(description="admin-updated"),
                user=admin_user,
                http_request=SimpleNamespace(state=SimpleNamespace()),
                skill_service_factory=MagicMock(create=MagicMock(return_value=service)),
            )
        )
        assert res.success is True
        assert res.data.description == "admin-updated"


def test_put_skill_allows_authorized_collaborator_on_local_skill(world) -> None:
    skill = _seed_local_skill(
        world,
        name="alpha",
        git_path="local://skills-local/alpha",
        user_id="100011",
        bolt_id="bot-1",
    )
    collab = AuthenticatedIdentity(
        id="4", operatorName="collab", outUserNo="400044", nickName="Collab"
    )
    service = _real_skill_service(world)
    endpoint = getattr(update_skill_endpoint, "__wrapped__", update_skill_endpoint)

    import asyncio

    res = asyncio.run(
        endpoint(
            skill_id=str(skill["id"]),
            request=UpdateSkillRequest(description="collab-updated"),
            user=collab,
            http_request=SimpleNamespace(
                state=SimpleNamespace(skill_update_collaborator_authorized=True)
            ),
            skill_service_factory=MagicMock(create=MagicMock(return_value=service)),
        )
    )
    assert res.success is True
    assert res.data.description == "collab-updated"


def test_put_skill_rejects_local_rename_conflict_with_409_and_keeps_db_clean(world) -> None:
    skill_a = _seed_local_skill(
        world,
        name="skill-a",
        git_path="local:///workspace/skills-local/skill-a",
        user_id="100011",
        bolt_id="bot-1",
    )
    skill_b = _seed_local_skill(
        world,
        name="skill-b",
        git_path="local:///workspace/skills-local/skill-b",
        user_id="100011",
        bolt_id="bot-1",
    )
    owner = AuthenticatedIdentity(
        id="1", operatorName="owner", outUserNo="100011", nickName="Owner"
    )
    client = _make_client(world, user=owner)

    # Exact duplicate rename -> 409
    resp = client.put(f"/api/skills/{skill_a['id']}", json={"name": "skill-b"})
    assert resp.status_code == 409, resp.text
    detail = resp.json()["detail"]
    assert detail["error_code"] == "LOCAL_SKILL_NAME_CONFLICT"
    assert detail["conflicting_skill_id"] == str(skill_b["id"])
    assert detail["name"] == "skill-b"
    assert world.get(SkillRepository).get_by_id(str(skill_a["id"]))["name"] == "skill-a"

    # Case-insensitive duplicate rename -> 409
    resp_ci = client.put(f"/api/skills/{skill_a['id']}", json={"name": "Skill-B"})
    assert resp_ci.status_code == 409, resp_ci.text
    assert resp_ci.json()["detail"]["error_code"] == "LOCAL_SKILL_NAME_CONFLICT"

    # Invalid runtime name -> 400
    resp_bad = client.put(f"/api/skills/{skill_a['id']}", json={"name": "../evil"})
    assert resp_bad.status_code == 400


def test_put_skill_rejects_local_rename_colliding_with_sibling_git_path_dir(world) -> None:
    skill_a = _seed_local_skill(
        world,
        name="custom-alias-a",
        git_path="local:///workspace/skills-local/dir-a",
        user_id="100011",
        bolt_id="bot-1",
    )
    skill_b = _seed_local_skill(
        world,
        name="custom-alias-b",
        git_path="local:///workspace/skills-local/dir-b",
        user_id="100011",
        bolt_id="bot-1",
    )
    owner = AuthenticatedIdentity(
        id="1", operatorName="owner", outUserNo="100011", nickName="Owner"
    )
    client = _make_client(world, user=owner)

    resp = client.put(f"/api/skills/{skill_a['id']}", json={"name": "dir-b"})
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["conflicting_skill_id"] == str(skill_b["id"])


def test_repository_update_rejects_rename_colliding_with_installed_repo_skill(world) -> None:
    repo = world.get(SkillRepository)
    local_skill = _seed_local_skill(
        world,
        name="local-only",
        git_path="local://skills-local/local-only",
        user_id="100011",
        bolt_id="bot-1",
    )
    repo_skill = repo.create(
        {
            "name": "repo-shared",
            "description": "repo skill",
            "git_path": "git://team/repo-shared",
            "category": "general",
            "user_id": None,
            "bolt_id": "default",
            "is_public": True,
        }
    )
    db_plugin = world.get(DatabasePlugin)
    with db_plugin.transactional_orm_session() as db:
        db.add(
            BotSkillInstallation(
                bot_id="bot-1",
                owner_id="100011",
                skill_id=int(local_skill["id"]),
                env=get_current_env(),
            )
        )
        db.add(
            BotSkillInstallation(
                bot_id="bot-1",
                owner_id="100011",
                skill_id=int(repo_skill["id"]),
                env=get_current_env(),
            )
        )

    with pytest.raises(SkillRuntimeNameConflictError) as exc_info:
        repo.update(str(local_skill["id"]), {"name": "repo-shared"})
    assert exc_info.value.error_code == "SKILL_RUNTIME_NAME_CONFLICT"
    assert exc_info.value.conflicting_skill_id == str(repo_skill["id"])


def test_put_skill_allows_normal_metadata_edit_and_legitimate_rename(world) -> None:
    skill_a = _seed_local_skill(
        world,
        name="skill-a",
        git_path="local:///workspace/skills-local/skill-a",
        user_id="100011",
        bolt_id="bot-1",
    )
    # Same name on a different bot must not block bot-1
    _seed_local_skill(
        world,
        name="skill-renamed",
        git_path="local:///workspace/skills-local/skill-renamed",
        user_id="100011",
        bolt_id="bot-2",
    )
    owner = AuthenticatedIdentity(
        id="1", operatorName="owner", outUserNo="100011", nickName="Owner"
    )
    client = _make_client(world, user=owner)

    # Normal description/category update without changing name
    resp_meta = client.put(
        f"/api/skills/{skill_a['id']}",
        json={"description": "updated desc", "category": "analysis"},
    )
    assert resp_meta.status_code == 200, resp_meta.text
    assert resp_meta.json()["data"]["description"] == "updated desc"
    assert resp_meta.json()["data"]["category"] == "analysis"
    assert resp_meta.json()["data"]["name"] == "skill-a"

    # Legitimate rename to a non-conflicting name on bot-1
    resp_rename = client.put(
        f"/api/skills/{skill_a['id']}",
        json={"name": "skill-renamed", "description": "renamed desc"},
    )
    assert resp_rename.status_code == 200, resp_rename.text
    assert resp_rename.json()["data"]["name"] == "skill-renamed"
    assert resp_rename.json()["data"]["description"] == "renamed desc"
