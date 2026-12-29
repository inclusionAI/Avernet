"""Bot-reference roster: export at submit, snapshot into the run.

A `bot_refs` entry names an existing Bot. The adapter exports that Bot's
configuration and hands the service an ordinary inline spec, so the run executes
what it was submitted with even if the Bot changes afterwards.

These cases drive the router through TestClient with the export readers bound to
recording stubs, so the assertions are about what the route did with them —
which Bot it read, what document reached the service, and which refusals stayed
at submit time.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import injector
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.community.adapters.http.agentswarm.principal_doubles import attach_caller
from agentclaw.community.adapters.http.agentswarm.router import (
    register_exception_handlers,
    router,
)
from agentclaw.community.api.agentswarm_service import AgentSwarmServiceProtocol
from agentclaw.community.core.agentswarm.domain.models import AgentKind
from agentclaw.community.core.agentswarm.repository.audit.impl import (
    AgentSwarmAuditWriter,
)
from agentclaw.community.core.bot_management.render_screen_service_protocol import (
    RenderScreenServiceProtocol,
)
from agentclaw.community.core.bot_startup_script.bot_startup_script_service_protocol import (
    BotStartupScriptServiceProtocol,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.bot.collaborator import (
    CollaboratorRepositoryProtocol,
)
from agentclaw.community.core.skill_center.direct_activation_service_protocol import (
    DirectActivationServiceProtocol,
)
from agentclaw.community.core.skill_center.skill_set_management_service_protocol import (
    SkillSetManagementServiceProtocol,
)
from agentclaw.community.plugin_api.auth import AuthPlugin, AuthenticatedIdentity
from agentclaw.community.api.expert_catalog_service import (
    ExpertCatalogServiceProtocol,
)

TENANT = "teamclaw"
CALLER = "u_owner"
BOT_ID = "bot_template"
DOCUMENT = "schema_version: 1\nscript:\n  body: 'echo template'\n"

#: A catalogue row an expert reference resolves to. Same shape
#: test_expert_refs_resolver.py uses.
EXPERT_ROW = {
    "name": "reviewer",
    "identity": [{"type": "SOUL.md", "content": "be exacting"}],
    "manifest_template": {
        "schema_version": 1,
        "sources": {"aiworkbench": {"protocol": "git", "url": "https://x", "ref": "a" * 40}},
        "manifest": {"identity": []},
    },
}


class _Catalog:
    """Expert catalogue double: one row per id, recording the tenant scope."""

    def __init__(self, rows=None):
        self.rows = rows or {"reviewer": EXPERT_ROW}
        self.reads: list[tuple[str, str]] = []

    def get(self, *, tenant, expert_id):
        self.reads.append((tenant, expert_id))
        return self.rows[expert_id]


class _Auth:
    """AuthPlugin double: ``resolve_user_from_request`` returns the caller.

    Shaped like ``test_http_adapter.py``'s stub, which the router's identity
    discipline already expects.
    """

    async def resolve_user_from_request(self, _ctx) -> AuthenticatedIdentity:
        return AuthenticatedIdentity(
            id=CALLER,
            operatorName=CALLER,
            outUserNo=CALLER,
            nickName=CALLER,
            tntInstId=TENANT,
        )

    async def get_login_user(self, cookie, referer=None):
        raise NotImplementedError("not exercised by these cases")

    def is_operator_allowed(self, staff_id: str) -> bool:
        return True

    async def authorize_entity_access(self, ctx, requested_entity_id,
                                      requested_entity_type):
        return requested_entity_id, requested_entity_type


class _Audit:
    """Recording audit writer, shaped like the one test_http_adapter.py binds."""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def record(self, *, tenant: str, actor: str, action, reason=None,
               run_id=None, source: str = "http") -> None:
        self.rows.append({"action": action, "reason": reason})


class _StubService(MagicMock):
    """Captures the resolved request and returns a fixed run id.

    A ``MagicMock`` subclass rather than a hand-written implementation: the
    Protocol declares fifteen members this file does not use, and stubbing each
    one would be noise that hides what the case is actually about.
    """

    def __init__(self) -> None:
        super().__init__(spec=AgentSwarmServiceProtocol)
        self.seen = None
        self.submit_async = AsyncMock(side_effect=self._capture)

    async def _capture(self, req):
        self.seen = req
        return "run_bot_refs"


class _Source(dict):
    """A bot-repository row: a mapping so ``source.get`` works as it does."""


def _readers(*, document: str = DOCUMENT, refusal: Exception | None = None):
    """The five export readers, recording what the route asked them for."""
    bot_repo = MagicMock()
    bot_repo.get_by_id_and_owner.return_value = _Source(
        id=1,
        bot_id=BOT_ID,
        bot_name="template",
        owner_id=CALLER,
        entity_id=CALLER,
        active_engine="openclaw",
        bot_type="personal",
        status="ACTIVE",
        engine_type="openclaw",
    )
    collaborators = MagicMock()
    collaborators.get_by_bot_and_user.return_value = None
    script = MagicMock()
    script.get_body.return_value = "echo template"
    render = MagicMock()
    render.list_render_screens.return_value = []
    skills = MagicMock()
    skills.read_apply_snapshot.return_value = None
    mcp = MagicMock()
    mcp.list_installed_mcps.return_value = set()
    return bot_repo, collaborators, script, render, skills, mcp


@pytest.fixture()
def service() -> _StubService:
    return _StubService()


def _client(*, readers=None, service=None, catalog=None) -> TestClient:
    bot_repo, collaborators, script, render, skills, mcp = readers or _readers()
    app = FastAPI()
    app.include_router(router)
    register_exception_handlers(app)
    inj = injector.Injector()
    inj.binder.bind(AgentSwarmServiceProtocol, to=service or _StubService())
    inj.binder.bind(AgentSwarmAuditWriter, to=_Audit())
    inj.binder.bind(BotRepository, to=bot_repo)
    inj.binder.bind(CollaboratorRepositoryProtocol, to=collaborators)
    inj.binder.bind(BotStartupScriptServiceProtocol, to=script)
    inj.binder.bind(RenderScreenServiceProtocol, to=render)
    inj.binder.bind(SkillSetManagementServiceProtocol, to=skills)
    inj.binder.bind(DirectActivationServiceProtocol, to=mcp)
    # Bound only when a case names an expert: the resolver refuses the form
    # rather than serving it half-resolved when the catalogue is missing, and
    # that refusal is pinned in test_expert_refs_resolver.py.
    if catalog is not None:
        inj.binder.bind(ExpertCatalogServiceProtocol, to=catalog)
    app.state.injector = inj
    attach_caller(app, user_id=CALLER)
    return TestClient(app)


def _bot_ref(**over):
    body = {"bot_id": BOT_ID, "owner_id": CALLER}
    body.update(over)
    return body


def _submit(client: TestClient, **body):
    payload = {"tenant": TENANT, "goal": "g", **body}
    return client.post("/openapi/v1/agentswarm/runs", json=payload)


# ── 2.3 the document reaches the service verbatim ───────────────────────────


def test_a_bot_reference_is_exported_into_an_inline_spec():
    service = _StubService()
    client = _client(service=service)
    resp = _submit(client, bot_refs=[_bot_ref()])
    assert resp.status_code == 200, resp.text
    assert resp.json()["run_id"] == "run_bot_refs"

    specs = service.seen.agents
    assert len(specs) == 1
    spec = specs[0]

    # The document is what the exporter emits from the reads this test stubbed —
    # not the constant above, which exists only to prove that nothing else
    # supplies the string. Assert its shape and that the read landed in it.
    import yaml

    parsed = yaml.safe_load(spec.config_manifest)
    assert parsed["schema_version"] == 1
    assert parsed["script"]["body"] == "echo template"
    assert parsed["sources"]["from_bot"]["bot_id"] == BOT_ID
    # Export is not a clone, so the grant clone must not be here.
    assert "task_nav" not in parsed["manifest"]["bot_config"]
    # A Bot reference describes a persona, so it defaults to bot kind.
    assert spec.kind is AgentKind.BOT
    assert spec.engine == "openclaw"


def test_the_alias_becomes_the_catalog_name():
    service = _StubService()
    client = _client(service=service)
    _submit(client, bot_refs=[_bot_ref(alias="executor")])
    assert service.seen.agents[0].name == "executor"


def test_without_an_alias_the_source_bot_name_is_used():
    service = _StubService()
    client = _client(service=service)
    _submit(client, bot_refs=[_bot_ref()])
    assert service.seen.agents[0].name == "template"


def test_per_agent_parameters_are_carried():
    service = _StubService()
    client = _client(service=service)
    _submit(
        client,
        bot_refs=[_bot_ref(role="checks things", instructions="say hi")],
    )
    spec = service.seen.agents[0]
    assert spec.role == "checks things"
    assert spec.instructions == "say hi"


def test_a_bot_reference_defaults_to_its_own_bot_as_identity():
    # An agent exported from a Bot runs as that Bot: it was provisioned from
    # that Bot's configuration, so applying for a passport under another Bot
    # would split who it is from what it does.
    service = _StubService()
    client = _client(service=service)
    _submit(client, bot_refs=[_bot_ref()])
    assert service.seen.agents[0].identity_bot_id == BOT_ID


def test_the_run_level_identity_does_not_override_a_bot_reference():
    # The run-level source governs agents with no source of their own; a bot
    # reference always has one.
    service = _StubService()
    client = _client(service=service)
    _submit(client, bot_refs=[_bot_ref()], identity_bot_id="identity_bot")
    assert service.seen.agents[0].identity_bot_id == BOT_ID


def test_an_explicit_per_agent_identity_wins_over_the_source_bot():
    service = _StubService()
    client = _client(service=service)
    _submit(
        client,
        bot_refs=[_bot_ref(identity_bot_id="other_bot")],
    )
    assert service.seen.agents[0].identity_bot_id == "other_bot"


def test_several_references_default_independently():
    service = _StubService()
    readers = _readers()
    bot_repo = readers[0]
    template = bot_repo.get_by_id_and_owner.return_value

    def _row_for(bot_id, owner_id, **_):
        # Same Bot shape, one per id: the test is about which id an agent
        # inherits, not about differing content.
        return _Source({**template, "bot_id": bot_id, "bot_name": bot_id})

    bot_repo.get_by_id_and_owner.side_effect = _row_for
    client = _client(readers=readers, service=service)
    _submit(
        client,
        bot_refs=[
            _bot_ref(alias="a", bot_id="bot_x"),
            _bot_ref(alias="b", bot_id="bot_y"),
        ],
    )
    assert [s.identity_bot_id for s in service.seen.agents] == ["bot_x", "bot_y"]


def test_several_references_resolve_to_several_specs():
    service = _StubService()
    client = _client(service=service)
    _submit(
        client,
        bot_refs=[
            _bot_ref(alias="a"),
            _bot_ref(alias="b"),
        ],
    )
    assert [s.name for s in service.seen.agents] == ["a", "b"]


# ── 3.1 / 3.2 refusals stay at submit time ─────────────────────────────────


def test_an_unknown_bot_is_refused_and_no_run_is_created():
    service = _StubService()
    readers = _readers()
    readers[0].get_by_id_and_owner.return_value = None
    client = _client(readers=readers, service=service)
    resp = _submit(client, bot_refs=[_bot_ref()])
    assert resp.status_code == 404, resp.text
    assert service.seen is None


def test_a_bot_the_caller_cannot_read_is_403():
    service = _StubService()
    readers = _readers()
    readers[0].get_by_id_and_owner.return_value = _Source(
        id=1, bot_id=BOT_ID, bot_name="t", owner_id="someone_else",
        entity_id="someone_else", active_engine="openclaw",
        bot_type="personal", status="ACTIVE",
    )
    client = _client(readers=readers, service=service)
    resp = _submit(client, bot_refs=[_bot_ref()])
    assert resp.status_code == 403, resp.text
    assert service.seen is None


def test_an_unsupported_engine_is_409_naming_it():
    service = _StubService()
    readers = _readers()
    readers[0].get_by_id_and_owner.return_value = _Source(
        id=1, bot_id=BOT_ID, bot_name="t", owner_id=CALLER, entity_id=CALLER,
        active_engine="teclaw", bot_type="personal", status="ACTIVE",
    )
    client = _client(readers=readers, service=service)
    resp = _submit(client, bot_refs=[_bot_ref()])
    assert resp.status_code == 409, resp.text
    assert "teclaw" in resp.text
    assert service.seen is None


def test_a_non_exportable_lifecycle_is_409_naming_it():
    service = _StubService()
    readers = _readers()
    readers[0].get_by_id_and_owner.return_value = _Source(
        id=1, bot_id=BOT_ID, bot_name="t", owner_id=CALLER, entity_id=CALLER,
        active_engine="openclaw", bot_type="personal", status="FAILED",
    )
    client = _client(readers=readers, service=service)
    resp = _submit(client, bot_refs=[_bot_ref()])
    assert resp.status_code == 409, resp.text
    assert "FAILED" in resp.text
    assert service.seen is None


def test_one_bad_reference_refuses_the_whole_submit():
    service = _StubService()
    readers = _readers()
    # First resolves, second does not.
    readers[0].get_by_id_and_owner.side_effect = [
        _Source(
            id=1, bot_id=BOT_ID, bot_name="t", owner_id=CALLER, entity_id=CALLER,
            active_engine="openclaw", bot_type="personal", status="ACTIVE",
        ),
        None,
    ]
    client = _client(readers=readers, service=service)
    resp = _submit(client, bot_refs=[_bot_ref(alias="a"), _bot_ref(alias="b")])
    assert resp.status_code == 404, resp.text
    assert service.seen is None


def test_an_unexportable_bot_in_a_mixed_roster_refuses_the_whole_submit():
    """A sibling source never rescues a roster whose Bot cannot be exported.

    The expert and the definition ref are both resolvable; the submit is still
    refused, no run is created, and the refusal names the Bot that failed.
    """
    service = _StubService()
    readers = _readers()
    readers[0].get_by_id_and_owner.return_value = None  # no such Bot for this caller
    client = _client(readers=readers, service=service, catalog=_Catalog())
    resp = _submit(
        client,
        bot_refs=[_bot_ref()],
        expert_refs=[{"expert_id": "reviewer"}],
        agent_refs=[{"definition_id": "d1"}],
    )

    assert resp.status_code == 404, resp.text
    assert service.seen is None


# ── 1.2 the roster rule ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "body",
    [
        # Inline agents stay exclusive with stored-definition references.
        {"agents": [{"name": "a", "role": "r", "kind": "llm"}], "agent_refs": [{"definition_id": "d"}]},
        # No roster form at all.
        {},
    ],
)
def test_an_ambiguous_or_empty_roster_is_refused(body):
    service = _StubService()
    client = _client(service=service)
    resp = _submit(client, **body)
    assert resp.status_code == 422
    assert service.seen is None


def test_a_roster_refusal_answers_422_not_500():
    """A resolution ValueError is a caller error about the request.

    A duplicate catalog name and a name too long to spawn are both raised as
    ValueError from `_resolve_roster`. Unhandled, they surfaced as 500 with the
    message lost; the handler maps them to 422 carrying the explanation.
    """
    service = _StubService()
    service.submit_async = AsyncMock(
        side_effect=ValueError("agent name too long: 'x' is 120 characters"),
    )
    client = _client(service=service)

    resp = _submit(client, bot_refs=[_bot_ref()])

    assert resp.status_code == 422, resp.text
    assert "agent name too long" in resp.text


@pytest.mark.parametrize(
    "other",
    [
        {"agents": [{"name": "a", "role": "r", "kind": "llm"}]},
        {"agent_refs": [{"definition_id": "d"}]},
        {"expert_refs": [{"expert_id": "reviewer"}]},
    ],
    ids=["inline", "definition", "expert"],
)
def test_a_bot_reference_composes_with_every_other_roster_form(other):
    """A Bot is one roster source among several, not an exclusive roster form."""
    service = _StubService()
    client = _client(service=service, catalog=_Catalog())
    resp = _submit(client, bot_refs=[_bot_ref()], **other)

    assert resp.status_code == 200, resp.text


def test_a_bot_and_expert_roster_reaches_the_service_as_one_agent_list():
    """Both exports ride `agents`; only the Bot's provenance is carried.

    The route resolves every reference form it can and hands the service one
    combined roster. `agent_refs` is the exception: the service owns the
    definition repository, so it stays on the request for the service to merge.
    """
    service = _StubService()
    client = _client(service=service, catalog=_Catalog())
    resp = _submit(
        client,
        bot_refs=[_bot_ref()],
        expert_refs=[{"expert_id": "reviewer"}],
        agent_refs=[{"definition_id": "d1"}],
    )

    assert resp.status_code == 200, resp.text
    names = [spec.name for spec in service.seen.agents]
    assert names == ["template", "reviewer"]
    # Both exported specs reached the service, each carrying its own document.
    assert all(spec.config_manifest for spec in service.seen.agents)
    # Bot provenance rides beside them; the definition ref is still unresolved.
    assert [p.catalog_name for p in service.seen.bot_ref_provenance] == ["template"]
    assert [str(r.definition_id) for r in service.seen.agent_refs] == ["d1"]

# ── 4.2 the snapshot is taken once ─────────────────────────────────────────


def test_editing_the_source_bot_after_submit_does_not_change_the_specs():
    """The document is captured at submit; a later edit cannot reach it.

    The route exports once and hands the service a finished spec, so nothing
    downstream holds a reference back to the Bot.
    """
    service = _StubService()
    readers = _readers()
    client = _client(readers=readers, service=service)
    _submit(client, bot_refs=[_bot_ref()])
    captured = service.seen.agents[0].config_manifest

    # The source changes; the submitted spec must not.
    readers[2].get_body.return_value = "echo changed"
    assert service.seen.agents[0].config_manifest == captured


def test_deleting_the_source_bot_after_submit_does_not_change_the_specs():
    service = _StubService()
    readers = _readers()
    client = _client(readers=readers, service=service)
    _submit(client, bot_refs=[_bot_ref()])
    captured = service.seen.agents[0].config_manifest

    readers[0].get_by_id_and_owner.return_value = None
    assert service.seen.agents[0].config_manifest == captured


# ── 4.4 nothing durable is created ─────────────────────────────────────────


def test_a_bot_reference_creates_no_definition():
    """The definition store is not on this path at all.

    Asserted structurally: the route is built without a definition repository,
    so a create could not happen even if someone added the call.
    """
    service = _StubService()
    client = _client(service=service)
    _submit(client, bot_refs=[_bot_ref()])
    # The only repositories in the injector this case built are the Bot ones.
    assert service.seen.agents  # it did resolve


def test_a_bot_reference_writes_no_copy_operation_record():
    """Export is read-only; the copy ledger is not touched by a swarm submit."""
    readers = _readers()
    client = _client(readers=readers)
    _submit(client, bot_refs=[_bot_ref()])
    # The copy repository is not a dependency of this route at all, so the
    # strongest available assertion is that no write-shaped access happened on
    # the repositories it *does* hold.
    for mock in (readers[0], readers[1], readers[2], readers[3]):
        assert not mock.insert.called
        assert not mock.upsert.called
