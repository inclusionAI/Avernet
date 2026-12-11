import pytest
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.compiler import (
    compile_program,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.parser import (
    parse,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.options import (
    CollaborationOptions,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.templates import (
    system_templates,
)


@pytest.mark.parametrize(
    "source",
    [
        '__import__("os")',
        "single() junk",
        "single(foo=1)",
        'single(candidates=["a"],candidates=["b"])',
        'swarm(planner="unknown")',
        "group()",
        "map(single(),items=[1],max_items=1)",
        'single() --> swarm(planner="current_worker")',
        "single(objective=$bindings.missing)",
        "parallel(single(),1)",
        "single(objective=$item)",
        "single(foo=1e999)",
    ],
)
def test_invalid_definitions_fail_before_execution(source):
    with pytest.raises(Invalid):
        compile_program(source, {})


def test_syntax_sequence_canonical_and_semantic_equivalence():
    a = compile_program("open(min_participants=1,max_participants=2) --> single()", {})
    b = compile_program(
        "sequence(open(min_participants=1,max_participants=2),single())", {}
    )
    assert a.semantic_digest == b.semantic_digest
    assert a.node()["method"] == "sequence"


def test_bounded_map_and_nested_fanout():
    p = compile_program(
        "map(parallel(single(),single()),items=$bindings.items,max_items=4,max_concurrency=2)",
        {"items": ["a", "b"]},
    )
    assert p.max_stages == 4
    with pytest.raises(Invalid):
        compile_program('multi_rollout(swarm(planner="agent"),max_rollout_num=32)', {})


def test_four_templates_and_strict_parameters():
    assert {t.template_id for t in system_templates()} == {
        "workflow",
        "relay_central",
        "relay_distributed",
        "open_discuss",
    }
    t = system_templates()[1]
    with pytest.raises(Invalid):
        t.expand({"max_rollout_num": True}, {})
    with pytest.raises(Invalid):
        t.expand({"arbitrary": "single()"}, {})
    program, params = system_templates()[2].expand({}, {})
    assert params == {
        "max_rollout_num": 1,
        "stage_mode": ["single", "open"],
        "max_stages": 8,
    }
    assert "initial_rollout_num" not in params
    assert "plan_next" in program.capabilities
    assert "verify" not in program.capabilities
    swarm = program.node()["args"][0]["args"][1]
    assert swarm["method"] == "swarm"
    assert swarm["params"]["planner"] == "current_worker"
    assert swarm["params"]["max_stages"] == 8
    assert system_templates()[2].expand({"max_stages": 5}, {})[1]["max_stages"] == 5
    with pytest.raises(Invalid):
        system_templates()[2].expand({"max_stages": 101}, {})


def test_source_limits_and_duplicate_object_keys():
    for source in (
        "single(" * 30 + ")" * 30,
        'single(objective={"a":1,"a":2})',
        "single()" * 5000,
    ):
        with pytest.raises(Invalid):
            parse(source)


def test_unknown_options_rejected():
    for value in (
        {},
        {"engine": "legacy"},
        {"selection": {"kind": "dsl", "source": "single()"}},
    ):
        with pytest.raises(Invalid):
            CollaborationOptions.from_dict(value)


@pytest.mark.parametrize(
    "source",
    [
        "swarm(planner={})",
        "group(completion={})",
        "single(objective=[])",
        "single(acceptance=[1])",
        "single(need_manual_review=1)",
        "open(min_participants=1,max_participants=100) --> multi_rollout(single(),max_rollout_num=32)",
        'open(min_participants=1,max_participants=2) --> swarm(planner="current_worker")',
    ],
)
def test_malformed_types_and_roster_expansion_are_rejected(source):
    with pytest.raises(Invalid):
        compile_program(source, {})


def test_template_selection_rejects_non_string_origin():
    with pytest.raises(Invalid):
        CollaborationOptions.from_dict(
            {
                "selection": {
                    "kind": "template",
                    "origin": [],
                    "template_id": "workflow",
                    "template_version": "1",
                    "parameters": {},
                },
                "product_key": "todo",
            }
        )


def test_static_swarm_accepts_stages_argument():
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
    program = compile_program(
        'swarm(planner="static_dag",stages=$bindings.workflow)',
        {"workflow": workflow},
    )
    node = program.node()
    assert node["version"] == "2"
    assert node["params"]["stages"] == workflow
    assert "workflow" not in node["params"]
    assert program.max_stages == 1
    with pytest.raises(Invalid, match="unknown DSL method/parameter"):
        compile_program(
            'swarm(planner="static_dag",workflow=$bindings.workflow)',
            {"workflow": workflow},
        )
    with pytest.raises(Invalid, match="dynamic swarm"):
        compile_program(
            'swarm(planner="agent",stages=$bindings.workflow)',
            {"workflow": workflow},
        )


@pytest.mark.parametrize("width", [1, 3, 5])
def test_multi_rollout_uses_maximum_width_for_budget_and_ir(width):
    program = compile_program(
        f'multi_rollout(single(candidates=["bot-a"]),max_rollout_num={width})', {}
    )
    assert program.node()["version"] == "2"
    assert program.node()["params"] == {"max_rollout_num": width}
    assert program.max_stages == width
    nested = compile_program(
        f'multi_rollout(multi_rollout(single(candidates=["bot-a"]),max_rollout_num=2),max_rollout_num={width})',
        {},
    )
    assert nested.max_stages == width * 2


def test_removed_initial_width_is_rejected_in_dsl_and_templates():
    with pytest.raises(Invalid, match="unknown DSL method/parameter"):
        compile_program(
            "multi_rollout(single(),max_rollout_num=5,initial_rollout_num=1)", {}
        )
    for template in system_templates():
        assert "initial_rollout_num" not in template.parameter_schema["parameters"]
        assert "initial_rollout_num" not in template.dsl
        with pytest.raises(Invalid, match="unknown template parameter"):
            template.expand({"initial_rollout_num": 1}, {})


def test_changed_system_templates_get_new_immutable_versions():
    assert {t.template_id: t.version for t in system_templates()} == {
        "workflow": "2",
        "relay_central": "2",
        "relay_distributed": "3",
        "open_discuss": "1",
    }
