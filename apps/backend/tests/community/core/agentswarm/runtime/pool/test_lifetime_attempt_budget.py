"""Lifetime attempt-budget tests: ``max_attempts`` is per agent per RUN.

A persona lives one attempt (D-J), so the attempt budget bounds how many
personas one agent may mint over the whole run. Before this, the budget was
only the in-slice retry counter: a slice that died mid-flight left its row
behind and the next claim started the count at 1 again, so a poisoned agent
minted a fresh persona on every slice (observed on PRE: six personas for one
agent in 70 minutes). The ledger is the durable retry history, so the pool
reads what earlier slices already spent before it provisions.

A parked row is not a spent try — the park is the authorization wait and the
next slice adopts the same window — which is why the repository counts it out.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid

from agentclaw.community.core.agentswarm.domain.models import (
    AgentSpec, EpochMillis, ProviderKind, RequestMetadata, Run, RunId,
    RunStatus, SubagentResult, TaskEnvelope, TenantId,
)
from agentclaw.community.core.agentswarm.runtime.pool import SubagentRuntime

LOGGER = "agentclaw.community.core.agentswarm.runtime.pool.impl"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _mk_run() -> Run:
    return Run(
        run_id=RunId("run-" + uuid.uuid4().hex[:8]),
        tenant=TenantId("tenant-a"),
        goal="budget goal",
        agent_catalog=(AgentSpec(name="scout", role="worker"),),
        provider=ProviderKind("stub"),
        request_metadata=RequestMetadata(),
        status=RunStatus.RUNNING,
        started_at=EpochMillis(_now_ms()),
    )


def _mk_envelope() -> TaskEnvelope:
    return TaskEnvelope(
        name="scout", objective="do the thing", output_schema={}, boundaries="",
        parent_goal="budget goal",
    )


class _TransientSubagent:
    """Setup always fails retryably, so the attempt count is the budget."""

    def __init__(self, spec: AgentSpec) -> None:
        self.name = spec.name
        self.executor_id = "ac_x"
        self.executor_name = spec.name

    async def setup(self) -> None:
        raise RuntimeError("transient boom")

    async def run_task(self, envelope: TaskEnvelope) -> SubagentResult:
        raise AssertionError("run_task must never run when setup fails")

    async def teardown(self) -> None:
        pass

    async def halt(self) -> None:
        pass


class _TransientFactory:
    def __init__(self) -> None:
        self.creates = 0

    def create(self, spec, run, agent_id=None, attempt=1):
        self.creates += 1
        return _TransientSubagent(spec)


class _LedgerStore:
    """Binding store double that answers the two additive SPI reads."""

    def __init__(self, burned: int = 0, ordinal_base: int = 1,
                 read_error: Exception | None = None,
                 with_burned_read: bool = True) -> None:
        self.burned = burned
        self.ordinal_base = ordinal_base
        self.read_error = read_error
        if with_burned_read:
            self.burned_attempts = self._burned_attempts
        self.intents: list[int] = []
        self.results: list[tuple[int, str]] = []

    async def next_attempt_ordinal(self, run, agent_id) -> int:
        return self.ordinal_base

    async def _burned_attempts(self, run, agent_id) -> int:
        if self.read_error is not None:
            raise self.read_error
        return self.burned

    async def journal_attempt_intent(self, run, agent_id, claim_epoch,
                                     attempt, executor_kind, executor_id,
                                     executor_name) -> None:
        self.intents.append(attempt)

    async def record_agent_binding(self, *args, **kwargs) -> None:
        pass

    async def journal_attempt_result(self, run, agent_id, claim_epoch,
                                     attempt, result_status,
                                     result_message) -> None:
        self.results.append((attempt, result_status))

    async def record_agent_bot_state(self, *args, **kwargs) -> None:
        pass


def _run_once(store: _LedgerStore | None, boot_max: int = 3):
    async def main():
        factory = _TransientFactory()
        rt = SubagentRuntime(
            factory=factory, max_attempts=boot_max, binding_store=store,
        )
        await rt.start()
        try:
            await rt.spawn(_mk_run(), _mk_envelope())
            results = await rt.wait_for_completions()
        finally:
            await rt.stop()
        return factory, results

    return asyncio.run(main())


class TestLifetimeAttemptBudget:

    def test_spent_budget_mints_no_persona(self, caplog):
        store = _LedgerStore(burned=3, ordinal_base=4)

        with caplog.at_level(logging.WARNING, logger=LOGGER):
            factory, (result,) = _run_once(store)

        # Three provisionings already happened in earlier slices; the fourth
        # would be a persona nobody reads the output of.
        assert factory.creates == 0
        assert store.intents == []
        assert result["status"].value == "FAILED"
        assert result["error"] == "attempts_exhausted"
        assert result["attempts"] == 3
        assert any("attempt budget exhausted" in rec.getMessage()
                   for rec in caplog.records)

    def test_budget_already_overdrawn_still_refuses(self):
        # A run that predates the budget (or raced it) can be past the cap.
        store = _LedgerStore(burned=6, ordinal_base=7)

        factory, (result,) = _run_once(store)

        assert factory.creates == 0
        assert result["attempts"] == 6
        assert result["error"] == "attempts_exhausted"

    def test_remaining_budget_caps_this_slice(self):
        # One provisioning spent earlier: this claim may still try twice,
        # and the ordinals continue from the ledger (2, 3), never restart.
        store = _LedgerStore(burned=1, ordinal_base=2)

        factory, (result,) = _run_once(store)

        assert factory.creates == 2
        assert store.intents == [2, 3]
        assert result["attempts"] == 2
        assert result["error"] == "transient boom"
        # The terminal journal lands on the last ordinal it actually used.
        assert store.results[-1] == (3, "FAILED")

    def test_no_ledger_read_keeps_the_per_slice_budget(self):
        # A store double (or an older composition) without the read keeps
        # the pre-change behaviour instead of taking the worker loop down.
        store = _LedgerStore(with_burned_read=False)

        factory, (result,) = _run_once(store)

        assert factory.creates == 3
        assert result["attempts"] == 3

    def test_unreadable_ledger_does_not_kill_a_healthy_agent(self, caplog):
        store = _LedgerStore(read_error=RuntimeError("db hiccup"))

        with caplog.at_level(logging.WARNING, logger=LOGGER):
            factory, (result,) = _run_once(store)

        assert factory.creates == 3
        assert result["error"] == "transient boom"
        assert any("burned-attempt read failed" in rec.getMessage()
                   for rec in caplog.records)
