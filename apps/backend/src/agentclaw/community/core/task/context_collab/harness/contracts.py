"""Transport-free harness policy and its durable storage Plugin API."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from ..g1_secure_govern.actor_context import ActorContext
from ..l2_agent_network.network_refs import PrincipalRef
from ..l4_context_primitives.product_status import StatusEnum
from ..l5_methods.rollout_contracts import SessionRoute

HARNESS_ACTOR = ActorContext(
    PrincipalRef("system", "context-collab-harness"), "product_harness"
)

COLLET_MAX_AGE = timedelta(hours=12)
WORK_MESSAGES_GRACE = timedelta(minutes=30)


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


def due_action(status: StatusEnum, idle: timedelta) -> HarnessActionKind | None:
    """Strictly greater thresholds; six-hour escalation supersedes the nudge."""
    if status is StatusEnum.CREATE and idle > timedelta(minutes=15):
        return HarnessActionKind.START_INTERVENTION
    if status is StatusEnum.RUNNING:
        if idle > timedelta(hours=6):
            return HarnessActionKind.LONG_RUN_INTERVENTION
        if idle > timedelta(hours=2):
            return HarnessActionKind.ASK_PROGRESS
    return None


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
    """Scoped SQL boundary. Claims serialize on the Collet, not over remote IO.

    Claimed actions are never automatically resent, even on timeout/crash: the
    provider may already have accepted them. Outcomes are append-only diagnostics.
    Scan uses keyset pagination so already-claimed old tasks cannot starve others.
    All eligibility checks require original Collet creation in [now - 12h, now];
    successor rollouts and human messages never renew this window.
    """

    def scan(self, after_id: int, limit: int, now: datetime) -> list[int]: ...
    def history_candidate(self, collet_id: int, now: datetime) -> HarnessAction | None:
        """Read an unclaimed >30-minute RUNNING Stage without reserving an action.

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
