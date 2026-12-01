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


class HarnessActionKind(StrEnum):
    START_INTERVENTION = "start_intervention"
    ASK_PROGRESS = "ask_progress"
    LONG_RUN_INTERVENTION = "long_run_intervention"


MESSAGES = {
    HarnessActionKind.START_INTERVENTION: "任务一直没有开始运行，请重试",
    HarnessActionKind.ASK_PROGRESS: "任务已运行较长时间，请汇报当前任务进度、已完成内容、阻塞问题以及预计完成时间。",
    HarnessActionKind.LONG_RUN_INTERVENTION: "任务为什么运行这么久还不结束",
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
    # CREATE interventions have no session; progress questions require a route.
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
    def claim(self, collet_id: int, now: datetime) -> HarnessAction | None: ...
    def is_current(self, action: HarnessAction, now: datetime) -> bool: ...
    def finish(self, action: HarnessAction, outcome: str, detail: str) -> None: ...
