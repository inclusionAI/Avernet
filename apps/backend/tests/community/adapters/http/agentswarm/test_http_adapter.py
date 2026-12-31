"""agentswarm HTTP adapter tests: routes, DTO conversion, error mapping.

Drives the router through fastapi.testclient.TestClient with a stub
service injected on ``app.state`` — no database, no network.

Tenant contract (P0-3): tenant is an EXPLICIT per-request API parameter —
``SubmitRunDTO.tenant`` on submit, ``?tenant=`` everywhere else. The router
resolves an authenticated end-user first (anonymous → 401), a blank tenant
fails closed at validation (422/400), and a client-supplied
``X-Tenant-Id`` header is never read. Cross-tenant access is refused at
the data layer (repo scoping), so it is indistinguishable from an unknown
run: the same 404 both ways, no "forbidden" oracle.
"""
from __future__ import annotations

import html
import injector
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from agentclaw.community.adapters.http.agentswarm.router import (
    register_exception_handlers, router,
)
from agentclaw.community.core.agentswarm.repository.audit.impl import (
    AgentSwarmAuditWriter, AuditAction,
)
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.core.agentswarm.domain import models as dm
from tests.community.adapters.http.agentswarm.principal_doubles import (
    RejectingCaller,
    attach_caller,
)
from agentclaw.community.core.agentswarm.service.protocols import (
    AgentSwarmConfigError, AgentDetailItem, AgentEvent, AgentMessageDetail,
    AgentAttemptDetail, AgentResultDetail, GlobalRunLimitExceeded,
    GuardEventDetailItem, GuardEventSummary, IdentitySourceInvalid,
    IdentitySourceRequired, QueueDepthExceeded, RoundDetailItem,
    RoundEvent, RunDetail, RunEvents, SubmitRunRequest, TenantRunLimitExceeded,
    UserRunLimitExceeded,
    IDENTITY_SOURCE_NO_PASSPORT, IDENTITY_SOURCE_NOT_OWNED,
    IDENTITY_SOURCE_UNVERIFIED,
)
from agentclaw.community.api.agentswarm_service import (
    AgentSwarmServiceProtocol,
)


TENANT = "tenant-a"
STAFF_ID = "staff-1"


def _with_owner(run: dm.Run, owner_id: str) -> dm.Run:
    """The same run, attributed to another account."""
    import dataclasses

    return dataclasses.replace(run, owner_id=owner_id)


def _mk_run(status: dm.RunStatus = dm.RunStatus.COMPLETED) -> dm.Run:
    return dm.Run(
        run_id=dm.RunId("run-1"),
        tenant=dm.TenantId(TENANT),
        goal="analyze the build logs",
        agent_catalog=(dm.AgentSpec(name="r1", role="research"),),
        provider=dm.ProviderKind("stub"),
        request_metadata=dm.RequestMetadata(),
        status=status,
        started_at=dm.EpochMillis(1),
        ended_at=dm.EpochMillis(2),
        final_answer="the build broke in stage 3",
    )


def _mk_events(status: dm.RunStatus = dm.RunStatus.RUNNING) -> RunEvents:
    return RunEvents(
        agents=(
            AgentEvent(
                agent_id="agent-1", name="r1", status=dm.AgentStatus.RUNNING,
                kind=dm.AgentKind.LLM, spawn_round=0, row_cursor=1,
            ),
        ),
        rounds=(RoundEvent(round_id="round-1", stage_index=0,
                           cohort_size=1, row_cursor=1),),
        guards=(GuardEventSummary(kind=dm.GuardKind.DEDUPE_REJECT, row_cursor=1),),
        run_status=status,
        terminal=None if status is dm.RunStatus.RUNNING else status,
    )


class StubAgentSwarmService:

    def __init__(self) -> None:
        self.run = _mk_run()
        self.events: RunEvents | None = None
        self.run_events_calls: list[dict] = []
        self.detail: RunDetail | None = None
        self.detail_calls: list[tuple[str, str]] = []
        self.submitted: list[SubmitRunRequest] = []
        self.calls: list[str] = []
        self.list_calls: list[dict] = []
        self.cancelled: list[tuple[str, str]] = []
        self.active_counts: dict[str, int] = {}
        self.submit_error: Exception | None = None

    async def submit_async(self, req: SubmitRunRequest) -> str:
        if self.submit_error is not None:
            raise self.submit_error
        self.submitted.append(req)
        self.calls.append("submit_async")
        self.run.goal = req.goal
        return self.run.run_id

    async def submit_sync(self, req: SubmitRunRequest) -> dm.Run:
        if self.submit_error is not None:
            raise self.submit_error
        self.submitted.append(req)
        self.calls.append("submit_sync")
        self.run.goal = req.goal
        return self.run

    def get_run(self, run_id: str, tenant: str) -> dm.Run | None:
        if run_id != self.run.run_id or tenant != TENANT:
            return None
        return self.run

    def list_runs(self, tenant: str, status: dm.RunStatus | None = None,
                  *, page: int = 1, page_size: int = 20,
                  owner_id: str | None = None,
                  sort: str | None = None, order: str | None = None,
                  keyword: str | None = None) -> dm.RunPage:
        self.list_calls.append(
            {"tenant": tenant, "status": status, "page": page,
             "page_size": page_size, "owner_id": owner_id,
             "sort": sort, "order": order, "keyword": keyword}
        )
        return dm.RunPage(items=(self.run,), total=1, page=page, page_size=page_size)

    def run_events(self, run_id: str, tenant: str, after_agent_id: int = 0,
                   after_round_id: int = 0, after_event: int = 0) -> RunEvents:
        self.run_events_calls.append({
            "run_id": run_id, "tenant": tenant,
            "after_agent_id": after_agent_id,
            "after_round_id": after_round_id,
            "after_event": after_event,
        })
        if self.events is not None:
            return self.events
        return RunEvents(
            agents=(), rounds=(), guards=(),
            run_status=self.run.status,
            terminal=None if self.run.status is dm.RunStatus.RUNNING else self.run.status,
        )

    def get_run_detail(self, run_id: str, tenant: str) -> RunDetail | None:
        self.detail_calls.append((run_id, tenant))
        if run_id != self.run.run_id or tenant != TENANT:
            return None
        if self.detail is None:
            return None
        return self.detail

    async def cancel(self, run_id: str, tenant: str) -> str:
        self.cancelled.append((run_id, tenant))
        if run_id != self.run.run_id or tenant != TENANT:
            return "not_found"
        return self.run.status.value


class RecordingAuditWriter:

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def record(self, *, tenant: str, actor: str, action: AuditAction,
               reason: str | None = None, run_id: str | None = None,
               source: str = "http") -> None:
        self.rows.append({
            "tenant": tenant, "actor": actor, "action": action.value,
            "reason": reason, "run_id": run_id, "source": source,
        })


@pytest.fixture()
def stub() -> StubAgentSwarmService:
    return StubAgentSwarmService()


@pytest.fixture()
def audit() -> RecordingAuditWriter:
    return RecordingAuditWriter()


@pytest.fixture()
def client(stub, audit) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    register_exception_handlers(app)
    inj = injector.Injector()
    inj.binder.bind(AgentSwarmServiceProtocol, to=stub)
    inj.binder.bind(AgentSwarmAuditWriter, to=audit)
    app.state.injector = inj
    attach_caller(app)
    return TestClient(app)


def _spec_body(tenant: str = TENANT) -> dict:
    return {
        "tenant": tenant,
        "goal": "analyze the build logs",
        "agents": [
            {
                "name": "r1",
                "role": "research",
                "instructions": "scan logs",
                "kind": "llm",
                "model": "m1",
                "metadata": {"tier": "1"},
            }
        ],
        "provider": "stub",
        "model": "orchestrator-x",
        "idempotency_key": "idem-1",
    }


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


class TestTenantResolution:

    def test_body_tenant_used_without_header(self, client, stub):
        resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())
        assert resp.status_code == 200
        (req,) = stub.submitted
        assert req.tenant == TENANT

    def test_missing_body_tenant_is_422(self, client, stub):
        resp = client.post("/openapi/v1/agentswarm/runs", json={
            k: v for k, v in _spec_body().items() if k != "tenant"
        })
        assert resp.status_code == 422
        assert resp.json()["detail"][0]["loc"] == ["body", "tenant"]
        assert stub.submitted == []

    def test_missing_tenant_query_is_422_on_every_read(self, client, stub):
        # tenant is an explicit query parameter on the per-run routes: a
        # missing one fails closed at validation, before any route logic.
        for path in (
            "/openapi/v1/agentswarm/runs/run-1", "/openapi/v1/agentswarm/runs",
            "/openapi/v1/agentswarm/runs/run-1/events",
            "/openapi/v1/agentswarm/runs/run-1/report",
        ):
            assert client.get(path).status_code == 422, path
        assert client.post("/openapi/v1/agentswarm/runs/run-1/cancel").status_code == 422

    def test_header_cannot_override_body_tenant(self, client, stub):
        resp = client.post(
            "/openapi/v1/agentswarm/runs",
            json=_spec_body(),
            headers={"X-Tenant-Id": "tenant-b"},
        )
        assert resp.status_code == 200
        assert stub.submitted[0].tenant == TENANT

    def test_header_cannot_override_query_tenant(self, client, stub):
        resp = client.get(
            "/openapi/v1/agentswarm/runs/run-1",
            params={"tenant": TENANT},
            headers={"X-Tenant-Id": "tenant-b"},
        )
        assert resp.status_code == 200
        # stub.run belongs to TENANT — a spoofed header cannot make the read
        # see it as tenant-b: the query parameter scopes the access.
        assert resp.json()["run_id"] == "run-1"

    def test_reads_use_query_tenant(self, client, stub):
        assert client.get(
            "/openapi/v1/agentswarm/runs/run-1", params={"tenant": TENANT}
        ).status_code == 200
        assert client.get(
            "/openapi/v1/agentswarm/runs", params={"tenant": TENANT}
        ).status_code == 200
        assert stub.list_calls[0]["tenant"] == TENANT


class TestCrossTenantIsolation:

    def test_cross_tenant_and_unknown_run_404s_indistinguishable(self, client):
        # a caller naming another tenant's scope sees the same 404 as one
        # naming a run id that does not exist — no data-layer "forbidden"
        # oracle distinguishes them.
        cross = client.get(
            "/openapi/v1/agentswarm/runs/run-1", params={"tenant": "tenant-b"}
        )
        unknown = client.get(
            "/openapi/v1/agentswarm/runs/nope", params={"tenant": TENANT}
        )
        assert cross.status_code == 404
        assert unknown.status_code == 404
        assert cross.json() == unknown.json()

    def test_submit_limit_blocks_only_the_named_tenant(self, client, stub):
        def submit_for(tenant: str) -> int:
            stub.submit_error = (
                TenantRunLimitExceeded(tenant=tenant, limit=8)
                if tenant == TENANT
                else None
            )
            return client.post(
                "/openapi/v1/agentswarm/runs", json=_spec_body(tenant)
            ).status_code

        assert submit_for(TENANT) == 429
        assert submit_for("tenant-b") == 200
        assert stub.submitted[-1].tenant == "tenant-b"


class TestOwnershipIsolation:
    """A tenant is a group, so runs must be scoped to their owner as well."""

    def test_the_list_passes_the_caller_as_owner(self, client, stub):
        client.get("/openapi/v1/agentswarm/runs", params={"tenant": TENANT})
        assert stub.list_calls[-1]["owner_id"] == "staff-1", (
            "a tenant-wide list would show one member another member's prompts"
        )

    def test_a_run_owned_by_someone_else_reads_as_missing(self, client, stub):
        stub.run = _with_owner(stub.run, "someone-else")
        assert client.get(
            "/openapi/v1/agentswarm/runs/run-1", params={"tenant": TENANT}
        ).status_code == 404

    def test_a_run_owned_by_someone_else_cannot_be_cancelled(self, client, stub):
        stub.run = _with_owner(stub.run, "someone-else")
        assert client.post(
            "/openapi/v1/agentswarm/runs/run-1/cancel", params={"tenant": TENANT}
        ).status_code == 404
        # The mutation is never attempted.
        assert stub.cancelled == []

    def test_a_run_owned_by_someone_else_has_no_report(self, client, stub):
        # The report is the widest read on this surface: goal, status and
        # terminal reason in one document. A refusal must not smuggle any of
        # it into the error body.
        stub.run = _with_owner(stub.run, "someone-else")
        resp = client.get(
            "/openapi/v1/agentswarm/runs/run-1/report", params={"tenant": TENANT}
        )
        assert resp.status_code == 404
        assert "analyze the build logs" not in resp.text

    def test_a_run_owned_by_someone_else_has_no_event_stream(self, client, stub):
        # Same answer an unknown id gets: this route reports "missing" in an
        # event frame, so a richer refusal would confirm the run exists to a
        # caller who cannot read it.
        stub.run = _with_owner(stub.run, "someone-else")
        with client.stream(
            "GET", "/openapi/v1/agentswarm/runs/run-1/events",
            params={"tenant": TENANT},
        ) as resp:
            events = _read_sse(resp)
        assert events == [("error", {"error": "not found"})]
        # Nothing about the run was read: no status, agent or gate frames.
        assert stub.run_events_calls == []

    def test_the_callers_own_run_still_streams_and_reports(self, client, stub):
        stub.run = _with_owner(stub.run, "staff-1")
        with client.stream(
            "GET", "/openapi/v1/agentswarm/runs/run-1/events",
            params={"tenant": TENANT},
        ) as resp:
            assert resp.status_code == 200
            events = _read_sse(resp)
        assert events[0][0] == "status"
        assert client.get(
            "/openapi/v1/agentswarm/runs/run-1/report", params={"tenant": TENANT}
        ).status_code == 200

    def test_the_callers_own_run_is_served(self, client, stub):
        stub.run = _with_owner(stub.run, "staff-1")
        assert client.get(
            "/openapi/v1/agentswarm/runs/run-1", params={"tenant": TENANT}
        ).status_code == 200

    def test_a_run_predating_the_owner_column_stays_readable(self, client, stub):
        stub.run = _with_owner(stub.run, "")
        assert client.get(
            "/openapi/v1/agentswarm/runs/run-1", params={"tenant": TENANT}
        ).status_code == 200


class TestSyncRunRoundTrip:

    def test_submit_sync_converts_dto_to_typed_request(self, client, stub):
        resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())
        assert resp.status_code == 200
        (req,) = stub.submitted
        assert req.tenant == TENANT
        assert req.goal == "analyze the build logs"
        assert req.provider == "stub"
        assert req.run_options.model_name == "orchestrator-x"
        (agent,) = req.agents
        assert isinstance(agent, dm.AgentSpec)
        assert agent.name == "r1"
        assert agent.role == "research"
        assert agent.kind is dm.AgentKind.LLM
        assert agent.model == "m1"
        assert agent.metadata == {"tier": "1"}
        body = resp.json()
        assert body["run_id"] == "run-1"
        assert stub.calls == ["submit_async"]

    def test_agent_failure_policy_rides_the_submit_body(self, client, stub):
        body = _spec_body()
        body["options"] = {"agent_failure_policy": "continue"}
        assert client.post("/openapi/v1/agentswarm/runs", json=body).status_code == 200
        (req,) = stub.submitted
        assert req.run_options.agent_failure_policy == "continue"
        # The policy survives the metadata round trip the worker reads.
        md = dm.RequestMetadata()
        req.run_options.to_metadata(md)
        assert dm.RunOptions.from_metadata(
            {"extend": md.extend}).agent_failure_policy == "continue"

    def test_an_unrecognised_policy_is_refused_at_the_wire(self, client, stub):
        # The second half of "a typo never widens tolerance": a request that
        # misspells the policy is rejected, not quietly resolved to a policy.
        body = _spec_body()
        body["options"] = {"agent_failure_policy": "continuee"}
        resp = client.post("/openapi/v1/agentswarm/runs", json=body)
        assert resp.status_code == 422
        assert stub.submitted == []

    def test_unknown_agent_failure_policy_is_refused(self, client, stub):
        body = _spec_body()
        body["options"] = {"agent_failure_policy": "ignore"}
        assert client.post("/openapi/v1/agentswarm/runs", json=body).status_code == 422
        assert stub.submitted == []

    def test_wait_true_uses_sync_path_and_returns_summary(self, client, stub):
        resp = client.post(
            "/openapi/v1/agentswarm/runs", params={"wait": "true"}, json=_spec_body()
        )
        assert resp.status_code == 200
        assert stub.calls == ["submit_sync"]
        body = resp.json()
        assert body["run_id"] == "run-1"
        assert body["status"] == "COMPLETED"
        assert body["final_answer"] == "the build broke in stage 3"

    def test_wait_false_defaults_to_async(self, client, stub):
        resp = client.post(
            "/openapi/v1/agentswarm/runs", params={"wait": "false"}, json=_spec_body()
        )
        assert resp.status_code == 200
        assert stub.calls == ["submit_async"]
        assert resp.json()["run_id"] == "run-1"


class TestListRuns:

    def test_pagination_and_status_filter_passthrough(self, client, stub):
        resp = client.get(
            "/openapi/v1/agentswarm/runs",
            params={"tenant": TENANT, "page": 2, "page_size": 50,
                    "status": "COMPLETED"},
        )
        assert resp.status_code == 200
        (call,) = stub.list_calls
        assert call == {
            "tenant": TENANT,
            "status": dm.RunStatus.COMPLETED,
            "page": 2,
            "page_size": 50,
            # The caller, not the tenant, decides what the list contains.
            "owner_id": "staff-1",
            # Unset by this request, so they arrive as None.
            "sort": None,
            "order": None,
            "keyword": None,
        }
        body = resp.json()
        assert body["total"] == 1
        assert body["page"] == 2
        assert body["page_size"] == 50
        (item,) = body["items"]
        assert item["run_id"] == "run-1"

    def test_invalid_status_is_422(self, client, stub):
        resp = client.get(
            "/openapi/v1/agentswarm/runs",
            params={"tenant": TENANT, "status": "WARPED"},
        )
        assert resp.status_code == 422
        assert stub.list_calls == []

    def test_sort_order_and_keyword_passthrough(self, client, stub):
        resp = client.get(
            "/openapi/v1/agentswarm/runs",
            params={"tenant": TENANT, "sort": "started_at", "order": "asc",
                    "keyword": "工时"},
        )
        assert resp.status_code == 200
        (call,) = stub.list_calls
        assert call["sort"] == "started_at"
        assert call["order"] == "asc"
        assert call["keyword"] == "工时"

    def test_page_zero_and_oversized_page_size_are_422(self, client, stub):
        assert client.get(
            "/openapi/v1/agentswarm/runs",
            params={"tenant": TENANT, "page": 0},
        ).status_code == 422
        assert client.get(
            "/openapi/v1/agentswarm/runs",
            params={"tenant": TENANT, "page_size": 200},
        ).status_code == 422


class TestCancel:

    def test_known_run_returns_status(self, client, stub):
        resp = client.post(
            "/openapi/v1/agentswarm/runs/run-1/cancel", params={"tenant": TENANT}
        )
        assert resp.status_code == 200
        assert resp.json() == {"run_id": "run-1", "status": "COMPLETED"}

    def test_unknown_run_is_404(self, client, stub):
        resp = client.post(
            "/openapi/v1/agentswarm/runs/nope/cancel", params={"tenant": TENANT}
        )
        assert resp.status_code == 404

    def test_cross_tenant_cancel_is_404(self, client, stub):
        resp = client.post(
            "/openapi/v1/agentswarm/runs/run-1/cancel", params={"tenant": "tenant-b"}
        )
        assert resp.status_code == 404
        # Ownership is checked before the mutation is attempted, so a run the
        # caller cannot see is never handed to the service at all.
        assert stub.cancelled == []


class TestSmokeRoutes:

    def test_health_reports_version(self, client):
        assert client.get("/openapi/v1/agentswarm/health").json() == {
            "status": "ok", "version": "v1",
        }
        assert client.get("/openapi/v1/agentswarm/ready").json() == {"ready": True}

    def test_report_renders_html(self, client):
        resp = client.get(
            "/openapi/v1/agentswarm/runs/run-1/report", params={"tenant": TENANT}
        )
        assert resp.status_code == 200
        assert "run-1" in resp.text
        assert "COMPLETED" in resp.text

    def test_unknown_run_report_is_404(self, client):
        assert client.get(
            "/openapi/v1/agentswarm/runs/nope/report", params={"tenant": TENANT}
        ).status_code == 404

    def test_stream_emits_event_stream(self, client):
        with client.stream(
            "GET", "/openapi/v1/agentswarm/runs/run-1/events",
            params={"tenant": TENANT},
        ) as resp:
            assert resp.headers["content-type"].startswith("text/event-stream")
            first = next(resp.iter_lines())
        assert first.startswith("event:")

    def test_stream_unknown_run_emits_error_event(self, client):
        with client.stream(
            "GET", "/openapi/v1/agentswarm/runs/nope/events",
            params={"tenant": TENANT},
        ) as resp:
            events = _read_sse(resp)
        assert events == [("error", {"error": "not found"})]

    def test_stream_emits_durable_agent_round_guard_events(self, client, stub):
        stub.events = _mk_events(status=dm.RunStatus.COMPLETED)
        stub.run = _mk_run(status=dm.RunStatus.COMPLETED)
        with client.stream(
            "GET", "/openapi/v1/agentswarm/runs/run-1/events",
            params={"tenant": TENANT},
        ) as resp:
            events = _read_sse(resp)
        assert events[0][0] == "status"
        assert events[0][1]["data"] == {"status": "COMPLETED"}
        agent_payloads = [p["data"] for name, p in events if name == "agent"]
        assert agent_payloads == [{
            "agent_id": "agent-1", "name": "r1", "status": "RUNNING",
            "kind": "llm", "spawn_round": 0,
        }]
        round_payloads = [p["data"] for name, p in events if name == "round"]
        assert round_payloads == [{
            "round_id": "round-1", "stage_index": 0, "cohort_size": 1,
        }]
        guard_payloads = [p["data"] for name, p in events if name == "guard"]
        assert guard_payloads == [{"kind": "dedupe_reject"}]
        assert events[-1][0] == "terminal"
        assert events[-1][1]["data"] == {"status": "COMPLETED"}
        assert stub.run_events_calls[0]["after_agent_id"] == 0
        assert stub.run_events_calls[0]["after_round_id"] == 0
        assert stub.run_events_calls[0]["after_event"] == 0

    def test_stream_terminal_immediately_when_run_already_done(self, client, stub):
        with client.stream(
            "GET", "/openapi/v1/agentswarm/runs/run-1/events",
            params={"tenant": TENANT},
        ) as resp:
            events = _read_sse(resp)
        assert [name for name, _ in events] == ["status", "terminal"]
        assert events[-1][1]["data"] == {"status": "COMPLETED"}
        assert stub.run_events_calls[0]["run_id"] == "run-1"
        assert stub.run_events_calls[0]["tenant"] == TENANT


class TestReportEscaping:

    def test_submitted_script_goal_is_escaped_in_report(self, client, stub):
        # P0-5 (stored XSS): the goal is user text stored on the run; the
        # HTML report must interpolate it escaped, never raw.
        goal = '<script>alert("pwn")</script>'
        resp = client.post(
            "/openapi/v1/agentswarm/runs", json={**_spec_body(), "goal": goal}
        )
        assert resp.status_code == 200
        report = client.get(
            "/openapi/v1/agentswarm/runs/run-1/report", params={"tenant": TENANT}
        )
        assert report.status_code == 200
        assert report.headers["cache-control"] == "no-store"
        assert "<script>" not in report.text
        assert f"Goal: {html.escape(goal)}" in report.text

    def test_attribute_breakout_goal_is_escaped_in_report(self, client, stub):
        goal = '" onmouseover="alert(1)'
        client.post("/openapi/v1/agentswarm/runs", json={**_spec_body(), "goal": goal})
        report = client.get(
            "/openapi/v1/agentswarm/runs/run-1/report", params={"tenant": TENANT}
        )
        assert report.status_code == 200
        assert '" onmouseover=' not in report.text
        assert html.escape(goal) in report.text


class TestErrorMapping:

    def test_tenant_limit_exceeded_maps_to_429(self, client, stub):
        stub.submit_error = TenantRunLimitExceeded(tenant=TENANT, limit=8)
        resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())
        assert resp.status_code == 429
        assert resp.json()["error"] == "tenant_run_limit_exceeded"
        assert resp.json()["tenant"] == TENANT
        assert resp.json()["limit"] == 8

    def test_user_limit_exceeded_maps_to_429(self, client, stub):
        stub.submit_error = UserRunLimitExceeded(owner_id="alice", limit=16)
        resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())
        assert resp.status_code == 429
        assert resp.json() == {"error": "user_run_limit_exceeded", "limit": 16}

    def test_user_limit_rejection_records_audit_row(self, client, stub, audit):
        stub.submit_error = UserRunLimitExceeded(owner_id="alice", limit=16)
        resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())
        assert resp.status_code == 429
        (row,) = audit.rows
        assert row == {
            "tenant": TENANT, "actor": STAFF_ID,
            "action": "submit_rejected", "reason": "user_limit",
            "run_id": None, "source": "http",
        }

    def test_global_limit_exceeded_maps_to_429(self, client, stub):
        stub.submit_error = GlobalRunLimitExceeded(limit=64)
        resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())
        assert resp.status_code == 429
        assert resp.json() == {"error": "global_run_limit_exceeded", "limit": 64}

    def test_queue_depth_exceeded_maps_to_429(self, client, stub):
        stub.submit_error = QueueDepthExceeded(limit=5)
        resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())
        assert resp.status_code == 429
        assert resp.json() == {"error": "queue_depth_exceeded", "limit": 5}

    def test_global_limit_rejection_records_audit_row(self, client, stub, audit):
        stub.submit_error = GlobalRunLimitExceeded(limit=64)
        resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())
        assert resp.status_code == 429
        (row,) = audit.rows
        assert row == {
            "tenant": TENANT, "actor": STAFF_ID,
            "action": "submit_rejected", "reason": "global_limit",
            "run_id": None, "source": "http",
        }

    def test_queue_depth_rejection_records_audit_row(self, client, stub, audit):
        stub.submit_error = QueueDepthExceeded(limit=5)
        resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())
        assert resp.status_code == 429
        (row,) = audit.rows
        assert row == {
            "tenant": TENANT, "actor": STAFF_ID,
            "action": "submit_rejected", "reason": "queue_depth",
            "run_id": None, "source": "http",
        }

    def test_config_error_maps_to_400(self, client, stub):
        stub.submit_error = AgentSwarmConfigError(
            "agentswarm llm config missing: base_url/api_key required"
        )
        resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())
        assert resp.status_code == 400
        assert "llm config missing" in resp.json()["error"]

    def test_a_missing_identity_source_maps_to_400(self, client, stub):
        """Absent is a caller error, not a transient condition: 400, and the
        body names the field the caller must supply."""
        stub.submit_error = IdentitySourceRequired()
        resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())

        assert resp.status_code == 400
        assert "identity_bot_id" in resp.json()["error"]

    def test_an_invalid_identity_source_maps_to_422(self, client, stub):
        """Well-formed request naming a source it may not use: 422, matching
        what create-with-manifest answers for the same condition."""
        stub.submit_error = IdentitySourceInvalid(
            "20261110_source",
            "is not a Bot owned by the caller holding an issued passport",
        )
        resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())

        assert resp.status_code == 422
        assert "20261110_source" in resp.json()["error"]

    @pytest.mark.parametrize("reason", [
        IDENTITY_SOURCE_NOT_OWNED,
        IDENTITY_SOURCE_NO_PASSPORT,
        IDENTITY_SOURCE_UNVERIFIED,
    ])
    def test_each_identity_source_case_answers_its_own_422_body(
            self, client, stub, reason):
        """One envelope, one status, three bodies -- each saying what to do."""
        message = f"identity source '20261110_source' refused: {reason}"
        stub.submit_error = IdentitySourceInvalid(
            "20261110_source", reason, message=message)
        resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())

        assert resp.status_code == 422
        assert set(resp.json()) == {"error"}
        assert resp.json()["error"] == message

    def test_the_three_identity_source_bodies_are_distinct(self, client, stub):
        bodies = set()
        for reason in (IDENTITY_SOURCE_NOT_OWNED, IDENTITY_SOURCE_NO_PASSPORT,
                       IDENTITY_SOURCE_UNVERIFIED):
            stub.submit_error = IdentitySourceInvalid(
                "20261110_source", reason)
            resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())
            assert resp.status_code == 422
            bodies.add(resp.json()["error"])
        assert len(bodies) == 3

    def test_the_unverified_body_never_claims_the_bot_has_no_passport(
            self, client, stub):
        """A provider outage must not read as a verdict on the Bot."""
        stub.submit_error = IdentitySourceInvalid(
            "20261110_source", IDENTITY_SOURCE_UNVERIFIED)
        resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())

        assert resp.status_code == 422
        error = resp.json()["error"]
        assert "could not be verified" in error
        assert "holds no issued passport" not in error

    def test_the_no_passport_body_says_the_bot_holds_no_passport(
            self, client, stub):
        stub.submit_error = IdentitySourceInvalid(
            "20261110_source", IDENTITY_SOURCE_NO_PASSPORT)
        resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())

        assert resp.status_code == 422
        assert "holds no issued passport" in resp.json()["error"]

    def test_an_invalid_source_rejection_records_its_case_in_the_audit(
            self, client, stub, audit):
        stub.submit_error = IdentitySourceInvalid(
            "20261110_source", IDENTITY_SOURCE_NOT_OWNED)
        resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())

        assert resp.status_code == 422
        (row,) = audit.rows
        assert row == {
            "tenant": TENANT, "actor": STAFF_ID,
            "action": "submit_rejected",
            "reason": "identity_source_invalid_not_owned",
            "run_id": None, "source": "http",
        }

    @pytest.mark.parametrize("reason", [
        IDENTITY_SOURCE_NOT_OWNED,
        IDENTITY_SOURCE_NO_PASSPORT,
        IDENTITY_SOURCE_UNVERIFIED,
    ])
    def test_each_identity_source_case_is_audited_apart(
            self, client, stub, audit, reason):
        """An outage (unverified) must not be buried under caller mistakes."""
        stub.submit_error = IdentitySourceInvalid("20261110_source", reason)
        client.post("/openapi/v1/agentswarm/runs", json=_spec_body())

        (row,) = audit.rows
        assert row["reason"] == f"identity_source_invalid_{reason}"


class TestAuthWiring:

    def test_unauthenticated_caller_is_refused_before_any_route_logic(
            self, stub, audit):
        from agentclaw.community.adapters.http.openapi_v1.errors import (
            MissingPrincipalError,
        )

        app = FastAPI()
        app.include_router(router)
        register_exception_handlers(app)
        # The 401 envelope is produced by the composed app's handler for
        # ``MissingPrincipalError`` (adapters/http/app.py); mirror it locally so
        # this bare-app fixture asserts the route contract, not the map wiring.
        app.add_exception_handler(
            MissingPrincipalError,
            lambda request, exc: JSONResponse(
                {"code": 401000, "message": "Unauthorized"}, status_code=401),
        )
        inj = injector.Injector()
        inj.binder.bind(AgentSwarmServiceProtocol, to=stub)
        inj.binder.bind(AgentSwarmAuditWriter, to=audit)
        app.state.injector = inj
        attach_caller(app, RejectingCaller())
        client = TestClient(app, raise_server_exceptions=False)

        resp = client.post("/openapi/v1/agentswarm/runs", json=_spec_body())
        assert resp.status_code == 401
        assert stub.submitted == []

    def test_authenticated_user_shape_reaches_routes(self):
        # the adapter-level identity DTO must keep carrying tenantId (D25 seam)
        user = AuthenticatedUser(
            id="u", staffId="s", operatorName="o", nickName="n", tenantId="t"
        )
        assert user.tenantId == "t"


def _mk_detail() -> RunDetail:
    return RunDetail(
        run_id="run-1", tenant=TENANT, goal="analyze the build logs",
        status="COMPLETED", termination_reason="finish",
        provider="stub", final_answer="the build broke in stage 3",
        error=None, started_at=1, ended_at=2,
        agent_catalog=(dm.AgentSpec(name="r1", role="research"),),
        agents=(
            AgentDetailItem(
                agent_id="agent-1", name="r1", role="research",
                objective="research the build logs",
                kind="llm", status="COMPLETED", parent_agent_id=None,
                depth=0, spawn_round=0, idempotency_key="idem-1",
                attempts=1, bot_id=None, bot_state=None, error=None,
                output={"ok": True}, started_at=1, ended_at=2,
                result=AgentResultDetail(
                    payload={"answer": 42}, artifact_key=None,
                    routed_at=1234,
                ),
                attempt_ledger=(
                    AgentAttemptDetail(
                        claim_epoch=1, slice_retry_index=1,
                        executor_kind="llm", executor_id="exec-1",
                        executor_name="r1-8c", binding_state="DESTROYED",
                        result_status="COMPLETED", result_message=None,
                        started_at=10,
                    ),
                ),
                messages=(
                    AgentMessageDetail(
                        message_id="msg-1", agent_id="agent-1", seq=1,
                        role="assistant", content="done", decision=None,
                        token_usage=None, artifact_key=None, created_at=20,
                    ),
                ),
            ),
        ),
        rounds=(
            RoundDetailItem(
                round_id="round-1", stage_index=0, orchestrator_steps=2,
                slowest_attempt_steps=3,
                cohort_agent_ids=("agent-1",),
                started_at=10, ended_at=None,
            ),
        ),
        guards=(
            GuardEventDetailItem(
                event_id="ev-1", agent_id=None,
                kind="width_exceeded", details={"max": 8},
                created_at=30,
            ),
        ),
    )


class TestRunDetail:

    def test_detail_returns_all_run_state(self, client, stub):
        stub.detail = _mk_detail()
        resp = client.get(
            f"/openapi/v1/agentswarm/runs/{stub.run.run_id}/detail",
            params={"tenant": TENANT},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["run_id"] == stub.run.run_id
        assert body["status"] == "COMPLETED"
        assert body["goal"] == "analyze the build logs"
        assert body["final_answer"] == "the build broke in stage 3"
        assert len(body["agent_catalog"]) == 1
        assert body["agent_catalog"][0]["name"] == "r1"

        agent = body["agents"][0]
        assert agent["agent_id"] == "agent-1"
        assert agent["status"] == "COMPLETED"
        # The instruction this dispatch was given, read from task_spec. Without
        # it the log could show an outcome but not what was asked for.
        assert agent["objective"] == "research the build logs"
        assert agent["result"]["payload"] == {"answer": 42}
        assert agent["result"]["routed_at"] == 1234
        assert agent["attempt_ledger"][0]["binding_state"] == "DESTROYED"
        assert agent["attempt_ledger"][0]["slice_retry_index"] == 1
        assert agent["messages"][0]["role"] == "assistant"

        assert body["rounds"][0]["cohort_agent_ids"] == ["agent-1"]
        assert body["guards"][0]["kind"] == "width_exceeded"

    def test_detail_reports_failed_agents(self, client, stub):
        import dataclasses
        from agentclaw.community.core.agentswarm.service.protocols import (
            FailedAgentDetailItem,
        )

        stub.detail = dataclasses.replace(
            _mk_detail(),
            failed_agents=(
                FailedAgentDetailItem(
                    agent_id="agent-2", name="r2", objective="second item",
                    status="FAILED", error="did not finish within 300s",
                ),
            ),
        )
        resp = client.get(
            f"/openapi/v1/agentswarm/runs/{stub.run.run_id}/detail",
            params={"tenant": TENANT},
        )
        assert resp.status_code == 200
        body = resp.json()

        # A COMPLETED run can still carry a failed dispatch.
        assert body["status"] == "COMPLETED"
        (failed,) = body["failed_agents"]
        assert failed["agent_id"] == "agent-2"
        assert failed["name"] == "r2"
        assert failed["objective"] == "second item"
        assert failed["status"] == "FAILED"
        assert failed["error"] == "did not finish within 300s"
        # No verdict field: whether a later agent covered that objective is
        # not inferable from the rows.
        assert "degraded" not in body

    def test_unknown_run_detail_is_404(self, client, stub):
        resp = client.get(
            "/openapi/v1/agentswarm/runs/no-such-run/detail",
            params={"tenant": TENANT},
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "run not found"
        assert stub.submitted == []

    def test_cross_tenant_run_detail_is_404(self, client, stub):
        stub.detail = _mk_detail()
        resp = client.get(
            f"/openapi/v1/agentswarm/runs/{stub.run.run_id}/detail",
            params={"tenant": "tenant-b"},
        )
        assert resp.status_code == 404
        assert resp.json()["detail"] == "run not found"