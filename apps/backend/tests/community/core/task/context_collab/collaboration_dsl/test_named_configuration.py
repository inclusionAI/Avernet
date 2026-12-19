"""Name-only configuration, normal runtime authority and historical compatibility."""

from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agentclaw.community.core.errors import Forbidden
from agentclaw.community.core.task.task_config.service import TaskConfigService
from agentclaw.community.di.modules.task.collaboration_dsl import (
    DslPlatformConfiguration,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.task_handoff import (
    HandoffSkillBindings,
    SkillBinding,
    TaskHandoffPayload,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.collaboration_models import (
    CollaborationDispatchRow,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.worker import (
    CollaborationWorker,
)
from .fixtures import inline


def document(h):
    return {
        "handoff_skills": {
            b.operation: {"skill_name": b.skill_name}
            for b in h.settings.skills.bindings
        }
    }


def configuration(value):
    row = SimpleNamespace(
        config_type="single_string", config_value=json.dumps(json.dumps(value))
    )
    return DslPlatformConfiguration(SimpleNamespace(get_by_name=lambda **kwargs: row))


def test_name_only_document_uses_existing_single_string_storage(runtime):
    data = document(runtime)
    repo = Mock()
    repo.upsert.return_value = 1
    assert (
        TaskConfigService(repo).set_config(
            config_name="context_collab_dsl_runtime",
            config_type="single_string",
            config_value=json.dumps(data),
            env="test",
        )
        == 1
    )
    saved = repo.upsert.call_args.kwargs
    repo.get_by_name.return_value = SimpleNamespace(**saved)
    settings = DslPlatformConfiguration(repo).settings()
    assert settings.skills.for_task(True) == [
        {
            "operation": b.operation,
            "skill_name": b.skill_name,
            "protocol_ref": "context-collab/task-commands@1",
        }
        for b in runtime.settings.skills.bindings
    ]


@pytest.mark.parametrize("removed", ["products", "system_installers"])
def test_removed_grant_configuration_is_rejected(runtime, removed):
    with pytest.raises(Invalid, match="unknown"):
        configuration({**document(runtime), removed: []}).read()


@pytest.mark.parametrize("removed", ["skill_version", "skill_ref"])
def test_new_skill_config_accepts_only_skill_name(runtime, removed):
    data = document(runtime)
    data["handoff_skills"]["report_final"][removed] = "old-value"
    with pytest.raises(Invalid, match="only skill_name"):
        configuration(data).settings()


@pytest.mark.asyncio
async def test_no_product_or_installer_list_required_for_real_runtime(runtime):
    h = runtime
    h.dsl.settings_provider = configuration(document(h)).settings
    actor = ActorContext(PrincipalRef("human", "any-authenticated-user"), "test")
    with actor_context_scope(actor):
        assert len(h.dsl.templates.install_system(actor)) == 4
        selection = replace(
            inline('single(candidates=["bot-a"])'), product_key="new-product"
        )
        profile = await h.facade.create_product_profile(
            "name-only", "", collaboration=selection
        )
        collet = await h.facade.create_product_collet(profile.id, "goal")
        await h.dsl.worker.drive(collet.id, actor)
        state = h.storage.read(collet.id, actor)
    dispatch = next(iter(state.dispatches.values()))
    assert len(dispatch["payload"]["operations"]) == 3
    assert all(
        set(b) == {"operation", "skill_name", "protocol_ref"}
        for b in dispatch["payload"]["operations"]
    )
    assert "@None" not in dispatch["instruction"]
    assert (
        "当你需要获取任务执行最新上下文、前序依赖节点及其产物信息的时候"
        in (dispatch["instruction"])
    )
    assert "当你需要查看任务前序依赖节点及产物信息的时候" not in dispatch["instruction"]
    assert (
        TaskHandoffPayload.from_dict(dispatch["payload"]).to_dict()
        == dispatch["payload"]
    )
    assert [kind for kind, *_ in h.host.calls] == ["dispatch"]


@pytest.mark.asyncio
async def test_existing_runtime_authorization_is_still_enforced(runtime):
    h = runtime
    profile = await h.facade.create_product_profile(
        "denied", "", collaboration=inline('single(candidates=["bot-a"])')
    )
    h.storage.authorization = Mock()
    h.storage.authorization.check.side_effect = Forbidden("runtime access denied")
    with pytest.raises(Forbidden, match="runtime access denied"):
        await h.facade.create_product_profile("denied", "")
    with pytest.raises(Forbidden, match="runtime access denied"):
        await h.facade.create_product_collet(profile.id, "goal")
    with pytest.raises(Forbidden, match="runtime access denied"):
        h.dsl.templates.install_system(h.actor)
    assert not h.host.calls


@pytest.mark.asyncio
async def test_historical_exact_handoff_survives_new_config_and_restart(runtime):
    h = runtime
    old = HandoffSkillBindings(
        tuple(
            replace(b, skill_version="1", skill_ref="center://test/" + b.operation)
            for b in h.settings.skills.bindings
        )
    )
    h.dsl.settings = replace(h.settings, skills=old)
    profile = await h.facade.create_product_profile(
        "historical", "", collaboration=inline('single(candidates=["bot-a"])')
    )
    collet = await h.facade.create_product_collet(profile.id, "goal")
    dispatch = next(iter(h.storage.read(collet.id, h.actor).dispatches.values()))
    original = dispatch["payload"]
    assert all(b["skill_version"] == "1" for b in original["operations"])
    assert "@1 skill" in dispatch["instruction"]
    h.dsl.settings_provider = configuration(document(h)).settings
    await CollaborationWorker(h.storage, h.host).drive(collet.id, h.actor)
    persisted = next(iter(h.storage.read(collet.id, h.actor).dispatches.values()))
    assert persisted["payload"] == original
    assert persisted["instruction"] == dispatch["instruction"]
    assert TaskHandoffPayload.from_dict(original).to_dict() == original


@pytest.mark.asyncio
async def test_historical_dispatch_prompt_survives_render_evolution(runtime):
    h = runtime
    profile = await h.facade.create_product_profile(
        "historical-prompt", "", collaboration=inline('single(candidates=["bot-a"])')
    )
    collet = await h.facade.create_product_collet(profile.id, "goal")
    new_text = "当你需要获取任务执行最新上下文、前序依赖节点及其产物信息的时候"
    old_text = "当你需要查看任务前序依赖节点及产物信息的时候"
    with h.storage.transaction(write=True) as session:
        row = h.storage.query(session, CollaborationDispatchRow).one()
        frozen = row.rendered_instruction
        assert new_text in frozen and old_text not in frozen
        row.rendered_instruction = frozen.replace(new_text, old_text)

    state = h.storage.read(collet.id, h.actor)
    dispatch = next(iter(state.dispatches.values()))
    assert old_text in dispatch["instruction"]
    assert (
        TaskHandoffPayload.from_dict(dispatch["payload"]).attempt_id
        == (dispatch["dispatch_id"])
    )


@pytest.mark.parametrize(
    "binding",
    [
        {},
        {"skill_name": ""},
        {"skill_name": None},
        {"skill_name": "bad name"},
        {"skill_name": "valid", "unexpected": True},
    ],
)
def test_invalid_name_only_bindings_fail_at_configuration_boundary(runtime, binding):
    data = document(runtime)
    data["handoff_skills"]["report_final"] = binding
    with pytest.raises(Invalid):
        configuration(data).settings()


@pytest.mark.parametrize(
    "fields",
    [
        {"skill_version": "1"},
        {"skill_ref": "center://test"},
        {"skill_version": None, "skill_ref": None},
        {"skill_version": "latest", "skill_ref": "center://test"},
        {"skill_version": "1", "skill_ref": ""},
    ],
)
def test_historical_reader_rejects_partial_or_invalid_exact_identity(fields):
    with pytest.raises(Invalid):
        SkillBinding.from_dict(
            {
                "operation": "report_final",
                "skill_name": "task-report",
                "protocol_ref": "context-collab/task-commands@1",
                **fields,
            }
        )


@pytest.mark.parametrize("timeout_seconds", [604800])
def test_collaboration_deadline_accepts_seven_day_upper_bound(runtime, timeout_seconds):
    data = document(runtime)
    data["timeout_seconds"] = timeout_seconds
    settings = configuration(data).settings()
    assert settings.timeout_seconds == timeout_seconds


@pytest.mark.parametrize(
    "timeout_seconds",
    [0, -1, 604801, "604800", 604800.0, True],
)
def test_collaboration_deadline_rejects_invalid_types_or_bounds(
    runtime, timeout_seconds
):
    data = document(runtime)
    data["timeout_seconds"] = timeout_seconds
    with pytest.raises(Invalid, match="invalid collaboration deadline"):
        configuration(data).settings()


def test_multiple_operations_can_bind_the_same_active_name(runtime):
    data = document(runtime)
    data["handoff_skills"]["report_error"] = dict(
        data["handoff_skills"]["report_final"]
    )
    operations = configuration(data).settings().skills.for_task(False)
    report = [b for b in operations if b["operation"].startswith("report_")]
    assert len(report) == 2
    assert report[0]["skill_name"] == report[1]["skill_name"]
