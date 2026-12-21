"""Long-running Stage probes, interventions and durable five-minute follow-ups."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timezone

from agentclaw.community.log import get_logger
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env

from ...l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from .contracts import (
    ColletRecoveryRepository,
    RecoveryAssessment,
    RecoveryFollowup,
    RecoveryHealthAnalyzer,
    RecoveryIntervention,
)
from .recovery import (
    HealthVerdict,
    followup_decision,
    shows_new_work,
)

logger = get_logger()


class LongRunningRecoverySupervisor:
    """Run bounded provider IO outside SQL transactions; L6 owns all fences."""

    def __init__(
        self,
        repository: ColletRecoveryRepository,
        products: ProductProfileServiceProtocol,
        analyzer: RecoveryHealthAnalyzer,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._repository = repository
        self._products = products
        self._analyzer = analyzer
        self._clock = clock
        self._after_ids: dict[tuple[str, str], int] = {}

    async def run_once(self, *, limit: int = 50) -> dict[str, int]:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("recovery limit must be an integer in 1..1000")
        result = {
            "followups": 0,
            "probes": 0,
            "interventions": 0,
            "recovered": 0,
            "blocked": 0,
            "errors": 0,
        }
        followups = await asyncio.to_thread(
            self._repository.claim_due_followups, self._clock(), limit
        )
        for followup in followups:
            result["followups"] += 1
            try:
                decision, intervention = await self._process_followup(followup)
                if decision == "recovered":
                    result["recovered"] += 1
                elif decision == "block":
                    result["blocked"] += 1
                if intervention is not None:
                    await self._dispatch(intervention)
                    result["interventions"] += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - isolate each incident
                result["errors"] += 1
                logger.warning(
                    "CONTEXT_COLLAB_ERROR, harness.recovery_followup_failed "
                    "incident_id=%s error_type=%s",
                    followup.incident_id,
                    type(exc).__name__,
                )

        scope = (get_current_avernet_tenant(), get_current_env())
        batch = await asyncio.to_thread(
            self._repository.scan_recovery,
            self._after_ids.get(scope, 0),
            limit,
            self._clock(),
        )
        self._after_ids[scope] = batch.next_after_id
        for target in batch.targets:
            try:
                probe = await asyncio.to_thread(
                    self._repository.claim_probe, target, self._clock()
                )
                if probe is None:
                    continue
                result["probes"] += 1
                checkpoint, assessment = await self._analyzer.checkpoint_and_assess(
                    target
                )
                intervention = await asyncio.to_thread(
                    self._repository.finish_probe,
                    probe,
                    assessment,
                    checkpoint,
                    self._clock(),
                )
                if intervention is not None:
                    await self._dispatch(intervention)
                    result["interventions"] += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - isolate each Collet
                result["errors"] += 1
                logger.warning(
                    "CONTEXT_COLLAB_ERROR, harness.recovery_probe_failed "
                    "collet_id=%d error_type=%s",
                    target.collet_id,
                    type(exc).__name__,
                )
        return result

    async def _process_followup(
        self, followup: RecoveryFollowup
    ) -> tuple[str, RecoveryIntervention | None]:
        if followup.stage_progressed or followup.target is None:
            checkpoint = followup.baseline
            assessment = RecoveryAssessment(
                HealthVerdict.HEALTHY_PROGRESSING.value, "stage_progressed"
            )
        else:
            checkpoint, assessment = await self._analyzer.checkpoint_and_assess(
                followup.target
            )
            if shows_new_work(followup.baseline, checkpoint):
                assessment = RecoveryAssessment(
                    HealthVerdict.HEALTHY_PROGRESSING.value,
                    "new_runtime_work_evidence",
                )
            elif assessment.verdict != HealthVerdict.INCONCLUSIVE.value:
                # A planner/provider acknowledgement or a still-RUNNING Session is
                # not recovery.  The intervention succeeds only when the Stage
                # advances or the Session emits credible new work evidence.
                assessment = RecoveryAssessment(
                    HealthVerdict.STALLED_RECOVERABLE.value,
                    "no_new_runtime_work_evidence",
                )
        try:
            verdict = HealthVerdict(assessment.verdict)
        except ValueError:
            verdict = HealthVerdict.INCONCLUSIVE
            assessment = RecoveryAssessment(verdict.value, "invalid_assessment")
        decision = followup_decision(followup.attempt, verdict)
        intervention = await asyncio.to_thread(
            self._repository.finish_followup,
            followup,
            assessment,
            checkpoint,
            decision,
            self._clock(),
        )
        return decision, intervention

    async def _dispatch(self, intervention: RecoveryIntervention) -> None:
        message = (
            f"系统巡检发现阶段“{intervention.target.stage_name}”运行超过1小时，"
            f"且第{intervention.attempt}次检查未发现可信的新运行证据。"
            "请检查当前执行会话并采取恢复措施；如果原方案不能继续，请重新执行或调整方案。"
        )
        try:
            response = await self._products.interactive(
                intervention.target.rollout_id,
                intervention.action_id,
                message,
            )
            outcome, detail = "sent", response.type.value
        except asyncio.CancelledError:
            await asyncio.to_thread(
                self._repository.finish_intervention,
                intervention,
                "unknown",
                "CancelledError",
                self._clock(),
            )
            raise
        except Exception as exc:  # noqa: BLE001 - provider may have accepted it
            outcome, detail = "unknown", type(exc).__name__
        await asyncio.to_thread(
            self._repository.finish_intervention,
            intervention,
            outcome,
            detail,
            self._clock(),
        )
