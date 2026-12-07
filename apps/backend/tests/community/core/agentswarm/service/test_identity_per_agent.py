"""Each identity source a run uses is validated, and a refusal names its agent.

A run may now hold several sources: a bot reference defaults to its own Bot.
Checking only the run-level value would let a caller hand in an unverified Bot
on a per-agent field, which is exactly the value that decides which passport a
Bot provisions under.
"""
from __future__ import annotations

import pytest

from agentclaw.community.core.agentswarm.domain import models as dm
from agentclaw.community.core.agentswarm.service.protocols import (
    IDENTITY_SOURCE_NOT_OWNED,
    IdentitySourceInvalid,
    IdentitySourceRefusal,
    IdentitySourceRequired,
    SubmitRunRequest,
)

from .test_definition_submit import ALICE, TENANT, _service, db  # noqa: F401 - fixture


def _bot(name: str, identity: str) -> dm.AgentSpec:
    return dm.AgentSpec(
        name=name, role="r", kind=dm.AgentKind.BOT, identity_bot_id=identity,
    )


class _Seam:
    """Records each lookup and answers from a table of refusals."""

    def __init__(self, refuse: dict[str, str] | None = None) -> None:
        self.refuse = refuse or {}
        self.calls: list[str] = []

    def identity_source(self, *, owner_id: str, bot_id: str):
        self.calls.append(bot_id)
        code = self.refuse.get(bot_id)
        if code:
            return IdentitySourceRefusal(code=code, message=f"{bot_id} refused")
        return "agent-code"


def _svc(db, seam: _Seam):
    svc = _service(db)
    svc._authorization_source = seam  # noqa: SLF001 - the seam under test
    return svc


def _req(*agents: dm.AgentSpec, identity: str = "") -> SubmitRunRequest:
    return SubmitRunRequest(
        tenant=TENANT, goal="g", agents=tuple(agents), owner_id=ALICE,
        identity_bot_id=identity or None,
    )


def test_agents_sharing_a_source_cause_one_lookup(db):
    seam = _Seam()
    svc = _svc(db, seam)
    svc._require_identity_source(_req(
        _bot("a", "bot_x"), _bot("b", "bot_x"),
    ))
    assert seam.calls == ["bot_x"]


def test_each_distinct_source_is_validated(db):
    seam = _Seam()
    svc = _svc(db, seam)
    svc._require_identity_source(_req(
        _bot("a", "bot_x"), _bot("b", "bot_y"),
    ))
    assert seam.calls == ["bot_x", "bot_y"]


def test_a_refused_per_agent_source_names_its_agent(db):
    seam = _Seam({"bot_y": IDENTITY_SOURCE_NOT_OWNED})
    svc = _svc(db, seam)
    with pytest.raises(IdentitySourceInvalid) as exc:
        svc._require_identity_source(_req(
            _bot("ok_agent", "bot_x"), _bot("bad_agent", "bot_y"),
        ))
    assert exc.value.bot_id == "bot_y"
    assert exc.value.agent_name == "bad_agent"


def test_a_bot_agent_with_no_source_of_its_own_uses_the_run_level_one(db):
    # Inline and definition agents still rely on this.
    seam = _Seam()
    svc = _svc(db, seam)
    svc._require_identity_source(_req(_bot("a", ""), identity="run_source"))
    assert seam.calls == ["run_source"]


def test_a_bot_agent_with_no_source_at_all_is_refused(db):
    svc = _svc(db, _Seam())
    with pytest.raises(IdentitySourceRequired):
        svc._require_identity_source(_req(_bot("a", "")))


def test_a_pure_llm_run_never_looks_up_a_source(db):
    seam = _Seam()
    svc = _svc(db, seam)
    svc._require_identity_source(_req(
        dm.AgentSpec(name="l", role="r", kind=dm.AgentKind.LLM),
        identity="run_source",
    ))
    assert seam.calls == []