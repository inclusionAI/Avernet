from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agentclaw.community.core.agentswarm.domain.models import Run, AgentSpec


def normalize_objective(text: Any) -> str:
    """The comparison key the dedup guard uses for a spawn objective or key.

    One definition, three readers: the guard that rejects a duplicate, the
    store that retires a failed agent's entry, and the handler that decides
    whether a spawn pair already delivered a result. If they disagreed on
    case or whitespace, a retry would be silently swallowed as a duplicate.
    """
    return ("" if text is None else str(text)).strip().lower()


@dataclass
class RunState:
    run: Run
    round_index: int = 0
    turn_count: int = 0
    total_agents_spawned: int = 0
    last_spawn_objectives: list[str] = field(default_factory=list)
    routed_result_count: int = 0
    # Terminal agents that can never route a result (FAILED/KILLED — a
    # COMPLETED agent exits through routed_result_count). The width guard
    # subtracts them: in-flight is spawned − routed − this census, or a
    # genuinely-failed agent would occupy a width slot forever.
    terminal_without_result: int = 0
    # Who those agents were, for the prompt: [{"name", "objective", "error"}].
    # Rebuilt from durable rows at rehydrate and extended as in-slice
    # completions land, so the slice that sees a failure and a resumed slice
    # describe it identically. Excludes slice_lost rows: those are reclaim
    # artifacts the next slice respawns, not dead branches.
    failed_agents: list[dict[str, str]] = field(default_factory=list)
    # Objectives owned by those dead agents, normalized (strip+lower) the way
    # the dedup guard compares them. A dead agent's objective is NOT a
    # duplicate of work in flight — it is work that never landed — so the
    # orchestrator must be free to dispatch a replacement for it.
    dead_objectives: set[str] = field(default_factory=set)
    # Spawn keys ever accepted, and the ones a dead agent retired — same shape
    # as the objective pair above, for the dedup case text cannot settle.
    spawned_keys: set[str] = field(default_factory=set)
    dead_keys: set[str] = field(default_factory=set)
    # Every decide_turn observation, charged or not: the no-progress
    # window keys on this, while turn_count stays budgeted work only
    # (Wait/fully-deferred turns charge nothing — see orchestrator).
    decision_count: int = 0
    # Turns whose repair budget was spent on unparseable orchestrator output
    # and that were therefore re-asked (see handler._retry_after_no_decision).
    # Reset by the next decision that does parse, so it counts CONSECUTIVE
    # failures only.
    no_decision_retries: int = 0
    recent_decision: Any = None
    active_persona: AgentSpec | None = None
    # Refs of the LAST persisted wait decision — a resumed slice owes
    # durable work to those refs; any later decision resets it.
    pending_wait_refs: tuple[str, ...] = ()
