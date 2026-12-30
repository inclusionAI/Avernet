"""GuardService — behavioral guard checks over RunState (guard kinds are
persisted as ac_agent_swarm_guard_event rows by the swarm handler)."""
from __future__ import annotations

import time
import uuid

from agentclaw.community.core.agentswarm.domain.models import (
    EpochMillis, EventId, GuardEvent, GuardKind,
)
from agentclaw.community.core.agentswarm.orchestration.state import (
    RunState, normalize_objective,
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _gen_id() -> str:
    return uuid.uuid4().hex


class GuardService:

    def __init__(self, max_width: int = 8, max_depth: int = 5,
                 respawn_max: int = 3, no_progress_threshold: int = 3) -> None:
        self._max_width = max_width
        self._max_depth = max_depth
        self._respawn_max = respawn_max
        self._no_progress_threshold = no_progress_threshold

    def check_serial_collapse(self, state: RunState) -> GuardEvent | None:
        if state.total_agents_spawned == 0 and state.turn_count > self._no_progress_threshold:
            return GuardEvent(
                id=EventId(_gen_id()),
                run_id=state.run.run_id,
                tenant=state.run.tenant,
                agent_id=None,
                kind=GuardKind.SERIAL_COLLAPSE,
                details={"turns": state.turn_count, "spawns": state.total_agents_spawned},
                created_at=EpochMillis(_now_ms()),
            )
        return None

    def check_dedup(self, state: RunState, objective: str, key: str = "",
                    in_flight: tuple[dict[str, str], ...] = (),
                    batch: tuple[dict[str, str], ...] = (),
                    ) -> GuardEvent | None:
        # Dedup exists to stop a SECOND dispatch of work already in flight (or
        # already delivered). An agent that failed never dispatched a result
        # and never will, so its objective is unfinished work, not a
        # duplicate — re-spawning it is the retry the orchestrator owes the
        # goal. state.dead_objectives/state.dead_keys are exactly that retired
        # set. The key is the identity that survives rewording: a re-planned
        # objective reads nothing like the original, so only a caller-supplied
        # key can say "this is the same job".
        #
        # `batch` is what this turn has already accepted: those spawns hold
        # their work from the moment they are accepted, even though no row
        # exists until the handler dispatches them.
        roster = in_flight + batch
        normalized_key = normalize_objective(key)
        normalized = normalize_objective(objective)
        live_keys = {normalize_objective(a.get("key")) for a in roster
                     if a.get("key")}
        if normalized_key and (
                normalized_key in live_keys
                or (normalized_key in state.spawned_keys
                    and normalized_key not in state.dead_keys)):
            return self._dedupe_reject(state, objective, key, roster,
                                       "a spawn with this key is live or done")
        if normalized and normalized in {
                normalize_objective(a.get("objective", "")) for a in roster}:
            # The objective below is exempt once its worker failed, so a live
            # or just-accepted holder is the only thing standing between one
            # failure and two workers for it.
            return self._dedupe_reject(state, objective, key, roster,
                                       "this objective is live or done")
        if normalized in state.dead_objectives:
            return None
        if normalized in [normalize_objective(o)
                          for o in state.last_spawn_objectives]:
            return self._dedupe_reject(state, objective, key, roster,
                                       "this objective is live or done")
        return None

    @staticmethod
    def _dedupe_reject(state: RunState, objective: str, key: str,
                       roster: tuple[dict[str, str], ...],
                       reason: str) -> GuardEvent:
        # Name the agent to wait on: a rejection the orchestrator cannot act
        # on just gets re-emitted next turn. The key outlives rewording, so it
        # is the stronger match; the objective only helps when no key was sent.
        normalized_key = normalize_objective(key)
        normalized = normalize_objective(objective)

        def is_holder(a: dict[str, str]) -> bool:
            if normalized_key and a.get("key") and \
                    normalize_objective(a["key"]) == normalized_key:
                return True
            return bool(normalized) and \
                normalize_objective(a.get("objective")) == normalized

        holder = next((a.get("name", "") for a in roster if is_holder(a)), "")
        details = {"objective": objective, "reason": reason}
        if key:
            details["key"] = key
        if holder:
            details["in_flight_agent"] = holder
            details["hint"] = (f"{holder} is already on it; wait for that "
                               "agent instead of dispatching a second one")
        else:
            details["hint"] = ("this work is already dispatched or delivered; "
                               "wait for its result instead of re-spawning it")
        return GuardEvent(
            id=EventId(_gen_id()),
            run_id=state.run.run_id,
            tenant=state.run.tenant,
            agent_id=None,
            kind=GuardKind.DEDUPE_REJECT,
            details=details,
            created_at=EpochMillis(_now_ms()),
        )

    def check_name(self, state: RunState, envelope) -> GuardEvent | None:
        """A spawn name must be catalog-derived: exact match, or the
        spec's name as a prefix (composite spawn names carry the spec
        first, e.g. "coder_rust" from catalog "coder"). Anything else is
        a malformed intent for a run whose execution surface — kind,
        engine, identity, config manifest — is defined per catalog spec:
        executing it under a silent fallback mints agents the run never
        promised. The guard drops the intent and hands the orchestrator
        the legal-name rule so the next decision replans with it."""
        name = getattr(envelope, "name", "")
        catalog = getattr(state.run, "agent_catalog", None) or ()
        for spec in catalog:
            if name == spec.name or name.startswith(spec.name):
                return None
        legal = ", ".join(spec.name for spec in catalog) or "(catalog empty)"
        return GuardEvent(
            id=EventId(_gen_id()),
            run_id=state.run.run_id,
            tenant=state.run.tenant,
            agent_id=None,
            kind=GuardKind.NAME_UNRESOLVED,
            details={
                "name": name,
                "catalog": [spec.name for spec in catalog],
                "rule": "spawn names must be a catalog agent name, "
                        "or start with one (spec first, qualifier after)",
                "hint": f"unknown agent name {name!r}; catalog agents: {legal}",
            },
            created_at=EpochMillis(_now_ms()),
        )

    def check_depth(self, state: RunState, depth: int) -> GuardEvent | None:
        """Depth guards lineage: ``depth`` is the spawn's lineage level
        (``ac_agent_swarm_agent.depth`` + ``parent_agent_id``). The swarm is
        flat — every orchestrator spawn is a root→child edge, so it always
        arrives at depth 1 and this guard stays dormant unless recursive
        spawning is ever added. In-flight concurrency is owned by max_width
        (``check_width``), and the total-spawn census by max_total_agents in
        the termination evaluator."""
        if depth > self._max_depth:
            return GuardEvent(
                id=EventId(_gen_id()),
                run_id=state.run.run_id,
                tenant=state.run.tenant,
                agent_id=None,
                kind=GuardKind.DEPTH_EXCEEDED,
                details={"depth": depth, "max": self._max_depth},
                created_at=EpochMillis(_now_ms()),
            )
        return None

    def check_width(self, state: RunState, current_width: int) -> GuardEvent | None:
        limit = self._max_width
        options = getattr(state.run, 'run_options', None)
        if options is not None and options.max_width is not None:
            limit = min(options.max_width, self._max_width)
        if current_width >= limit:
            return GuardEvent(
                id=EventId(_gen_id()),
                run_id=state.run.run_id,
                tenant=state.run.tenant,
                agent_id=None,
                kind=GuardKind.WIDTH_EXCEEDED,
                details={"width": current_width, "max": limit},
                created_at=EpochMillis(_now_ms()),
            )
        return None

    def check_premature_finish(self, state: RunState) -> GuardEvent | None:
        if state.routed_result_count == 0 and state.total_agents_spawned == 0 and state.turn_count > 0:
            # The closed GuardKind set has no dedicated premature-finish
            # member: SERIAL_COLLAPSE is the accurate family (the
            # orchestrator ends the run alone with zero spawn activity),
            # and details["reason"] carries the exact event.
            return GuardEvent(
                id=EventId(_gen_id()),
                run_id=state.run.run_id,
                tenant=state.run.tenant,
                agent_id=None,
                kind=GuardKind.SERIAL_COLLAPSE,
                details={
                    "reason": "premature_finish",
                    "turns": state.turn_count,
                    "spawns": state.total_agents_spawned,
                    "routed_results": state.routed_result_count,
                },
                created_at=EpochMillis(_now_ms()),
            )
        return None