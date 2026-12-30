"""Delegated HandOff selection through the SQL-backed production Host."""

from dataclasses import replace
from unittest.mock import Mock

import pytest

from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScope,
    CollaborationHostNotReady,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.task_recruitment import (
    task_admission_scope,
)
from .host_fixtures import production as production, report, upload
from .test_production_host import active
from .test_task_recruitment import BINDING, INTENT, OPTIONS, create

pytestmark = pytest.mark.asyncio
A, B, C = (f"bot-{i}:entity-bot-{i}" for i in "abc")
AUTO = replace(INTENT, selector=None)


def hits(*ids):
    return {"items": [{"bot_uuid": ref} for ref in ids]}


@pytest.fixture
def ranked(production):
    h = production
    h.candidate_hook.scope = CandidateScope("allowlist", (A, B, C, BINDING.reference))
    h.dsl.candidate_scopes.hooks[BINDING.hook] = h.candidate_hook
    h.candidates.semantic = Mock()
    h.search = h.candidates.semantic.search_by_keyword
    return h


@pytest.mark.parametrize("mode", ["single", "open", "unrestricted"])
async def test_rank_each_objective_and_exclude_only_current_delegator(ranked, mode):
    h = ranked
    # The original requester can participate on a later hop.
    binding = replace(BINDING, reference=A)
    with task_admission_scope(replace(AUTO, initiator=A)):
        collet = await h.dsl.create_collet(
            None, "initial", OPTIONS, candidate_scope_binding=binding
        )
    h.search.side_effect = [
        hits(A, "bot-b:wrong", C, C, B),
        hits(C, B, A) if mode == "single" else hits(C, A, B),
    ]
    await h.dsl.worker.drive(collet.id, h.actor)
    d = active(h, collet)
    assert set(d["members"]) == {C}
    first = h.search.call_args.kwargs
    assert (
        first["keyword"] == h.storage.read(collet.id, h.actor).heads()[0]["content"]
        and first["top_k"] == 10
    )
    assert first["filters"] == {
        "availability": ["public", "protected"],
        "runtime_state": ["online"],
    }
    assert first["catalog_filters"].status == "online"
    artifact = await upload(h, collet, d, C)
    proposal = {
        "mode": "single" if mode == "unrestricted" else mode,
        "objective": "remaining",
        "acceptance": ["proof"],
    }
    if mode == "single":
        proposal["candidates"] = [C, A]
    await report(h, collet, d, C, "propose_next", proposal, "next")
    await report(h, collet, d, C, "report_final", {"artifacts": [artifact]})
    await h.dsl.worker.drive(collet.id, h.actor)
    assert set(active(h, collet)["members"]) == {A}
    assert h.search.call_count == 2
    assert h.search.call_args.kwargs["keyword"] == "remaining"
    h.discovery.search_by_keyword.assert_not_called()


async def test_no_intersection_is_terminal_and_journaled(ranked):
    h = ranked
    h.search.return_value = hits(BINDING.reference, "bot-b:other", "bot-b")
    collet = await create(h, AUTO)
    await h.dsl.worker.drive(collet.id, h.actor)
    state = h.storage.read(collet.id, h.actor)
    assert state.collet["status"] == "FAILED"
    assert state.heads()[0]["error_msg"] == "no_matching_candidate"
    op = next(r["op"] for r in state.invocations.values() if r.get("op"))
    receipt = h.journal.get(op["id"], collet.id)
    assert (
        await h.host.execute("recruit", op["id"], receipt["request"], h.actor)
        == receipt["result"]
    )
    assert receipt["result"]["reason"] == "no_matching_candidate"
    assert h.search.call_count == 1 and not h.providers.sent


async def test_outage_releases_without_random_delivery(ranked):
    h = ranked
    collet = await create(h, AUTO)
    h.search.return_value = {"items": [], "context": {"recommend_response": None}}
    with pytest.raises(CollaborationHostNotReady):
        await h.dsl.worker.drive(collet.id, h.actor)
    assert not h.providers.sent
    h.search.return_value = {
        "items": [{"bot_uuid": A, "is_online": False}, {"bot_uuid": B}]
    }
    await h.dsl.worker.drive(collet.id, h.actor)
    assert set(active(h, collet)["members"]) == {B}


async def test_explicit_target_never_searches(ranked):
    h = ranked
    h.candidate_hook.resolve_target = lambda *_: B
    collet = await create(h)
    await h.dsl.worker.drive(collet.id, h.actor)
    assert set(active(h, collet)["members"]) == {B}
    h.search.assert_not_called()


async def test_search_query_overrides_full_content_and_passes_bot_viewer(ranked):
    h = ranked
    binding = replace(BINDING, reference=A)
    full_content = "用户原话：看下bcd6a507为什么失败\n背景：1.0侧已查证大量无关ID\n资源：tool-a"
    with task_admission_scope(replace(AUTO, initiator=A, search_query="看下bcd6a507为什么失败")):
        collet = await h.dsl.create_collet(
            None, full_content, OPTIONS, candidate_scope_binding=binding
        )
    h.search.side_effect = [hits(A, C), hits(B, A)]
    await h.dsl.worker.drive(collet.id, h.actor)
    d = active(h, collet)
    assert set(d["members"]) == {C}
    first = h.search.call_args.kwargs
    assert first["keyword"] == "看下bcd6a507为什么失败"
    assert first["catalog_filters"].viewer_actor_type == "bot"
    assert first["catalog_filters"].viewer_actor_id == A
    state = h.storage.read(collet.id, h.actor)
    assert state.tasks[d["task_id"]]["spec"]["objective"].startswith(full_content)
    artifact = await upload(h, collet, d, C)
    await report(
        h,
        collet,
        d,
        C,
        "propose_next",
        {"mode": "open", "objective": "remaining", "acceptance": ["proof"]},
        "next",
    )
    await report(h, collet, d, C, "report_final", {"artifacts": [artifact]})
    await h.dsl.worker.drive(collet.id, h.actor)
    assert h.search.call_count == 2
    assert h.search.call_args.kwargs["keyword"] == "remaining"
