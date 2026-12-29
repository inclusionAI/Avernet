"""agentswarm HTTP surface for the bot-create human gate (tasks 3.1/3.2).

Serializer pins: run detail serializes the additive ``authorization``
descriptor per parked agent (independently, one per agent) and keeps every
pre-existing field untouched for agents not parked (fast path
included). Stream pins: the SSE ``agent`` event kind carries the gate
deltas — one event per gate crossing, none for unchanged polls, none for
the auto-issued/normal provisioning path, and a stream attaching mid-park
surfaces the pending gate exactly once.
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
import injector

from tests.community.adapters.http.agentswarm.principal_doubles import attach_caller
from agentclaw.community.adapters.http.agentswarm.router import (
    authorization_gate_deltas, register_exception_handlers, router,
)
from agentclaw.community.core.agentswarm.domain import models as dm
from agentclaw.community.core.agentswarm.service.protocols import (
    AgentAuthorizationState, AgentDetailItem, AgentMessageDetail,
    AgentResultDetail, BotAuthorizationDescriptor,
    GuardEventDetailItem, RoundDetailItem, RunDetail, RunEvents,
    SubmitRunRequest,
)
from agentclaw.community.core.agentswarm.repository.audit.impl import (
    AgentSwarmAuditWriter, AuditAction,
)
from agentclaw.community.plugin_api.auth import AuthPlugin, AuthenticatedIdentity
from agentclaw.community.api.agentswarm_service import (
    AgentSwarmServiceProtocol,
)

TENANT = "tenant-a"
STAFF_ID = "staff-1"

GATE = dm.BotState.AWAITING_AUTHORIZATION.value
DEADLINE = "2026-11-20T10:10:00"
DEADLINE_2 = "2026-11-20T11:11:00"


class StubAgentSwarmService:

    def __init__(self) -> None:
        self.run = dm.Run(
            run_id=dm.RunId("run-1"),
            tenant=dm.TenantId(TENANT),
            goal="analyze the build logs",
            agent_catalog=(dm.AgentSpec(name="r1", role="research"),),
            provider=dm.ProviderKind("stub"),
            request_metadata=dm.RequestMetadata(),
            status=dm.RunStatus.RUNNING,
            started_at=dm.EpochMillis(1),
        )
        self.detail: RunDetail | None = None
        self.events_queue: list[RunEvents] = []
        self.run_events_calls: int = 0

    async def submit_async(self, req: SubmitRunRequest) -> str:
        raise NotImplementedError

    async def submit_sync(self, req: SubmitRunRequest) -> dm.Run:
        raise NotImplementedError

    def get_run(self, run_id: str, tenant: str) -> dm.Run | None:
        if run_id != self.run.run_id or tenant != TENANT:
            return None
        return self.run

    def list_runs(self, tenant: str, status: dm.RunStatus | None = None,
                  *, page: int = 1, page_size: int = 20,
                  owner_id: str | None = None) -> dm.RunPage:
        raise NotImplementedError

    def run_events(self, run_id: str, tenant: str, after_agent_id: int = 0,
                   after_round_id: int = 0, after_event: int = 0) -> RunEvents:
        self.run_events_calls += 1
        if self.events_queue:
            return self.events_queue.pop(0)
        # Drain: terminal so the SSE loop ends deterministically.
        return RunEvents(
            agents=(), rounds=(), guards=(),
            run_status=dm.RunStatus.COMPLETED,
            terminal=dm.RunStatus.COMPLETED,
        )

    def get_run_detail(self, run_id: str, tenant: str) -> RunDetail | None:
        if run_id != self.run.run_id or tenant != TENANT:
            return None
        return self.detail

    async def cancel(self, run_id: str, tenant: str) -> str:
        raise NotImplementedError


class StubAuthPlugin:

    def __init__(self) -> None:
        pass

    async def resolve_user_from_request(self, ctx) -> AuthenticatedIdentity:
        return AuthenticatedIdentity(
            id="auth-user-1",
            operatorName="auth-user-1",
            outUserNo=STAFF_ID,
            nickName="Auth User",
            tntInstId=TENANT,
        )

    async def get_login_user(self, cookie: str, referer: str | None = None):
        raise NotImplementedError

    def is_operator_allowed(self, staff_id: str) -> bool:
        return True

    async def authorize_entity_access(self, ctx, requested_entity_id,
                                      requested_entity_type):
        return requested_entity_id, requested_entity_type


class RecordingAuditWriter:

    def record(self, *, tenant: str, actor: str, action: AuditAction,
               reason: str | None = None, run_id: str | None = None,
               source: str = "http") -> None:
        pass


@pytest.fixture()
def stub():
    return StubAgentSwarmService()


@pytest.fixture()
def client(stub) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    register_exception_handlers(app)
    inj = injector.Injector()
    inj.binder.bind(AgentSwarmServiceProtocol, to=stub)
    inj.binder.bind(AgentSwarmAuditWriter, to=RecordingAuditWriter())
    app.state.injector = inj
    attach_caller(app, user_id=STAFF_ID)
    return TestClient(app)


def _read_sse(resp) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    event_name = None
    for line in resp.iter_lines():
        if line.startswith("event:"):
            event_name = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            import json
            events.append((event_name, json.loads(line.split(":", 1)[1])))
    return events


def _snapshot(agent_id: str, bot_id: str, bot_state: str, *,
              name: str = "scout",
              authorization: BotAuthorizationDescriptor | None = None,
              ) -> AgentAuthorizationState:
    return AgentAuthorizationState(
        agent_id=agent_id, name=name, status="RUNNING", kind="bot",
        spawn_round=0, bot_id=bot_id, bot_state=bot_state,
        authorization=authorization,
    )


def _descriptor(iframe: str, redirect: str, deadline: str,
                application_id: str = "") -> BotAuthorizationDescriptor:
    return BotAuthorizationDescriptor(
        state=dm.BotState.AWAITING_AUTHORIZATION.value,
        iframe_url=iframe, redirect_url=redirect, deadline=deadline,
        application_id=application_id,
    )


def _parked_snapshot(agent_id: str, bot_id: str, iframe: str,
                     deadline: str) -> AgentAuthorizationState:
    return _snapshot(
        agent_id, bot_id, GATE,
        authorization=_descriptor(iframe, f"{iframe}/done", deadline),
    )


# ── run detail serialization ────────────────────────────────────────────────


def _mk_detail_item(name: str, *, agent_id: str, bot_id: str | None,
                    bot_state: str | None,
                    authorization: BotAuthorizationDescriptor | None,
                    ) -> AgentDetailItem:
    return AgentDetailItem(
        agent_id=agent_id, name=name, role="research", kind="bot",
        status="RUNNING", parent_agent_id=None, depth=0, spawn_round=0,
        idempotency_key=f"idem-{name}", attempts=1, bot_id=bot_id,
        bot_state=bot_state, error=None, output={"ok": True},
        started_at=1, ended_at=None,
        result=AgentResultDetail(payload=None, artifact_key=None,
                                 routed_at=1234),
        attempt_ledger=(), messages=(
            AgentMessageDetail(
                message_id="msg-1", agent_id=agent_id, seq=1,
                role="assistant", content="done", decision=None,
                token_usage=None, artifact_key=None, created_at=20,
            ),
        ),
        authorization=authorization,
    )


def _detail_with(agents: tuple[AgentDetailItem, ...]) -> RunDetail:
    return RunDetail(
        run_id="run-1", tenant=TENANT, goal="analyze the build logs",
        status="RUNNING", termination_reason=None,
        provider="stub", final_answer=None, error=None,
        started_at=1, ended_at=None,
        agent_catalog=(dm.AgentSpec(name="r1", role="research"),),
        agents=agents,
        rounds=(RoundDetailItem(
            round_id="round-1", stage_index=0, orchestrator_steps=2,
            slowest_attempt_steps=3, cohort_agent_ids=("agent-1",),
            started_at=10, ended_at=None,
        ),),
        guards=(GuardEventDetailItem(
            event_id="ev-1", agent_id=None, kind="width_exceeded",
            details={"max": 8}, created_at=30,
        ),),
    )


class TestRunDetailAuthorization:

    def test_parked_agents_serialize_independent_descriptors(
            self, client, stub):
        stub.detail = _detail_with((
            _mk_detail_item(
                "scout", agent_id="agent-1", bot_id="agent_swarm_a1",
                bot_state=GATE,
                authorization=_descriptor(
                    "https://tcauthmng.example/consent?app=p1",
                    "https://tcauthmng.example/done-p1",
                    DEADLINE,
                    "sim-passport-a1",
                ),
            ),
            _mk_detail_item(
                "writer", agent_id="agent-2", bot_id="agent_swarm_a2",
                bot_state=GATE,
                authorization=_descriptor(
                    "https://tcauthmng.example/consent?app=p2",
                    "https://tcauthmng.example/done-p2",
                    DEADLINE_2,
                    "sim-passport-a2",
                ),
            ),
        ))
        resp = client.get(
            "/openapi/v1/agentswarm/runs/run-1/detail",
            params={"tenant": TENANT},
        )
        assert resp.status_code == 200
        scout, writer = resp.json()["agents"]

        assert scout["bot_state"] == GATE
        assert scout["authorization"] == {
            "state": GATE,
            "iframe_url": "https://tcauthmng.example/consent?app=p1",
            "redirect_url": "https://tcauthmng.example/done-p1",
            "deadline": DEADLINE,
            "application_id": "sim-passport-a1",
        }
        assert writer["authorization"] == {
            "state": GATE,
            "iframe_url": "https://tcauthmng.example/consent?app=p2",
            "redirect_url": "https://tcauthmng.example/done-p2",
            "deadline": DEADLINE_2,
            "application_id": "sim-passport-a2",
        }
        # Independence: the two payloads never bleed into each other.
        assert (scout["authorization"]["iframe_url"]
                != writer["authorization"]["iframe_url"])
        assert (scout["authorization"]["deadline"]
                != writer["authorization"]["deadline"])

    def test_nonparked_agent_response_is_prechange_shape(
            self, client, stub):
        stub.detail = _detail_with((
            _mk_detail_item(
                "fast", agent_id="agent-1", bot_id="agent_swarm_a1",
                bot_state=dm.BotState.READY.value, authorization=None,
            ),
        ))
        resp = client.get(
            "/openapi/v1/agentswarm/runs/run-1/detail",
            params={"tenant": TENANT},
        )
        assert resp.status_code == 200
        agent = resp.json()["agents"][0]

        # Regression: every pre-existing field keeps its pre-change value,
        # and the additive gate field is null for a non-parked agent.
        assert agent["agent_id"] == "agent-1"
        assert agent["name"] == "fast"
        assert agent["role"] == "research"
        assert agent["kind"] == "bot"
        assert agent["status"] == "RUNNING"
        assert agent["parent_agent_id"] is None
        assert agent["depth"] == 0
        assert agent["spawn_round"] == 0
        assert agent["idempotency_key"] == "idem-fast"
        assert agent["attempts"] == 1
        assert agent["bot_id"] == "agent_swarm_a1"
        assert agent["bot_state"] == "READY"
        assert agent["error"] is None
        assert agent["output"] == {"ok": True}
        assert agent["started_at"] == 1
        assert agent["ended_at"] is None
        assert agent["result"]["routed_at"] == 1234
        assert agent["attempt_ledger"] == []
        assert len(agent["messages"]) == 1
        assert agent["authorization"] is None


# ── SSE gate deltas ──────────────────────────────────────────────────────────


def _events(snapshot: tuple[AgentAuthorizationState, ...],
            status: dm.RunStatus = dm.RunStatus.RUNNING) -> RunEvents:
    return RunEvents(
        agents=(), rounds=(), guards=(),
        run_status=status,
        terminal=None if status is dm.RunStatus.RUNNING else status,
        agent_authorizations=snapshot,
    )


class TestAuthorizationGateDeltasPure:

    def test_entering_the_gate_emits_with_the_descriptor(self):
        deltas = authorization_gate_deltas({}, (
            _parked_snapshot("agent-1", "agent_swarm_a1",
                             "https://tcauthmng.example/consent?app=p1",
                             DEADLINE),
        ))
        (delta,) = deltas
        assert delta == {
            "agent_id": "agent-1", "name": "scout", "status": "RUNNING",
            "kind": "bot", "spawn_round": 0,
            "bot_id": "agent_swarm_a1", "bot_state": GATE,
            "authorization": {
                "state": GATE,
                "iframe_url": "https://tcauthmng.example/consent?app=p1",
                "redirect_url":
                    "https://tcauthmng.example/consent?app=p1/done",
                "deadline": DEADLINE,
                "application_id": "",
            },
        }

    def test_unchanged_park_emits_nothing(self):
        parked = _parked_snapshot("agent-1", "agent_swarm_a1",
                                  "https://x.example/c", DEADLINE)
        assert authorization_gate_deltas(
            {"agent-1": GATE}, (parked,),
        ) == []

    def test_unchanged_provisioning_emits_nothing(self):
        fast = _snapshot("agent-1", "agent_swarm_a1", "PROVISIONING")
        assert authorization_gate_deltas(
            {"agent-1": "PROVISIONING"}, (fast,),
        ) == []

    def test_auto_issue_fast_path_provisioning_to_ready_emits_nothing(self):
        fast = _snapshot("agent-1", "agent_swarm_a1", "READY")
        assert authorization_gate_deltas(
            {"agent-1": "PROVISIONING"}, (fast,),
        ) == []

    def test_issued_exit_emits_once_without_descriptor_fields(self):
        resumed = _snapshot("agent-1", "agent_swarm_a1", "PROVISIONING")
        (delta,) = authorization_gate_deltas(
            {"agent-1": GATE}, (resumed,),
        )
        assert delta["bot_state"] == "PROVISIONING"
        assert "authorization" not in delta

    def test_rejected_and_expired_exits_describe_the_terminal_state(self):
        rejected = _snapshot("agent-1", "agent_swarm_a1",
                            dm.BotState.AUTHORIZATION_REJECTED.value)
        expired = _snapshot("agent-2", "agent_swarm_a2",
                            dm.BotState.AUTHORIZATION_EXPIRED.value)
        deltas = authorization_gate_deltas(
            {"agent-1": GATE, "agent-2": GATE}, (rejected, expired),
        )
        by_agent = {d["agent_id"]: d for d in deltas}
        assert by_agent["agent-1"]["bot_state"] == "AUTHORIZATION_REJECTED"
        assert by_agent["agent-2"]["bot_state"] == "AUTHORIZATION_EXPIRED"
        assert all("authorization" not in d for d in deltas)

    def test_two_agents_cross_independently(self):
        still_parked = _parked_snapshot("agent-1", "agent_swarm_a1",
                                        "https://x.example/1", 1)
        exiting = _snapshot("agent-2", "agent_swarm_a2", "PROVISIONING")
        deltas = authorization_gate_deltas(
            {"agent-2": GATE}, (still_parked, exiting),
        )
        assert [d["agent_id"] for d in deltas] == ["agent-1", "agent-2"]

    def test_issued_exit_to_ready_directly_emits_once(self):
        ready = _snapshot("agent-1", "agent_swarm_a1", "READY")
        deltas = authorization_gate_deltas({"agent-1": GATE}, (ready,))
        assert len(deltas) == 1
        assert deltas[0]["bot_state"] == "READY"


class TestStreamEmitsGateDeltas:

    def test_stream_park_then_unchanged_then_issued(self, client, stub):
        parked = _parked_snapshot(
            "agent-1", "agent_swarm_a1",
            "https://tcauthmng.example/consent?app=p1", DEADLINE,
        )
        stub.events_queue = [
            _events((parked,)),
            _events((parked,)),
            _events((_snapshot("agent-1", "agent_swarm_a1", "PROVISIONING"),)),
        ]
        with client.stream(
            "GET", "/openapi/v1/agentswarm/runs/run-1/events",
            params={"tenant": TENANT},
        ) as resp:
            events = _read_sse(resp)

        assert events[0][0] == "status"
        deltas = [data for name, data in events
                  if name == "agent" and "bot_state" in data["data"]]
        assert [name for name, _ in events] == [
            "status", "agent", "progress", "progress",
            "agent", "progress", "terminal",
        ]
        # Exactly one enter, one exit; the unchanged middle poll emitted
        # none.
        assert len(deltas) == 2
        assert deltas[0]["data"]["bot_state"] == GATE
        assert deltas[0]["data"]["authorization"]["iframe_url"] == \
            "https://tcauthmng.example/consent?app=p1"
        assert deltas[1]["data"]["bot_state"] == "PROVISIONING"
        assert "authorization" not in deltas[1]["data"]

    def test_stream_resolves_rejected_terminal_state(self, client, stub):
        parked = _parked_snapshot("agent-1", "agent_swarm_a1",
                                  "https://x.example/c", DEADLINE)
        rejected = _snapshot(
            "agent-1", "agent_swarm_a1",
            dm.BotState.AUTHORIZATION_REJECTED.value,
        )
        stub.events_queue = [
            _events((parked,)),
            _events((rejected,)),
        ]
        with client.stream(
            "GET", "/openapi/v1/agentswarm/runs/run-1/events",
            params={"tenant": TENANT},
        ) as resp:
            events = _read_sse(resp)

        deltas = [data["data"] for name, data in events
                  if name == "agent" and "bot_state" in data["data"]]
        assert len(deltas) == 2
        assert deltas[1]["bot_state"] == "AUTHORIZATION_REJECTED"
        assert "authorization" not in deltas[1]

    def test_stream_fast_path_never_emits_a_gate_delta(self, client, stub):
        stub.events_queue = [
            _events((_snapshot("agent-1", "agent_swarm_a1", "PROVISIONING"),)),
            _events((_snapshot("agent-1", "agent_swarm_a1", "READY"),)),
        ]
        with client.stream(
            "GET", "/openapi/v1/agentswarm/runs/run-1/events",
            params={"tenant": TENANT},
        ) as resp:
            events = _read_sse(resp)

        assert all(
            "bot_state" not in data["data"] for name, data in events
            if name == "agent"
        )

    def test_stream_attaching_mid_park_surfaces_the_gate_once(
            self, client, stub):
        parked = _parked_snapshot(
            "agent-1", "agent_swarm_a1",
            "https://tcauthmng.example/consent?app=p1", DEADLINE,
        )
        stub.events_queue = [
            _events((parked,)),
            _events((parked,)),
            _events((parked,)),
        ]
        with client.stream(
            "GET", "/openapi/v1/agentswarm/runs/run-1/events",
            params={"tenant": TENANT},
        ) as resp:
            events = _read_sse(resp)

        deltas = [data["data"] for name, data in events
                  if name == "agent" and "bot_state" in data["data"]]
        assert len(deltas) == 1
        assert deltas[0]["authorization"]["deadline"] == DEADLINE

# ── run-detail provenance name resolution ──────────────────────────────────
#
# The DTO carries resolved names because the snapshot keeps only ids. The
# projection is pinned in test_provenance_names.py; these cases drive the two
# resolvers the route builds, which is the half that reaches the repositories.

class _BotRepo:
    def __init__(self, rows):
        self._rows = rows
        self.reads: list[tuple[str, str]] = []

    def get_by_id_and_owner(self, bot_id, owner_id):
        self.reads.append((bot_id, owner_id))
        return self._rows.get((bot_id, owner_id))


class _Definition:
    def __init__(self, name):
        self.name = name


class _DefinitionStub(StubAgentSwarmService):
    """Adds the definition read the name resolver calls."""

    def __init__(self, definitions):
        super().__init__()
        self._definitions = definitions
        self.definition_reads: list[tuple[str, str, str]] = []

    def get_definition(self, definition_id, tenant, owner_id):
        self.definition_reads.append((str(definition_id), tenant, owner_id))
        return self._definitions.get(str(definition_id))


def _provenance_detail() -> RunDetail:
    """One Bot-sourced entry and one definition-sourced entry."""
    from agentclaw.community.core.agentswarm.domain.models import (
        AgentDefinitionId, RunAgentBotRef, RunAgentRef,
    )
    return RunDetail(
        run_id="run-1", tenant=TENANT, goal="g",
        status="COMPLETED", termination_reason="finish",
        provider="stub", final_answer="ok", error=None,
        started_at=1, ended_at=2,
        agent_catalog=(
            dm.AgentSpec(name="from_bot", role="r", kind=dm.AgentKind.BOT),
            dm.AgentSpec(name="from_def", role="r", kind=dm.AgentKind.BOT),
        ),
        agents=(),
        rounds=(),
        guards=(),
        bot_refs={
            "from_bot": RunAgentBotRef(
                run_id=dm.RunId("run-1"), tenant=dm.TenantId(TENANT),
                catalog_name="from_bot", source_bot_id="bot_1",
                source_owner_id="owner-1",
            ),
        },
        agent_refs={
            "from_def": RunAgentRef(
                run_id=dm.RunId("run-1"), tenant=dm.TenantId(TENANT),
                catalog_name="from_def",
                definition_id=AgentDefinitionId("def-1"),
                definition_row_id=3,
            ),
        },
    )


def _provenance_client(stub, bot_repo) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    register_exception_handlers(app)
    inj = injector.Injector()
    inj.binder.bind(AgentSwarmServiceProtocol, to=stub)
    inj.binder.bind(AgentSwarmAuditWriter, to=RecordingAuditWriter())
    from agentclaw.community.core.repository.protocols.bot import BotRepository
    inj.binder.bind(BotRepository, to=bot_repo)
    app.state.injector = inj
    attach_caller(app, user_id=STAFF_ID)
    return TestClient(app)


def test_run_detail_resolves_a_bot_and_definition_name():
    stub = _DefinitionStub({"def-1": _Definition("alpha_writer")})
    stub.detail = _provenance_detail()
    bots = _BotRepo({("bot_1", "owner-1"): {"bot_name": "test1"}})
    client = _provenance_client(stub, bots)

    resp = client.get(f"/openapi/v1/agentswarm/runs/run-1/detail",
                      params={"tenant": TENANT})

    assert resp.status_code == 200, resp.text
    by_name = {entry["name"]: entry for entry in resp.json()["agent_catalog"]}
    assert by_name["from_bot"]["source_bot_name"] == "test1"
    assert by_name["from_def"]["definition_name"] == "alpha_writer"
    # The id is reported beside the name: it is the stable address.
    assert by_name["from_bot"]["source_bot_id"] == "bot_1"
    assert by_name["from_def"]["definition_id"] == "def-1"
    # The Bot is read by (id, owner): a bot_id alone is not unique.
    assert bots.reads == [("bot_1", "owner-1")]
    # The definition read is scoped to the caller.
    assert stub.definition_reads == [("def-1", TENANT, STAFF_ID)]


def test_run_detail_reports_only_ids_when_sources_are_gone():
    """A deleted source must not fail the read, and must not invent a name."""
    stub = _DefinitionStub({})
    stub.detail = _provenance_detail()
    bots = _BotRepo({})
    client = _provenance_client(stub, bots)

    resp = client.get(f"/openapi/v1/agentswarm/runs/run-1/detail",
                      params={"tenant": TENANT})

    assert resp.status_code == 200, resp.text
    by_name = {entry["name"]: entry for entry in resp.json()["agent_catalog"]}
    assert by_name["from_bot"]["source_bot_name"] is None
    assert by_name["from_def"]["definition_name"] is None
    assert by_name["from_bot"]["source_bot_id"] == "bot_1"
    assert by_name["from_def"]["definition_id"] == "def-1"


def test_run_detail_survives_a_repository_failure():
    """A name is best-effort: a failing lookup degrades, never 500s."""

    class Exploding:
        def get_by_id_and_owner(self, bot_id, owner_id):
            raise RuntimeError("bot repo unavailable")

    class ExplodingDefinitions(_DefinitionStub):
        def get_definition(self, definition_id, tenant, owner_id):
            raise RuntimeError("definition repo unavailable")

    stub = ExplodingDefinitions({})
    stub.detail = _provenance_detail()
    client = _provenance_client(stub, Exploding())

    resp = client.get("/openapi/v1/agentswarm/runs/run-1/detail",
                      params={"tenant": TENANT})

    assert resp.status_code == 200, resp.text
    by_name = {entry["name"]: entry for entry in resp.json()["agent_catalog"]}
    assert by_name["from_bot"]["source_bot_name"] is None
    assert by_name["from_def"]["definition_name"] is None


def test_run_detail_without_a_bot_binding_still_renders():
    """A deployment that never bound the Bot repository reports ids only."""
    stub = _DefinitionStub({})
    stub.detail = _provenance_detail()
    app = FastAPI()
    app.include_router(router)
    register_exception_handlers(app)
    inj = injector.Injector()
    inj.binder.bind(AgentSwarmServiceProtocol, to=stub)
    inj.binder.bind(AgentSwarmAuditWriter, to=RecordingAuditWriter())
    app.state.injector = inj
    attach_caller(app, user_id=STAFF_ID)

    resp = TestClient(app).get(
        "/openapi/v1/agentswarm/runs/run-1/detail", params={"tenant": TENANT},
    )

    assert resp.status_code == 200, resp.text
    by_name = {entry["name"]: entry for entry in resp.json()["agent_catalog"]}
    assert by_name["from_bot"]["source_bot_name"] is None
    assert by_name["from_bot"]["source_bot_id"] == "bot_1"

def test_the_bot_name_resolver_degrades_without_an_injector():
    """No injector (a bare app state) means ids only, never a failure.

    Driven directly: the route cannot exercise this branch because its own
    service dependency needs the injector too.
    """
    from types import SimpleNamespace

    from agentclaw.community.adapters.http.agentswarm.router import (
        _bot_name_resolver,
    )

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    resolve = _bot_name_resolver(request, STAFF_ID)

    assert resolve("bot_1", "owner-1") is None
