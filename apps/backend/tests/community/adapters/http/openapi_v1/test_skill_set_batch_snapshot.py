"""Real SkillSet service/repository conflicts preserve the public 409 contract."""

import pytest

from agentclaw.community.core.models.skill import BotSkillInstallation, Skill, SkillSet, SkillSetSkill
from agentclaw.community.core.repository.implementations.skill_center.capability_desired_state import (
    CapabilityDesiredStateRepository,
)
from agentclaw.community.core.skill_center.errors import SkillSetControlPlaneConflictError
from agentclaw.community.plugin_api.models import BotModel
from tests.community.core.skill_center._test_skill_set_management_service_support import (
    _Runtime, _skill_service,
)
from tests.community.repository.skill_center.test_batch_snapshot_session import _GuardedDatabase


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "active,requested,members,installed,conflicts",
    [
        (True, [1], set(), {1, 3}, {1}),
        (True, [1, 3], set(), {1, 3}, {1, 3}),
        (True, [1, 2], {2}, {1, 2, 3}, {1}),
        (False, [1], set(), {1, 3}, {1}),
        (False, [2], {2}, {1, 3}, set()),
    ],
)
async def test_service_add_skills_preserves_direct_and_partial_success(
    active, requested, members, installed, conflicts
):
    db = _GuardedDatabase()
    with db.transactional_orm_session() as session:
        session.add(BotModel(
            bot_id="bot-1", entity_id="true-owner", owner_id="true-owner",
            entity_type="staff", creator_id="true-owner", env="dev",
        ))
        session.add(SkillSet(
            id=10, name="ordinary", bolt_id="bot-1", user_id="true-owner",
            engine_type="openclaw", is_active=active, env="dev",
        ))
        session.add_all([
            Skill(id=i, name=f"skill-{i}", git_path=f"git://skill-{i}", env="dev")
            for i in (1, 2, 3)
        ])
        session.flush()
        session.add_all([
            BotSkillInstallation(bot_id="bot-1", owner_id="true-owner", skill_id=i, env="dev")
            for i in (1, 3)
        ])
    repo = CapabilityDesiredStateRepository(db)
    runtime = _Runtime(fail_first=False)
    service = _skill_service(repo, runtime)
    outcomes = await service.add_skills(
        bot_id="bot-1", owner_id="true-owner", user_id="true-owner",
        set_id="10", skill_ids=[str(i) for i in requested],
    )
    assert [int(outcome.skill_id) for outcome in outcomes] == requested
    for outcome in outcomes:
        if int(outcome.skill_id) in conflicts:
            assert isinstance(outcome.error, SkillSetControlPlaneConflictError)
            assert str(outcome.error) == "RESOURCE_DIRECT_ACTIVE"
            assert outcome.changed is False
        else:
            assert outcome.succeeded and outcome.changed
    if conflicts:
        response = await _conflict_response(service, str(min(conflicts)))
        assert response.status_code == 409
        assert response.json()["code"] == 409201
    with db.orm_session() as session:
        assert {row.skill_id for row in session.query(SkillSetSkill)} == members
        assert {row.skill_id for row in session.query(BotSkillInstallation)} == installed
    if not members or not active:
        assert runtime.reconcile_calls == []


async def _conflict_response(service, skill_id):
    """Inject the real service into the public router, preserving its error wire."""
    from fastapi import FastAPI
    from fastapi_injector import attach_injector
    from httpx import ASGITransport, AsyncClient
    from injector import Injector, InstanceProvider, Module

    from agentclaw.community.adapters.http.openapi_v1.dependencies import require_principal
    from agentclaw.community.adapters.http.openapi_v1.skill_sets.router import router
    from agentclaw.community.api.skill_set_management_service import SkillSetManagementServiceProtocol
    from tests.community.adapters.http.openapi_v1.conftest import (
        bind_bot_access_seam, mount_public_error_handlers,
    )

    class Bindings(Module):
        def configure(self, binder):
            binder.bind(SkillSetManagementServiceProtocol, to=InstanceProvider(service))
            bind_bot_access_seam(binder)

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_principal] = lambda: {"user_id": "true-owner"}
    mount_public_error_handlers(app)
    attach_injector(app, Injector([Bindings()]))
    # ASGITransport keeps the local SQLite transaction on the test's thread.
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.put(
            f"/openapi/v1/bots/bot-1/skill-sets/10/skills/{skill_id}",
            params={"user_id": "true-owner"},
        )
