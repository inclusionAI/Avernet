"""BaaS ``eval_env`` evaluation runtime for Service Bot behavioral RSI (P1-1).

The single-environment API supports TTL renewal and per-case checkpoints.
Mounted service Bot runs opt into two immutable environments. Each provisioner
must return its own sandbox_id and binding_id. Both arms use fresh sessions.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from avernet_evolution.core.evolution_verify.rsi_gate import ComparisonReport

from agentclaw.community.core.apply_engine.desired_state import DesiredState
from agentclaw.community.core.bot_genome.compile import compile_spec
from agentclaw.community.core.bot_genome.models import ContentReader
from agentclaw.community.core.bot_genome.spec_models import GenomeSpec
from agentclaw.community.core.evolution_runs.eval_runtime_protocol import (
    CaseRolloutOutcome,
    EvalCase,
    EvalRuntimeKind,
    EvalTargetRequest,
    EvalTargetRuntimeProtocol,
    UnsupportedEvalTargetError,
)

from .protocols import RunConflict
from .recovery import ArmCheckpoint, CheckpointError, TerminalInferenceError

_UNSUPPORTED_BOT_TYPES = frozenset({"desktop", "desktop_bot"})
_UNSUPPORTED_ENGINES = frozenset({"hermes", "aicoding", "aicoding_app"})
_MIN_TTL_MINUTES = 30
_MAX_TTL_MINUTES = 1440


def assert_bot_eval_env_supported(bot_type: str, engine_type: str) -> None:
    """Fail closed for Bot types and engines unsupported by Bot Session Open API."""

    norm_bot = bot_type.strip().lower()
    norm_engine = engine_type.strip().lower()
    if norm_bot in _UNSUPPORTED_BOT_TYPES:
        raise UnsupportedEvalTargetError(
            f"BaaS eval_env Bot Session Open API does not support bot_type={bot_type!r}"
        )
    if norm_engine in _UNSUPPORTED_ENGINES:
        raise UnsupportedEvalTargetError(
            f"BaaS eval_env Bot Session Open API does not support engine_type={engine_type!r}"
        )


@runtime_checkable
class RevisionSpecLoaderProtocol(Protocol):
    """Loads an immutable ``GenomeSpec`` and its blob ``ContentReader`` without caching full snapshots."""

    def load_revision(self, revision_id: str) -> tuple[GenomeSpec, ContentReader]: ...


@runtime_checkable
class EvalEnvProvisionerProtocol(Protocol):
    """Adapter over BaaS ``ServiceBotEvalService`` + ``update_device_ttl`` + state materialization."""

    async def create_environment(
        self,
        bot_id: str,
        bot_version: str,
        *,
        actor_id: str,
        owner_id: str,
        default_tag: str,
        ttl_minutes: int,
    ) -> dict[str, Any]: ...

    async def renew_environment_ttl(
        self, sandbox_id: str, ttl_minutes: int
    ) -> None: ...

    async def destroy_environment(
        self,
        bot_id: str,
        bot_version: str,
        *,
        actor_id: str,
        owner_id: str,
        default_tag: str,
        reason: str,
    ) -> None: ...

    async def materialize_desired_state(
        self,
        sandbox_id: str,
        desired_state: DesiredState,
        content: ContentReader,
    ) -> None: ...


@runtime_checkable
class BotSessionApiClientProtocol(Protocol):
    """Adapter over ``Bot：会话 Open API`` (``POST /openapi/v1/messages`` & session history)."""

    async def send_message(
        self,
        *,
        bot_id: str,
        sandbox_id: str,
        session_id: str | None,
        prompt: str,
        seed: int,
    ) -> dict[str, Any]: ...

    async def list_messages(self, *, session_id: str) -> list[dict[str, str]]: ...


@runtime_checkable
class RolloutScorerProtocol(Protocol):
    """Independent Judge or deterministic rule scorer (strategy never self-grades)."""

    async def score(
        self, case: EvalCase, transcript: tuple[dict[str, str], ...]
    ) -> tuple[bool, float]: ...


class BaasEvalEnvRuntime(EvalTargetRuntimeProtocol):
    """Isolated BaaS ``eval_env`` target runtime for behavioral Service Bot RSI."""

    kind: EvalRuntimeKind = "baas_eval_env"

    def __init__(
        self,
        *,
        provisioner: EvalEnvProvisionerProtocol,
        spec_loader: RevisionSpecLoaderProtocol,
        session_api: BotSessionApiClientProtocol,
        scorer: RolloutScorerProtocol,
        renew_every_n_cases: int | None = 5,
        recovery: ArmCheckpoint | None = None,
        on_outcome: Callable[[CaseRolloutOutcome], Awaitable[None]] | None = None,
    ) -> None:
        if renew_every_n_cases is not None and renew_every_n_cases < 1:
            raise ValueError("renew_every_n_cases must be >= 1")
        self._provisioner = provisioner
        self._spec_loader = spec_loader
        self._session_api = session_api
        self._scorer = scorer
        self._renew_every = renew_every_n_cases
        self._on_outcome = on_outcome
        self._recovery = recovery

    def _checkpoint_path(
        self, checkpoint_dir: Path | None, revision_id: str, case_id: str
    ) -> Path | None:
        if checkpoint_dir is None:
            return None
        safe_rev = revision_id.replace(":", "_").replace("/", "_")
        safe_case = case_id.replace("/", "_")
        return checkpoint_dir / safe_rev / f"{safe_case}.json"

    async def _run_revision_cases(
        self,
        *,
        request: EvalTargetRequest,
        sandbox_id: str,
        revision_id: str,
        ttl_minutes: int,
    ) -> list[CaseRolloutOutcome]:
        await self._prepare(sandbox_id, revision_id)
        return await self._rollout(request, sandbox_id, revision_id, ttl_minutes)

    async def _prepare(self, sandbox_id: str, revision_id: str) -> None:
        spec, content = self._spec_loader.load_revision(revision_id)
        desired = compile_spec(spec, content)
        await self._provisioner.materialize_desired_state(sandbox_id, desired, content)

    async def _rollout(
        self,
        request: EvalTargetRequest,
        sandbox_id: str,
        revision_id: str,
        ttl_minutes: int,
    ) -> list[CaseRolloutOutcome]:
        outcomes: list[CaseRolloutOutcome] = []
        executed_since_renew = 0
        for index, case in enumerate(request.cases):
            if self._recovery:
                restored = await self._recovery.begin(
                    index, case, revision_id, sandbox_id=sandbox_id
                )
                if restored is not None:
                    outcomes.append(restored)
                    if self._on_outcome:
                        await self._on_outcome(restored)
                    continue
            ckpt = self._checkpoint_path(
                request.checkpoint_dir, revision_id, case.case_id
            )
            if ckpt is not None and ckpt.is_file():
                outcomes.append(
                    CaseRolloutOutcome.from_dict(
                        json.loads(ckpt.read_text(encoding="utf-8"))
                    )
                )
                continue

            if (
                self._renew_every is not None
                and executed_since_renew > 0
                and executed_since_renew % self._renew_every == 0
            ):
                await self._provisioner.renew_environment_ttl(sandbox_id, ttl_minutes)

            session_id: str | None = None
            transcript = ()
            try:
                while True:
                    session_id = None
                    try:
                        for prompt in case.turns:
                            resp = await self._session_api.send_message(
                                bot_id=request.bot_id,
                                sandbox_id=sandbox_id,
                                session_id=session_id,
                                prompt=prompt,
                                seed=request.seed,
                            )
                            session_id = str(resp["session_id"])
                        break
                    except TerminalInferenceError as exc:
                        if (
                            not self._recovery
                            or not await self._recovery.retry_inference(
                                exc.reason, sandbox_id
                            )
                        ):
                            raise
                assert session_id is not None
                transcript = tuple(
                    await self._session_api.list_messages(session_id=session_id)
                )
                passed, score = await self._scorer.score(case, transcript)
                outcome = CaseRolloutOutcome(
                    case_id=case.case_id,
                    revision_id=revision_id,
                    session_id=session_id,
                    transcript=transcript,
                    passed=passed,
                    score=score,
                )
            except (CheckpointError, RunConflict):
                raise
            except Exception as exc:  # noqa: BLE001 - record per-case error as unknown/failed
                outcome = CaseRolloutOutcome(
                    case_id=case.case_id,
                    revision_id=revision_id,
                    session_id=session_id or "",
                    transcript=transcript,
                    passed=False,
                    score=0.0,
                    error=f"{type(exc).__name__}: {exc}",
                )

            if self._recovery:
                await self._recovery.finish(outcome)
            executed_since_renew += 1
            if ckpt is not None:
                ckpt.parent.mkdir(parents=True, exist_ok=True)
                ckpt.write_text(
                    json.dumps(
                        outcome.to_dict(), ensure_ascii=False, sort_keys=True, indent=2
                    )
                    + "\n",
                    encoding="utf-8",
                )
            outcomes.append(outcome)
            if self._on_outcome is not None:
                await self._on_outcome(outcome)
        return outcomes

    async def evaluate(self, request: EvalTargetRequest) -> ComparisonReport:
        assert_bot_eval_env_supported(request.bot_type, request.engine_type)
        if not request.cases:
            raise ValueError("EvalTargetRequest requires at least one EvalCase")
        ttl_minutes = max(_MIN_TTL_MINUTES, min(_MAX_TTL_MINUTES, request.ttl_minutes))
        default_tag = f"rsi-eval-{request.run_id}"

        env = await self._provisioner.create_environment(
            request.bot_id,
            request.bot_version,
            actor_id=request.actor_id,
            owner_id=request.owner_id,
            default_tag=default_tag,
            ttl_minutes=ttl_minutes,
        )
        sandbox_id = str(env["sandbox_id"])
        try:
            parent_outcomes = await self._run_revision_cases(
                request=request,
                sandbox_id=sandbox_id,
                revision_id=request.parent_revision_id,
                ttl_minutes=ttl_minutes,
            )
            candidate_outcomes = await self._run_revision_cases(
                request=request,
                sandbox_id=sandbox_id,
                revision_id=request.candidate_revision_id,
                ttl_minutes=ttl_minutes,
            )
        finally:
            await self._provisioner.destroy_environment(
                request.bot_id,
                request.bot_version,
                actor_id=request.actor_id,
                owner_id=request.owner_id,
                default_tag=default_tag,
                reason=f"rsi_eval_complete:{request.run_id}",
            )

        return self._compare(request, parent_outcomes, candidate_outcomes)

    async def evaluate_isolated_pair(
        self, request: EvalTargetRequest, candidate: BaasEvalEnvRuntime
    ) -> tuple[ComparisonReport, list[CaseRolloutOutcome], list[CaseRolloutOutcome]]:
        """Provision serially, verify both immutable copies, then run fresh paired sessions."""
        assert_bot_eval_env_supported(request.bot_type, request.engine_type)
        if (
            request.bot_type != "service"
            or not request.cases
            or len({c.case_id for c in request.cases}) != len(request.cases)
            or request.parent_revision_id == request.candidate_revision_id
            or request.checkpoint_dir is not None
            or self._provisioner is candidate._provisioner
        ):
            raise ValueError(
                "isolated evaluation requires two service Bot copies and fresh cases"
            )
        ttl = max(_MIN_TTL_MINUTES, min(_MAX_TTL_MINUTES, request.ttl_minutes))
        suffix = hashlib.sha256(request.run_id.encode()).hexdigest()[:16]
        devices: set[str] = set()
        bindings: set[int] = set()
        arms = []
        async with AsyncExitStack() as stack:
            for role, runtime, revision in (
                ("p", self, request.parent_revision_id),
                ("c", candidate, request.candidate_revision_id),
            ):
                tag = f"eval-{role}-{suffix}"
                provisioner = runtime._provisioner
                env = await provisioner.create_environment(
                    request.bot_id,
                    request.bot_version,
                    actor_id=request.actor_id,
                    owner_id=request.owner_id,
                    default_tag=tag,
                    ttl_minutes=ttl,
                )
                stack.push_async_callback(
                    provisioner.destroy_environment,
                    request.bot_id,
                    request.bot_version,
                    actor_id=request.actor_id,
                    owner_id=request.owner_id,
                    default_tag=tag,
                    reason=f"rsi_eval_complete:{request.run_id}",
                )
                device = env["sandbox_id"]
                binding = env["binding_id"]
                if (
                    not device
                    or not binding
                    or device in devices
                    or binding in bindings
                ):
                    raise ValueError("missing or shared evaluation device or binding")
                devices.add(device)
                bindings.add(binding)
                await runtime._prepare(device, revision)
                arms.append((runtime, device, revision))

            # A sibling must finish or be cancelled before either lease is released.
            async with asyncio.TaskGroup() as group:
                tasks = [
                    group.create_task(runtime._rollout(request, device, revision, ttl))
                    for runtime, device, revision in arms
                ]
            parent, child = (task.result() for task in tasks)
            sessions = [o.session_id for o in parent + child if o.error is None]
            if not all(sessions) or len(set(sessions)) != len(sessions):
                raise ValueError("missing or reused paired evaluation session")
            if self._recovery:
                await self._recovery.checkpoint.save("pair_finished", True)
        return self._compare(request, parent, child), parent, child

    @staticmethod
    def _compare(
        request: EvalTargetRequest,
        parent_outcomes: list[CaseRolloutOutcome],
        candidate_outcomes: list[CaseRolloutOutcome],
    ) -> ComparisonReport:
        parent_by_id = {o.case_id: o for o in parent_outcomes}
        cand_by_id = {o.case_id: o for o in candidate_outcomes}

        unknown_count = 0
        regressions = 0
        resolved_delta = 0
        scored = 0
        for case in request.cases:
            p_out = parent_by_id[case.case_id]
            c_out = cand_by_id[case.case_id]
            if p_out.error is not None or c_out.error is not None:
                unknown_count += 1
                continue
            scored += 1
            if p_out.passed and not c_out.passed:
                regressions += 1
            if c_out.passed and not p_out.passed:
                resolved_delta += 1
            elif p_out.passed and not c_out.passed:
                resolved_delta -= 1

        return ComparisonReport(
            comparison_mode="paired",
            comparison_id=f"baas-eval-{request.run_id}",
            conditions_sha256=request.conditions_sha256,
            baseline_id=request.baseline_id,
            comparable=unknown_count == 0,
            scope_mode="full",
            scheduled=len(request.cases),
            scored=scored,
            unknown_count=unknown_count,
            policy_violations=0,
            in_scope_regression_count=regressions,
            in_scope_resolved_delta=resolved_delta,
            asset_touched_regressions=0,
            control_domain_drop=0,
            control_domain_total=0,
        )
