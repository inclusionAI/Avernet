"""G2 intervention values and the durable storage port implemented by L6."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from ...g1_secure_govern.actor_context import ActorContext
from ...l2_agent_network.network_refs import PrincipalRef
from ...l5_methods.rollout_contracts import SessionRoute

if TYPE_CHECKING:
    from .recovery import SessionCheckpoint

HARNESS_ACTOR = ActorContext(
    PrincipalRef("system", "context-collab-harness"), "product_harness"
)


class HarnessActionKind(StrEnum):
    START_INTERVENTION = "start_intervention"
    ASK_PROGRESS = "ask_progress"
    LONG_RUN_INTERVENTION = "long_run_intervention"
    MISSING_WORK_INTERVENTION = "missing_work_intervention"


MESSAGES = {
    HarnessActionKind.START_INTERVENTION: "任务一直没有开始运行，请重试",
    HarnessActionKind.ASK_PROGRESS: "任务已运行较长时间，请汇报当前任务进度、已完成内容、阻塞问题以及预计完成时间。",
    HarnessActionKind.LONG_RUN_INTERVENTION: "任务为什么运行这么久还不结束",
    HarnessActionKind.MISSING_WORK_INTERVENTION: (
        "经检测，当前任务的stage：{stage_name}长时间处于RUNNING状态，"
        "但是检测不到实际工作消息，判定为任务异常，总体需要重试，请RE_DO"
    ),
}


@dataclass(frozen=True)
class HarnessAction:
    """One reserved action for an exact rollout/stage/human-activity epoch."""

    action_id: str
    collet_id: int
    rollout_id: int
    stage_id: int
    kind: HarnessActionKind
    stage_name: str
    # CREATE interventions have no session; history probes and questions need a route.
    route: SessionRoute | None = None


class ColletHarnessRepository(Protocol):
    """Product storage port; claims serialize on the Collet, not over remote IO.

    L6 reads authoritative product facts and reuses G2 policy inside its short
    transactions. It owns neither the supervision loop nor a second policy.

    Claimed actions are never automatically resent, even on timeout/crash: the
    provider may already have accepted them. Outcomes are append-only diagnostics.
    Scan uses keyset pagination so already-claimed old tasks cannot starve others.
    All eligibility checks require original Collet creation in [now - 12h, now];
    successor rollouts and human messages never renew this window.
    """

    def scan(self, after_id: int, limit: int, now: datetime) -> list[int]: ...
    def history_candidate(self, collet_id: int, now: datetime) -> HarnessAction | None:
        """Read an unclaimed >10-minute RUNNING Stage without reserving an action.

        Age uses the dispatch audit, not the human-activity clock. Nonempty
        history consumes no claim, so future ticks can inspect again.
        """
        ...

    def claim(
        self,
        collet_id: int,
        now: datetime,
        *,
        expected: HarnessAction | None = None,
    ) -> HarnessAction | None:
        """Reserve the ordinary idle action, or an unchanged history candidate.

        Pass expected only after empty history or exhausted read retries. Under
        the Collet lock, reject changed execution/human epoch/scope/eligibility.
        """
        ...

    def is_current(self, action: HarnessAction, now: datetime) -> bool: ...
    def finish(self, action: HarnessAction, outcome: str, detail: str) -> None: ...


class PendingModeRecovery(Protocol):
    """Schedule >5-minute delegated decisions and pump durable DSL intents.

    Implementations use scoped, fenced SQL claims; this entrypoint must not wait
    for Bot replies or delay the independent legacy supervision rules.
    """

    async def recover_due(self, now: datetime, limit: int) -> int: ...


@dataclass(frozen=True)
class RecoveryTarget:
    """One authoritative long-running logical Stage and its current route."""

    collet_id: int
    rollout_id: int
    stage_id: int
    stage_key: str
    stage_name: str
    state_entry_id: str
    state_entered_at: datetime
    route: SessionRoute


@dataclass(frozen=True)
class RecoveryScanBatch:
    """One bounded SQL page plus the keyset cursor for the next scheduler tick."""

    targets: tuple[RecoveryTarget, ...]
    next_after_id: int


@dataclass(frozen=True)
class RecoveryProbe:
    claim_id: str
    target: RecoveryTarget


@dataclass(frozen=True)
class RecoveryAssessment:
    verdict: str
    reason: str


@dataclass(frozen=True)
class RecoveryIntervention:
    incident_id: str
    intervention_id: str
    action_id: str
    attempt: int
    target: RecoveryTarget
    baseline: "SessionCheckpoint"
    followup_due_at: datetime


@dataclass(frozen=True)
class RecoveryFollowup:
    collet_id: int
    incident_id: str
    intervention_id: str
    attempt: int
    claim_id: str
    baseline: "SessionCheckpoint"
    target: RecoveryTarget | None
    stage_progressed: bool


class RecoveryHealthAnalyzer(Protocol):
    async def checkpoint_and_assess(
        self, target: RecoveryTarget
    ) -> tuple["SessionCheckpoint", RecoveryAssessment]: ...


class ColletRecoveryRepository(Protocol):
    """L6 persistence port for leased probes and five-minute follow-ups."""

    def scan_recovery(
        self, after_id: int, limit: int, now: datetime
    ) -> RecoveryScanBatch: ...

    def claim_probe(
        self, target: RecoveryTarget, now: datetime
    ) -> RecoveryProbe | None: ...

    def finish_probe(
        self,
        probe: RecoveryProbe,
        assessment: RecoveryAssessment,
        checkpoint: "SessionCheckpoint",
        now: datetime,
    ) -> RecoveryIntervention | None: ...

    def claim_due_followups(
        self, now: datetime, limit: int
    ) -> list[RecoveryFollowup]: ...

    def finish_followup(
        self,
        followup: RecoveryFollowup,
        assessment: RecoveryAssessment,
        checkpoint: "SessionCheckpoint",
        decision: str,
        now: datetime,
    ) -> RecoveryIntervention | None: ...

    def finish_intervention(
        self,
        intervention: RecoveryIntervention,
        outcome: str,
        detail: str,
        now: datetime,
    ) -> None: ...
