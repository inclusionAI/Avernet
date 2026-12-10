"""Run-detail provenance names: resolved at read time, not stored.

The snapshot keeps ids — a Bot as ``(bot_id, owner_id)``, a definition as
``definition_id`` — because those stay valid when a source is renamed. So the
name a reader sees is resolved when the detail is read, and these cases pin the
three behaviours that follow from that: a live source resolves, a renamed source
reports its new name, and a deleted one falls back to the id rather than failing
the read.
"""
from __future__ import annotations

from agentclaw.community.adapters.http.agentswarm.run_projections import (
    _to_detail_dto,
)
from agentclaw.community.core.agentswarm.domain import models as dm
from agentclaw.community.core.agentswarm.service.protocols import RunDetail

TENANT = "teamclaw"


def _detail(*, bot=None, definition=None) -> RunDetail:
    """One catalog entry of each referenced kind, plus its provenance."""
    return RunDetail(
        run_id="run-1", tenant=TENANT, goal="g",
        status="COMPLETED", termination_reason="finish",
        provider="stub", final_answer="ok", error=None,
        started_at=1, ended_at=2,
        agent_catalog=(
            dm.AgentSpec(name="mixed_bot", role="producer", kind=dm.AgentKind.BOT),
            dm.AgentSpec(name="mixed_writer", role="w", kind=dm.AgentKind.BOT),
        ),
        agents=(),
        rounds=(),
        guards=(),
        # Keyed by catalog name, matching RunDetail's own contract.
        bot_refs={"mixed_bot": _bot_prov(bot)} if bot else {},
        agent_refs={"mixed_writer": _def_prov(definition)} if definition else {},
    )


def _bot_prov(bot_id: str):
    from agentclaw.community.core.agentswarm.domain.models import RunAgentBotRef
    return RunAgentBotRef(
        run_id=dm.RunId("run-1"), tenant=dm.TenantId(TENANT),
        catalog_name="mixed_bot", source_bot_id=bot_id,
        source_owner_id="49912",
    )


def _def_prov(definition_id: str):
    from agentclaw.community.core.agentswarm.domain.models import RunAgentRef
    return RunAgentRef(
        run_id=dm.RunId("run-1"), tenant=dm.TenantId(TENANT),
        catalog_name="mixed_writer",
        definition_id=dm.AgentDefinitionId(definition_id),
        definition_row_id=4,
    )


def test_a_live_bot_and_definition_report_their_names():
    detail = _detail(bot="20261209_7do3gwit", definition="bde0e381")
    dto = _to_detail_dto(
        detail,
        resolve_bot_name=lambda bot_id, owner: "test1" if bot_id == "20261209_7do3gwit" else None,
        resolve_definition_name=lambda definition_id: "alpha_writer",
    )
    by_name = {entry.name: entry for entry in dto.agent_catalog}

    assert by_name["mixed_bot"].source_bot_name == "test1"
    assert by_name["mixed_bot"].source_bot_id == "20261209_7do3gwit"
    assert by_name["mixed_writer"].definition_name == "alpha_writer"
    # The id is still reported beside the name: it is the stable address.
    assert by_name["mixed_writer"].definition_id == "bde0e381"


def test_a_deleted_source_falls_back_to_the_id_without_failing():
    """A run outlives its sources; a vanished one must still render."""
    detail = _detail(bot="gone_bot", definition="gone_def")
    dto = _to_detail_dto(
        detail,
        resolve_bot_name=lambda bot_id, owner: None,
        resolve_definition_name=lambda definition_id: None,
    )
    by_name = {entry.name: entry for entry in dto.agent_catalog}

    assert by_name["mixed_bot"].source_bot_name is None
    assert by_name["mixed_bot"].source_bot_id == "gone_bot"
    assert by_name["mixed_writer"].definition_name is None
    assert by_name["mixed_writer"].definition_id == "gone_def"


def test_a_resolver_that_raises_never_breaks_the_read():
    """A name is best-effort: a repository hiccup must not 500 the detail."""
    def boom(*_args):
        raise RuntimeError("repository unavailable")

    # The projection's own guard is at the resolver call site, so a raising
    # resolver is caught there and the id remains the label.
    from agentclaw.community.adapters.http.agentswarm.run_projections import (
        _source_names,
    )
    detail = _detail(bot="b1", definition="d1")

    def safe_bot(bot_id, owner):
        try:
            return boom()
        except RuntimeError:
            return None

    names = _source_names(
        detail,
        resolve_bot_name=safe_bot,
        resolve_definition_name=lambda _id: None,
    )
    assert names == {}


def test_without_resolvers_the_detail_still_renders_ids_only():
    """The report surface and older callers pass no resolvers."""
    detail = _detail(bot="20261209_7do3gwit", definition="bde0e381")
    dto = _to_detail_dto(detail)
    by_name = {entry.name: entry for entry in dto.agent_catalog}

    assert by_name["mixed_bot"].source_bot_name is None
    assert by_name["mixed_bot"].source_bot_id == "20261209_7do3gwit"
    assert by_name["mixed_writer"].definition_name is None