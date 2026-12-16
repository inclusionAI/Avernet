"""Historical v1 IR stays executable without accepting its removed authoring keys."""

import pytest

from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.program import (
    ENGINE,
    Program,
    canonical,
    digest,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.worker import (
    CollaborationWorker,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.definition import (
    encode_definition,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.templates import (
    CollaborationTemplate,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.collaboration_models import (
    CollaborationTemplateRow,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    ProductProfileRow,
)

from .fixtures import finish


def old_node(method, params, args=(), path="root"):
    return {
        "method": method,
        "params": params,
        "args": list(args),
        "node_key": path,
        "version": "1",
        "input_mapping": "goal+previous_results",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["roots", "nested", "static"])
async def test_frozen_v1_profile_keeps_width_and_static_dag_after_restart(
    runtime, kind
):
    h = runtime
    workflow = {
        "stages": [
            {
                "name": "implement",
                "candidates": ["bot-a"],
                "depends_on": [],
                "acceptance": ["tested"],
            }
        ]
    }
    path = "root.0" if kind == "nested" else "root"
    body = old_node(
        "multi_rollout",
        {"max_rollout_num": 3, "initial_rollout_num": 2},
        [old_node("single", {"candidates": ["bot-a"]}, path=path + ".body")],
        path,
    )
    source = 'multi_rollout(single(candidates=["bot-a"]),max_rollout_num=3,initial_rollout_num=2)'
    bindings = {}
    roots, tasks = 2, 2
    if kind == "nested":
        body = old_node("parallel", {}, [body])
        source = f"parallel({source})"
        roots = 1
    elif kind == "static":
        body = old_node(
            "swarm",
            {
                "planner": "static_dag",
                "stage_mode": "single",
                "workflow": workflow,
                "max_stages": 100,
            },
        )
        source = 'swarm(planner="static_dag",workflow=$bindings.workflow)'
        bindings = {"workflow": workflow}
        roots, tasks = 1, 1
    program = Program(
        canonical(body),
        digest(body),
        (
            "cancel",
            "dispatch",
            "messages",
            "reconcile",
            "schedule",
            "select",
            "skills",
            "task_commands",
            "verify",
        ),
        tasks,
    )
    definition = encode_definition(
        "todo",
        {
            "kind": "dsl",
            "language": "context-collab-dsl",
            "language_version": 1,
            "source": source,
        },
        bindings,
        program,
    )
    with h.storage.transaction(write=True) as session:
        row = ProductProfileRow(
            **h.storage.axes(),
            name="frozen-v1",
            description="",
            config=definition,
            execution_engine=ENGINE,
            status="ONLINE",
        )
        session.add(row)
        session.flush()
        profile_id = row.id
    profile = await h.facade.create_product_profile("frozen-v1", "")
    assert profile.definition == definition
    collet = await h.facade.create_product_collet(profile_id, "goal")
    state = h.storage.read(collet.id, h.actor)
    assert len(state.rollouts) == roots
    assert len(state.tasks) == tasks
    await CollaborationWorker(h.storage, h.host).drive(collet.id, h.actor)
    assert len([call for call in h.host.calls if call[0] == "dispatch"]) == tasks
    for i in range(tasks):
        await finish(h, collet, request=f"legacy-{i}")
    assert h.storage.read(collet.id, h.actor).collet["status"] == "SUCCEEDED"
    assert (
        await h.facade.create_product_profile("frozen-v1", "")
    ).definition == definition


def test_system_install_keeps_existing_relay_distributed_v2_immutable(runtime):
    h = runtime
    old = CollaborationTemplate(
        "relay_distributed",
        "2",
        "system",
        "",
        'multi_rollout(open(min_participants=1,max_participants=1) --> swarm(planner="current_worker",stage_mode=$stage_mode), max_rollout_num=$max_rollout_num)',
        {
            "parameters": {
                "max_rollout_num": {
                    "type": "integer",
                    "default": 1,
                    "min": 1,
                    "max": 32,
                },
                "stage_mode": {
                    "type": "modes",
                    "default": ["single", "open"],
                    "enum": ["single", "open"],
                },
            }
        },
    )
    with h.storage.transaction(write=True) as session:
        session.add(
            CollaborationTemplateRow(
                **h.storage.axes(),
                origin=old.origin,
                owner_product_key=old.owner_product_key,
                template_key=old.template_id,
                template_version=old.version,
                name=old.template_id,
                description="",
                definition_schema="context-collab/template@1",
                dsl_language="context-collab-dsl",
                dsl_version=1,
                dsl=old.dsl,
                parameter_schema=canonical(old.parameter_schema),
                required_capabilities=canonical(old.required_capabilities),
                definition_digest=old.definition_digest,
                status="ONLINE",
                revision=1,
                creator="system",
                modifier="system",
            )
        )
    h.dsl.templates.install_system(h.actor)
    definitions = {
        row["definition"]["version"]: row["definition"]
        for row in h.dsl.templates.list_for_product("todo", h.actor)
        if row["definition"]["template_id"] == "relay_distributed"
    }
    assert set(definitions) == {"2", "3"}
    assert definitions["2"] == old.to_dict()
    assert definitions["3"]["parameter_schema"]["parameters"]["max_stages"] == {
        "type": "integer",
        "default": 8,
        "min": 1,
        "max": 100,
    }


def test_system_install_keeps_existing_v1_template_immutable(runtime):
    h = runtime
    old = CollaborationTemplate(
        "relay_central",
        "1",
        "system",
        "",
        'multi_rollout(swarm(planner="agent",stage_mode=$stage_mode),max_rollout_num=$max_rollout_num,initial_rollout_num=$initial_rollout_num)',
        {
            "parameters": {
                "max_rollout_num": {
                    "type": "integer",
                    "default": 5,
                    "min": 1,
                    "max": 32,
                },
                "initial_rollout_num": {
                    "type": "integer",
                    "default_from": "max_rollout_num",
                    "min": 1,
                    "max": 32,
                },
                "stage_mode": {
                    "type": "modes",
                    "default": ["single", "group", "open"],
                    "enum": ["single", "group", "open"],
                },
            }
        },
    )
    with h.storage.transaction(write=True) as session:
        row = CollaborationTemplateRow(
            **h.storage.axes(),
            origin=old.origin,
            owner_product_key=old.owner_product_key,
            template_key=old.template_id,
            template_version=old.version,
            name=old.template_id,
            description="",
            definition_schema="context-collab/template@1",
            dsl_language="context-collab-dsl",
            dsl_version=1,
            dsl=old.dsl,
            parameter_schema=canonical(old.parameter_schema),
            required_capabilities="[]",
            definition_digest=old.definition_digest,
            status="ONLINE",
            revision=1,
            creator="system",
            modifier="system",
        )
        session.add(row)
    first = h.dsl.templates.install_system(h.actor)
    assert h.dsl.templates.install_system(h.actor) == first
    rows = h.dsl.templates.list_for_product("todo", h.actor)
    versions = {
        row["definition"]["version"]: row["definition"]
        for row in rows
        if row["definition"]["template_id"] == "relay_central"
    }
    assert set(versions) == {"1", "2"}
    assert versions["1"] == old.to_dict()
    assert "initial_rollout_num" not in versions["2"]["parameter_schema"]["parameters"]
