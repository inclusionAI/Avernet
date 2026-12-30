"""Over-the-wire e2e (task 12.8 surface; ported from the POC's
tests/test_e2e_api.py battery).

Boots the REAL app under uvicorn on a local port with a fresh profile
injector whose agentswarm binding carries a kind-scripted stub LLM
(orchestrator decisions wired, subagent answers canned) and whose auth
stub resolves principals with a fixed ``tntInstId`` — the hardened
tenant contract (P0-3) resolves the tenant from the authenticated
principal only and never reads a client-supplied ``X-Tenant-Id``, so
the battery's auth seam must carry one the way a tenant-aware OIDC
profile would. It then drives the public surface exactly the way an
operator would: submit over HTTP, advance the durable dispatch with the real
worker, poll status, stream SSE to the terminal event, and re-check
persistence through the repositories.

The fixture's config sets AgentSwarmConfig(enabled=False): the worker
component DOES auto-attach in the app lifecycle, and without this switch a
second worker would run on the uvicorn event loop — the cross-loop
interleave the wire battery once randomized on. This test instead drives
exactly one worker explicitly (a persistent event loop ticking
run_once()), which is production topology: one worker actor, one loop.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request

import pytest
import uvicorn

from agentclaw.community.adapters.http.app import app
from agentclaw.community.core.agentswarm.config.settings import (
    AgentSwarmConfig, AgentSwarmOrchestrationConfig, LlmConfig,
)
from agentclaw.community.core.agentswarm.domain import models as dm
from agentclaw.community.plugins.local.agentswarm.llm_stub import StubLLMProvider
from agentclaw.community.core.agentswarm.runtime.worker import (
    AgentSwarmWorker,
)
from agentclaw.community.core.agentswarm.service import AgentSwarmService
from agentclaw.community.core.agentswarm.service.protocols import (
    BotAuthorizationSource,
)
from injector import singleton
from agentclaw.community.plugin_api.agentswarm.llm import LLMProvider
from agentclaw.community.plugin_api.auth import AuthPlugin
from agentclaw.community.plugins.local.auth import LocalAuth
from agentclaw.community.di import DeployProfile, build_injector
from agentclaw.community.adapters.http.openapi_v1.dependencies import (
    require_principal,
)
from tests.community.adapters.http.agentswarm.principal_doubles import (
    principal_from_user_id_header,
)

_principal_from_header = principal_from_user_id_header

HOST = "127.0.0.1"
# The fixture binds an ephemeral port (0) and rewrites BASE once uvicorn
# reports the bound socket, so parallel runs never collide on a fixed port.
BASE = ""
AUTH = {"x-user-id": "wireshark"}
TENANT = "tenant-wire"


class _TenantCarryingAuth(LocalAuth):
    """LocalAuth, but the resolved principal always carries ``tntInstId``.

    The agentswarm surface takes its tenant as an explicit request parameter
    (never from the principal), so this stub is not what scopes these runs —
    it keeps the composed app wired the way a tenant-aware community profile
    would be, while identity arrives through the verified-principal seam.
    """

    async def resolve_user_from_request(self, ctx):
        identity = await super().resolve_user_from_request(ctx)
        return identity.model_copy(update={"tntInstId": TENANT})

_ORCHESTRATOR_SCRIPT = [
    '{"kind": "spawn_agent", "agents": [{"name": "a1", "objective": "work"}]}',
    '{"kind": "wait", "refs": ["a1"], "mode": "all"}',
    '{"kind": "finish", "answer": "done over the wire"}',
]
_SUBAGENT_ANSWER = '{"did": 1}'


class _KindScriptLLM:
    """StubLLMProvider, but persona-split by CompletionRequest.kind:
    the orchestrator walks its exact script; subagents always answer."""

    def __init__(self) -> None:
        self._orchestrator = StubLLMProvider(script=list(_ORCHESTRATOR_SCRIPT))
        self._subagent = StubLLMProvider(script=[_SUBAGENT_ANSWER])

    async def complete(self, request):
        provider = (
            self._subagent
            if request.kind is dm.LlmCallKind.SUBAGENT
            else self._orchestrator
        )
        return await provider.complete(request)

    def reset(self) -> None:
        # The fixture is module-scoped (one server for the whole battery),
        # so each test must restart the decision script at entry 1 — a run
        # from a previous test would otherwise burn the script and every
        # later submit would degrade through the stub's finish fallback.
        self._orchestrator.set_script(list(_ORCHESTRATOR_SCRIPT))
        self._subagent.set_script([_SUBAGENT_ANSWER])


def _get(path: str, headers: dict | None = None,
         timeout: float = 10.0) -> tuple[int, dict | str, dict]:
    req = urllib.request.Request(
        BASE + path,
        headers={"Accept": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode()
            headers_out = dict(resp.headers)
            return (
                resp.status,
                json.loads(body) if body.startswith(("{", "[")) else body,
                headers_out,
            )
    except urllib.error.HTTPError as exc:
        body = exc.read().decode()
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = body
        return exc.code, parsed, dict(exc.headers)


def _post(path: str, payload: str | dict,
          headers: dict | None = None) -> tuple[int, dict]:
    body = json.dumps(payload) if isinstance(payload, dict) else payload
    req = urllib.request.Request(
        BASE + path,
        data=body.encode(),
        headers={"Content-Type": "application/json", **(headers or AUTH)},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60.0) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


#: The Bot every submit in this module names as its identity source.
IDENTITY_SOURCE = "identity-source-bot"


def _submit_body(goal: str = "wire goal",
                 idem: str | None = None) -> dict:
    body = {
        "tenant": TENANT,
        "goal": goal,
        "agents": [{"name": "a1", "role": "work", "kind": "llm"}],
        # Required by the submit contract: every run's Bot agents inherit an
        # existing Bot's identity instead of waiting for approval.
        "identity_bot_id": IDENTITY_SOURCE,
    }
    if idem:
        body["idempotency_key"] = idem
    return body


@pytest.fixture(scope="module")
def wire():
    injector = build_injector(profile=DeployProfile.TEST)
    injector.binder.bind(
        AgentSwarmConfig,
        to=AgentSwarmConfig(
            enabled=False,
            llm=LlmConfig(base_url="stub", api_key="stub",
                          default_model="stub"),
            orchestration=AgentSwarmOrchestrationConfig(
                poll_interval=0.01, poll_jitter=0.0, slice_interval=0.0,
            ),
        ),
    )
    injector.binder.bind(LLMProvider, to=_KindScriptLLM())
    injector.binder.bind(AuthPlugin, to=_TenantCarryingAuth())

    # The router authenticates through the public surface's principal seam, not
    # the SSO plugin. This battery calls over real HTTP with ``x-user-id``, so
    # the seam is replaced with one that reads that header back — the same
    # identity the local profile resolves, without a signed gateway token.
    # ``app`` is the process-wide composed app, so the replacement is removed
    # again in teardown below; left in place it would answer every later test on
    # this worker that expects the real verifier.
    previous_principal = app.dependency_overrides.get(require_principal)
    app.dependency_overrides[require_principal] = _principal_from_header

    class _AnySourceSeam:
        """Accepts the named source so this module tests the wire, not the
        passport lookup; the real seam's refusal is covered by the service
        tests."""

        def identity_source(self, *, owner_id: str, bot_id: str) -> str | None:
            return "agent-code" if bot_id == IDENTITY_SOURCE else None

        def authorization(self, *, owner_id: str, bot_id: str):
            return None

    # The service composes its seam eagerly, so re-provide the service with the
    # permissive seam rather than trying to override the binding later.
    from agentclaw.community.di.modules.agentswarm import AgentSwarmModule

    svc = injector.get(AgentSwarmService)
    svc._authorization_source = _AnySourceSeam()
    injector.binder.bind(AgentSwarmService, to=svc, scope=singleton)

    previous = app.state.injector
    app.state.injector = injector
    config = uvicorn.Config(app, host=HOST, port=0, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    else:
        pytest.fail("uvicorn did not start")
    global BASE
    BASE = f"http://{HOST}:{server.servers[0].sockets[0].getsockname()[1]}"

    worker = injector.get(AgentSwarmWorker)
    stop = threading.Event()

    def tick_worker(done: threading.Event) -> None:
        # One persistent event loop for the whole fixture, matching how the
        # production worker runs inside the app's single loop. The runtime's
        # asyncio objects (work queue, events, pool tasks) are created and
        # awaited on this loop only; a fresh asyncio.run() per tick puts
        # every tick on a different loop, which is the one variable that
        # correlated with the sync run stalling in full-battery contexts.
        import asyncio

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            while not stop.is_set():
                try:
                    loop.run_until_complete(worker.run_once())
                except Exception as exc:
                    print(f"[wire-worker] tick error: {exc!r}", flush=True)
                time.sleep(0.05)
        finally:
            loop.close()
            done.set()

    worker_done = threading.Event()
    worker_thread = threading.Thread(
        target=tick_worker, args=(worker_done,), daemon=True,
    )
    worker_thread.start()

    yield injector
    stop.set()
    assert worker_done.wait(timeout=10)
    server.should_exit = True
    thread.join(timeout=10)
    app.state.injector = previous
    if previous_principal is None:
        app.dependency_overrides.pop(require_principal, None)
    else:
        app.dependency_overrides[require_principal] = previous_principal


@pytest.fixture(autouse=True)
def _fresh_llm_script(wire):
    # Autouse + module-scope server: restart the scripted LLM per test so
    # every test's run walks the same spawn/wait/finish script from the top.
    wire.get(LLMProvider).reset()
    yield


class TestOverTheWire:

    def test_health_reports_ok_with_version(self, wire):
        status, body, _ = _get("/openapi/v1/agentswarm/health")
        assert status == 200
        assert body["status"] == "ok"
        assert body["version"] == "v1"

    def test_ready(self, wire):
        status, body, _ = _get("/openapi/v1/agentswarm/ready")
        assert status == 200
        assert body == {"ready": True}

    def test_anonymous_request_is_401(self, wire):
        status, _, _ = _get(f"/openapi/v1/agentswarm/runs?tenant={TENANT}")
        assert status == 401

    def test_unknown_run_is_404(self, wire):
        status, body, _ = _get(
            f"/openapi/v1/agentswarm/runs/does-not-exist?tenant={TENANT}",
            headers=AUTH,
        )
        assert status == 404
        # Under /openapi/v1 the app-level handler wraps routing and
        # handler-raised HTTPExceptions in the standard ErrorEnvelope
        # ({code, message, data, request_id}). The reason phrase is the public
        # contract; a handler's detail is forwarded only on 409, where the
        # phrase cannot separate the cases the caller must act on differently.
        assert body["code"] == 404000
        assert body["message"] == "Not Found"

    def test_tenant_header_does_not_override_principal(self, wire):
        # P0-3 hardening: the tenant comes from the principal (tenant-wire);
        # a caller-supplied X-Tenant-Id claiming a foreign tenant is inert.
        status, submit = _post("/openapi/v1/agentswarm/runs",
                               _submit_body(goal="tenant header inert"))
        assert status == 200
        run_id = submit["run_id"]
        status, body, _ = _get(
            f"/openapi/v1/agentswarm/runs/{run_id}?tenant={TENANT}",
            headers={**AUTH, "X-Tenant-Id": "tenant-b"},
        )
        assert status == 200
        assert body["run_id"] == run_id

        # drain to terminal so the in-flight run cannot burn the next
        # test's orchestrator script across the per-test reset
        deadline = time.time() + 30
        while time.time() < deadline:
            status, body, _ = _get(
                f"/openapi/v1/agentswarm/runs/{run_id}?tenant={TENANT}",
                headers=AUTH,
            )
            if status != 200 or body["status"] != "RUNNING":
                break
            time.sleep(0.1)

    def test_submit_without_agents_is_422(self, wire):
        status, body = _post("/openapi/v1/agentswarm/runs", {"goal": "no agents"})
        assert status == 422

    def test_async_job_full_cycle_over_wire(self, wire):
        from agentclaw.community.core.agentswarm.repository.run_dispatch import RunDispatchRepository
        svc = wire.get(AgentSwarmService)
        jobs = wire.get(RunDispatchRepository)
        status, submit = _post("/openapi/v1/agentswarm/runs",
                               _submit_body(goal="async cycle"))
        assert status == 200
        run_id = submit["run_id"]

        deadline = time.time() + 30
        while time.time() < deadline:
            status, body, _ = _get(
                f"/openapi/v1/agentswarm/runs/{run_id}?tenant={TENANT}",
                headers=AUTH,
            )
            if status != 200:
                break
            if body["status"] != "RUNNING":
                assert body["status"] == "COMPLETED"
                assert body["final_answer"] == "done over the wire"
                break
            time.sleep(0.1)
        else:
            from agentclaw.community.core.agentswarm.repository.agent import AgentRepository
            from agentclaw.community.core.agentswarm.repository.guard import GuardEventRepository
            from agentclaw.community.core.agentswarm.repository.agent_result import AgentResultRepository
            from agentclaw.community.core.agentswarm.repository.round import RoundRepository
            rid = dm.RunId(run_id)
            agents = wire.get(AgentRepository).list_by_run(rid, dm.TenantId(TENANT))
            results = wire.get(AgentResultRepository).list_by_run(rid, dm.TenantId(TENANT))
            rounds = wire.get(RoundRepository).list_by_run(rid, dm.TenantId(TENANT))
            guards = wire.get(GuardEventRepository).list_by_run(rid, dm.TenantId(TENANT))
            agents_s = [(a.name, a.status.value, a.error) for a in agents]
            guard_s = [(g.kind.value, g.details) for g in guards]
            pytest.fail(
                f"no terminal: pending={jobs.count_pending_dispatches()} "
                f"agents={agents_s} results={len(results)} "
                f"rounds={len(rounds)} guards={guard_s}"
            )
        stored = svc.get_run(run_id, TENANT)
        assert stored is not None
        assert stored.status is dm.RunStatus.COMPLETED
        assert stored.final_answer == "done over the wire"

    def test_sync_run_over_wire(self, wire):
        status, body = _post(
            "/openapi/v1/agentswarm/runs?wait=true",
            _submit_body(goal="sync cycle", idem="wire-sync"),
        )
        assert status == 200
        assert body["status"] == "COMPLETED"
        assert body["final_answer"] == "done over the wire"

    def test_resubmit_after_terminal_creates_new_run(self, wire):
        # Retry contract: idempotency joins duplicates only while the
        # original run is live; once terminal, the active key is cleared
        # and the same key must create a fresh run — the full battery
        # caught the missing clear as a 500 IntegrityError on resubmit.
        # Two orchestrated lifecycles in one test need double script capacity.
        wire.get(LLMProvider)._orchestrator.set_script(list(_ORCHESTRATOR_SCRIPT) * 2)
        status, first = _post(
            "/openapi/v1/agentswarm/runs?wait=true",
            _submit_body(goal="retry cycle", idem="wire-sync-retry"),
        )
        assert status == 200
        first_run_id = first["run_id"]
        assert first["status"] == "COMPLETED"
        assert first["final_answer"] == "done over the wire"

        status, second = _post(
            "/openapi/v1/agentswarm/runs?wait=true",
            _submit_body(goal="retry cycle", idem="wire-sync-retry"),
        )
        assert status == 200
        assert second["status"] == "COMPLETED"
        assert second["final_answer"] == "done over the wire"
        assert second["run_id"] != first_run_id

    def test_idempotency_join_over_wire(self, wire):
        body = _submit_body(goal="dedup", idem="wire-dedup")
        status, first = _post("/openapi/v1/agentswarm/runs", body)
        assert status == 200
        status, second = _post("/openapi/v1/agentswarm/runs", body)
        assert status == 200
        assert first["run_id"] == second["run_id"]
        # Join the run to its terminal state before handing control to the
        # next test: a leftover in-flight run would consume orchestrator
        # script entries across the script reset and desync the battery.
        run_id = first["run_id"]
        deadline = time.time() + 30
        while time.time() < deadline:
            status, body, _ = _get(
                f"/openapi/v1/agentswarm/runs/{run_id}?tenant={TENANT}",
                headers=AUTH,
            )
            if status != 200:
                break
            if body["status"] != "RUNNING":
                assert body["status"] == "COMPLETED"
                break
            time.sleep(0.1)

    def test_sse_stream_emits_status_and_terminal_events(self, wire):
        status, submit = _post("/openapi/v1/agentswarm/runs",
                               _submit_body(goal="streamed"))
        assert status == 200
        run_id = submit["run_id"]

        req = urllib.request.Request(
            f"{BASE}/openapi/v1/agentswarm/runs/{run_id}/events?tenant={TENANT}",
            headers={"Accept": "text/event-stream", **AUTH},
        )
        events: list[tuple[str, dict]] = []
        with urllib.request.urlopen(req, timeout=30) as resp:
            assert resp.headers["Content-Type"].startswith("text/event-stream")
            current_event = None
            for raw in resp:
                line = raw.decode().rstrip("\n")
                if line.startswith("event:"):
                    current_event = line.split(":", 1)[1].strip()
                elif line.startswith("data:") and current_event:
                    payload = json.loads(line.split(":", 1)[1].strip())
                    events.append((current_event, payload))
                    current_event = None
                    if events[-1][0] == "terminal":
                        break

        kinds = [event for event, _ in events]
        assert kinds[0] == "status"
        assert "terminal" in kinds
        terminal = [payload for event, payload in events
                    if event == "terminal"][0]
        # SSE data lines carry StreamEventDTO JSON: {event, run_id, data}.
        assert terminal["data"]["status"] == "COMPLETED"

    def test_report_renders_html_over_wire(self, wire):
        status, submit = _post("/openapi/v1/agentswarm/runs",
                               _submit_body(goal="reported"))
        assert status == 200
        run_id = submit["run_id"]

        deadline = time.time() + 30
        status = 200
        while time.time() < deadline:
            status, body, _ = _get(
                f"/openapi/v1/agentswarm/runs/{run_id}?tenant={TENANT}",
                headers=AUTH,
            )
            if status != 200:
                break
            if body["status"] != "RUNNING":
                break
            time.sleep(0.1)

        req = urllib.request.Request(
            f"{BASE}/openapi/v1/agentswarm/runs/{run_id}/report?tenant={TENANT}",
            headers=AUTH,
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert resp.status == 200
            assert "Agent Swarm" in resp.read().decode()
