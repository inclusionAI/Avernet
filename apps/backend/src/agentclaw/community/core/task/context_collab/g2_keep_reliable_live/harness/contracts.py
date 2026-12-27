"""G2 intervention values and the durable storage port implemented by L6."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from ...g1_secure_govern.actor_context import ActorContext
from ...l2_agent_network.network_refs import PrincipalRef
from ...l5_methods.rollout_contracts import SessionRoute

HARNESS_ACTOR = ActorContext(
    PrincipalRef("system", "context-collab-harness"), "product_harness"
)


class HarnessActionKind(StrEnum):
    START_INTERVENTION = "start_intervention"
    ASK_PROGRESS = "ask_progress"
    LONG_RUN_INTERVENTION = "long_run_intervention"
    MISSING_WORK_INTERVENTION = "missing_work_intervention"
    # Nonempty history that has itself gone quiet: the Stage is still RUNNING
    # after twenty minutes but its newest work message is over ten minutes old.
    STALE_WORK_INTERVENTION = "stale_work_intervention"


MESSAGES = {
    HarnessActionKind.START_INTERVENTION: "任务一直没有开始运行，请重试",
    HarnessActionKind.ASK_PROGRESS: (
        "任务已运行较长时间，请汇报当前任务进度、已完成内容、阻塞问题以及预计完成时间。"
        "请尽快推进并完成任务；如果当前遇到异常导致无法继续执行，请整体重新执行。"
    ),
    HarnessActionKind.LONG_RUN_INTERVENTION: (
        "任务为什么运行这么久还不结束？请尽快完成任务；"
        "如果当前遇到异常导致任务无法推进，请整体重新执行。"
    ),
    HarnessActionKind.MISSING_WORK_INTERVENTION: (
        "经检测，当前任务的stage：{stage_name}长时间处于RUNNING状态，"
        "但是检测不到实际工作消息，判定为任务异常，总体需要重试，请RE_DO"
    ),
    HarnessActionKind.STALE_WORK_INTERVENTION: "检测发现任务执行异常，请整体重试RE_DO",
}


@dataclass(frozen=True)
class WorkHistory:
    """Result of one remote session-history inspection.

    ``has_messages`` distinguishes "empty/unavailable" from "messages present
    but the provider reported no usable timestamp": only the former keeps the
    missing-work rule, while a present-but-undated message must not be treated
    as an empty session. ``last_message_at`` is the newest parsed instant, or
    None when the provider gave no parseable timestamp.
    """

    has_messages: bool
    last_message_at: datetime | None = None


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


class ClaimStatus(StrEnum):
    """Why a history-derived reservation did or did not append a claim.

    The caller must keep these apart: an already-claimed action only means
    "never send it again", not "stop supervising"; a changed epoch invalidates
    the observation that authorized the attempt; lost ownership ends this
    Collet's tick.
    """

    CLAIMED = "claimed"
    ALREADY_CLAIMED = "already_claimed"
    EPOCH_CHANGED = "epoch_changed"
    NOT_ELIGIBLE = "not_eligible"
    LOST_OWNERSHIP = "lost_ownership"


@dataclass(frozen=True)
class ClaimResult:
    """Outcome of one locked reservation attempt."""

    status: ClaimStatus
    action: HarnessAction | None = None


@dataclass(frozen=True)
class HarnessObservation:
    """One session-history observation bound to an exact execution epoch.

    Observation is deliberately independent of claim state: a claimed action
    must never stop the next history read. The snapshot records the execution,
    Stage, state-entry event, human-input epoch and persisted session route that
    the history result belongs to, so a slow read cannot authorize work for a
    newer epoch. ``probe_id`` is the deterministic missing-work identity for
    this epoch; it is only an anchor, never a reservation.
    """

    collet_id: int
    rollout_id: int
    stage_id: int
    stage_name: str
    state_entry_id: str
    human_activity_id: str | None
    route: SessionRoute
    probe_id: str


class ColletHarnessRepository(Protocol):
    """Product storage port; claims serialize on the Collet, not over remote IO.

    L6 reads authoritative product facts and reuses G2 policy inside its short
    transactions. It owns neither the supervision loop nor a second policy.

    Claimed actions are never automatically resent, even on timeout/crash: the
    provider may already have accepted them. Outcomes are append-only diagnostics.
    Scan uses keyset pagination so already-claimed old tasks cannot starve others.
    All eligibility checks require original Collet creation in [now - 7d, now];
    successor rollouts and human messages never renew this window.
    """

    def scan(self, after_id: int, limit: int, now: datetime) -> list[int]: ...
    def history_observation(
        self, collet_id: int, now: datetime
    ) -> HarnessObservation | None:
        """Read a >10-minute RUNNING Stage snapshot without reserving anything.

        Age uses the dispatch audit, not the human-activity clock. The snapshot
        is returned even when the matching action was already claimed: claim
        state gates delivery, never observation.
        """
        ...

    def claim_observed(
        self,
        collet_id: int,
        now: datetime,
        *,
        observation: HarnessObservation,
        has_messages: bool,
        last_message_at: datetime | None,
    ) -> ClaimResult:
        """Reserve one history-derived action for an unchanged observation epoch.

        Rebuilds the same snapshot under the Collet lock and claims the full
        candidate policy decides from the read facts: empty history is the
        missing-work rule, nonempty-but-stale history is the stale-work rule.
        A claimed identity is reported as ALREADY_CLAIMED (never resent); a
        changed execution/human epoch as EPOCH_CHANGED; loss of scheduling
        ownership as LOST_OWNERSHIP; otherwise the reservation is CLAIMED.
        """
        ...

    def claim(self, collet_id: int, now: datetime) -> HarnessAction | None:
        """Reserve the ordinary idle action (CREATE/RUNNING idle thresholds)."""
        ...

    def is_current(self, action: HarnessAction, now: datetime) -> bool: ...
    def finish(self, action: HarnessAction, outcome: str, detail: str) -> None: ...


class PendingModeRecovery(Protocol):
    """Schedule >5-minute delegated decisions and pump durable DSL intents.

    Implementations use scoped, fenced SQL claims; this entrypoint must not wait
    for Bot replies or delay the independent legacy supervision rules.
    """

    async def recover_due(self, now: datetime, limit: int) -> int: ...
