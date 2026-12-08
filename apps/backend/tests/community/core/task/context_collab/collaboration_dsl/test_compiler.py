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
    assert params["initial_rollout_num"] == 1
    assert "plan_next" in program.capabilities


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
