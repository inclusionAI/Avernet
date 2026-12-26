"""G2 intervention values and the durable storage port implemented by L6."""

from dataclasses import asdict, dataclass, field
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
    HarnessActionKind.ASK_PROGRESS: "任务已运行较长时间，请汇报当前任务进度、已完成内容、阻塞问题以及预计完成时间。",
    HarnessActionKind.LONG_RUN_INTERVENTION: "任务为什么运行这么久还不结束",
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
    # Transient probe fact: the committed dispatch audit instant, consumed by the
    # pure probe-deferral policy. It is deliberately excluded from equality and
    # from ``action_record`` so the durable claim payload, its equality check and
    # the product-harness-v1 identity bytes stay unchanged.
    dispatched_at: datetime | None = field(default=None, compare=False, repr=False)


def action_record(action: HarnessAction) -> dict:
    """The persisted claim payload; probe-only transients never enter events."""
    record = asdict(action)
    record.pop("dispatched_at", None)
    return record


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

    def claim_stale(
        self,
        collet_id: int,
        now: datetime,
        *,
        expected: HarnessAction,
        last_message_at: datetime,
    ) -> HarnessAction | None:
        """Reserve the stale-work action after the remote session read.

        Re-verifies the pre-read probe under the Collet lock, then claims only
        when the Stage has run for over twenty minutes and the newest work message
        is over ten minutes old. Recent sessions return None so the caller keeps
        the ordinary idle fall-through; a changed execution epoch also returns
        None rather than authorizing work from stale facts.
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
