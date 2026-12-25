"""Closed-set StrEnums and value objects for the agentswarm domain (D18 vocabulary)."""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class RunStatus(StrEnum):
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"
    GUARD_KILLED = "GUARD_KILLED"
    STUCK = "STUCK"


class AgentStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    KILLED = "KILLED"


class AgentKind(StrEnum):
    LLM = "llm"
    BOT = "bot"


class BotState(StrEnum):
    PROVISIONING = "PROVISIONING"
    AWAITING_AUTHORIZATION = "AWAITING_AUTHORIZATION"
    READY = "READY"
    AUTHORIZATION_REJECTED = "AUTHORIZATION_REJECTED"
    AUTHORIZATION_EXPIRED = "AUTHORIZATION_EXPIRED"
    CREATE_FAILED = "CREATE_FAILED"
    APPLY_FAILED = "APPLY_FAILED"


class MessageRole(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"
    DECISION = "decision"


class GuardKind(StrEnum):
    SERIAL_COLLAPSE = "serial_collapse"
    SPURIOUS_PARALLELISM = "spurious_parallelism"
    DEDUPE_REJECT = "dedupe_reject"
    DEPTH_EXCEEDED = "depth_exceeded"
    WIDTH_EXCEEDED = "width_exceeded"
    NAME_UNRESOLVED = "name_unresolved"
    TIMEOUT = "timeout"
    KILL = "kill"
    STUCK = "stuck"
    PROMPT_INJECTION = "prompt_injection"


class TerminationReason(StrEnum):
    FINISH = "finish"
    NO_DECISION = "no_decision"
    NO_PROGRESS = "no_progress"
    TURN_BUDGET = "turn_budget"
    MAX_AGENTS = "max_agents"
    WALL_CLOCK = "wall_clock"
    CANCELLED = "cancelled"
    STUCK = "stuck"
    ERROR = "error"
    GUARD = "guard"
    # A bot agent kept producing answers its eval rejected until the retry
    # budget ran out. Distinct from ERROR/STUCK: nothing broke, the work was
    # simply never accepted.
    EVAL_EXHAUSTED = "eval_exhausted"


class DecisionKind(StrEnum):
    SPAWN_AGENT = "spawn_agent"
    WAIT = "wait"
    HANDOFF = "handoff"
    FINISH = "finish"


# Content kind persisted for a turn the parser could not decode. Deliberately
# NOT a DecisionKind member: nothing ever constructs a Decision from it, it
# only marks a persisted exchange whose raw reply is the payload that matters.
INVALID_DECISION_KIND = "invalid_decision"


# Ledger spelling of the parked wait-state's diagnostic write. Unlike every
# other recorded attempt result, it does NOT settle the attempt: the persona
# is still needed, because its authorization window IS the wait. Reconcilers
# that destroy "finished" attempts must therefore read this one as live.
PARKED_ATTEMPT_RESULT_STATUS = "PARKED_AWAITING_AUTHORIZATION"


class WaitMode(StrEnum):
    ALL = "all"
    ANY = "any"


class LlmCallKind(StrEnum):
    ORCHESTRATOR = "orchestrator"
    SUBAGENT = "subagent"
    # The judge that grades a bot agent's answer before it is accepted. Kept
    # distinct so its cost is attributable apart from the work it grades, and
    # so a model may be chosen for judging independently of both.
    EVAL = "eval"


class WorkerOutcomeKind(StrEnum):
    COMPLETE = "complete"
    RESCHEDULE = "reschedule"
    RETRY = "retry"
    FAIL = "fail"


class DispatchStatus(StrEnum):
    READY = "READY"
    LEASED = "LEASED"
    DONE = "DONE"
    FAILED = "FAILED"


class FinishReason(StrEnum):
    STOP = "stop"
    LENGTH = "length"
    CONTENT_FILTER = "content_filter"
    ERROR = "error"


class StreamEventKind(StrEnum):
    AGENT_SPAWN = "agent_spawn"
    AGENT_STATE = "agent_state"
    ROUND = "round"
    TERMINAL = "terminal"

class ProviderKind(StrEnum):
    """Which serving substrate backs the run (wire + ac_agent_swarm_run.provider)."""

    DEFAULT = "default"
    STUB = "stub"
    AVENET = "avernet"

    @classmethod
    def coerce(cls, value: str | None) -> "ProviderKind":
        """Boundary coercion for wire/row strings, failing safe to DEFAULT."""
        try:
            return cls(value or "")
        except ValueError:
            return cls.DEFAULT

#: The single source of truth for the agentswarm submit wire caps.
#: RunOptionsDTO imports these for its Field bounds and RunOptions.resolved_*
#: re-clamps stale metadata with the same values — one definition, so the
#: two layers can never drift apart again (the 64-vs-256 class of bug).
WIRE_MAX_TURNS_CAP = 2048
WIRE_MAX_TOTAL_AGENTS_CAP = 512
#: Output tokens for one swarm LLM reply — the largest cap the providers in use
#: accept, so a run can widen its reply budget without a redeploy.
WIRE_MAX_TOKENS_CAP = 131072
WIRE_MAX_WIDTH_CAP = 16
WIRE_BOT_CHAT_TIMEOUT_CAP = 3600.0
#: An eval retry revises an answer rather than producing one, so its own
#: deadline may be shorter; it still cannot claim a whole slice.
WIRE_ANSWER_JUDGE_RETRY_TIMEOUT_CAP = 3600.0
#: A ceiling on retries, not an expectation: with the default attempt budget
#: the deadline normally binds first. It exists so a deployment that widens
#: the budget still cannot loop unbounded.
WIRE_ANSWER_JUDGE_MAX_RETRIES_CAP = 64

#: How many characters a spawned agent's name may occupy.
#:
#: A spawn is named ``{catalog_name}_{agent_id[:12]}``
#: (``runtime/handler/impl.py``), so it costs 13 characters beyond the catalog
#: name, and ``ac_agent_swarm_agent.name`` is ``varchar(128)``. A catalog name
#: longer than ``128 - 13 = 115`` therefore dies at INSERT with a raw MySQL
#: "Data too long" error — after the run row exists, so the operator sees a
#: failed run instead of a refusal. Submit validates against this so the limit
#: is stated up front.
SPAWN_NAME_MAX_CHARS = 128
#: ``_`` + the 12-hex-character agent id appended to every spawn name.
SPAWN_NAME_SUFFIX_CHARS = 13
#: The longest catalog name that can still spawn: the column minus the suffix.
MAX_CATALOG_NAME_CHARS = SPAWN_NAME_MAX_CHARS - SPAWN_NAME_SUFFIX_CHARS


#: What one subagent's terminal failure does to the run that spawned it.
#:
#: ``continue`` — the dead ref is dropped from the wait, the failure is
#: surfaced to the orchestrator, and the run proceeds with the results it has.
#: The default: one lost item must not discard the others, and the
#: orchestrator can re-spawn the objective whose dedup entry was retired.
#: ``fail_run`` — an awaited ref whose agent can never produce a result fails
#: the whole run, which is what a caller wants when the output is meaningless
#: unless every part of it is present.
AGENT_FAILURE_FAIL_RUN = "fail_run"
AGENT_FAILURE_CONTINUE = "continue"
AGENT_FAILURE_POLICIES = (AGENT_FAILURE_FAIL_RUN, AGENT_FAILURE_CONTINUE)


def normalize_agent_failure_policy(value: object) -> str | None:
    """Canonical policy name, or None when ``value`` names no policy.

    Shared by the metadata reader, the deployment-config reader and submit
    validation so one spelling is accepted everywhere and a typo can never
    change a run's tolerance silently.
    """
    if value is None:
        return None
    text = str(value).strip().lower()
    return text if text in AGENT_FAILURE_POLICIES else None


def _raw_text(value: object) -> str | None:
    """Text as stored, blank becoming None; no canonicalisation.

    Keeps "absent" and "unrecognised" distinguishable — they resolve to
    opposite policies.
    """
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _as_bool(value: object) -> bool | None:
    """Read a boolean from run metadata, which stores everything as text.

    Absent stays None so the resolver can fall back to the deployment value;
    an unrecognised value is also None rather than a silent False, since
    "could not read" and "turned off" must not be the same answer.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return None


@dataclass(frozen=True)
class RunOptions:
    """Per-run operational parameters — the run's own execution contract.

    Every field is a client-visible request parameter; None falls to
    the deployment config. Lives here (domain models) so guards, handler,
    orchestrator, and pool can import it without service-layer coupling."""

    model_name: str | None = None
    slice_max_seconds: float | None = None
    per_attempt_timeout_seconds: float | None = None
    setup_timeout_seconds: float | None = None
    bot_chat_timeout_seconds: float | None = None
    answer_judge_enabled: bool | None = None
    answer_judge_retry_timeout_seconds: float | None = None
    answer_judge_max_retries: int | None = None
    max_turns: int | None = None
    max_total_agents: int | None = None
    max_tokens: int | None = None
    max_width: int | None = None
    max_attempts: int | None = None
    agent_failure_policy: str | None = None

    @classmethod
    def from_dto(cls, dto) -> "RunOptions":
        if dto is None:
            return cls()
        return cls(
            model_name=dto.model_name,
            slice_max_seconds=dto.slice_max_seconds,
            per_attempt_timeout_seconds=dto.per_attempt_timeout_seconds,
            setup_timeout_seconds=dto.setup_timeout_seconds,
            bot_chat_timeout_seconds=getattr(dto, "bot_chat_timeout_seconds", None),
            answer_judge_enabled=getattr(dto, "answer_judge_enabled", None),
            answer_judge_retry_timeout_seconds=getattr(
                dto, "answer_judge_retry_timeout_seconds", None),
            answer_judge_max_retries=getattr(dto, "answer_judge_max_retries", None),
            max_turns=dto.max_turns,
            max_total_agents=dto.max_total_agents,
            max_tokens=getattr(dto, "max_tokens", None),
            max_width=dto.max_width,
            max_attempts=getattr(dto, "max_attempts", None),
            agent_failure_policy=getattr(dto, "agent_failure_policy", None),
        )

    @classmethod
    def from_metadata(cls, md) -> "RunOptions":
        # Accept either a RequestMetadata object (attribute ``extend``) or the
        # raw decoded dict read back from the run row — the repository hands
        # over whatever it loaded, and both shapes carry the same keys.
        if isinstance(md, dict):
            ext = md.get("extend") or {}
        else:
            ext = (getattr(md, "extend", None) or {}) if md else {}
        ext = ext if isinstance(ext, dict) else {}
        prefix = "agentswarm.options"

        def val(key, cast):
            raw = ext.get(f"{prefix}.{key}")
            return cast(raw) if raw is not None else None

        return cls(
            model_name=ext.get(f"{prefix}.model_name"),
            slice_max_seconds=val("slice_max_seconds", float),
            per_attempt_timeout_seconds=val("per_attempt_timeout_seconds", float),
            setup_timeout_seconds=val("setup_timeout_seconds", float),
            bot_chat_timeout_seconds=val("bot_chat_timeout_seconds", float),
            answer_judge_enabled=val("answer_judge_enabled", _as_bool),
            answer_judge_retry_timeout_seconds=val(
                "answer_judge_retry_timeout_seconds", float),
            answer_judge_max_retries=val("answer_judge_max_retries", int),
            max_turns=val("max_turns", int),
            max_total_agents=val("max_total_agents", int),
            max_tokens=val("max_tokens", int),
            max_width=val("max_width", int),
            max_attempts=val("max_attempts", int),
            # Raw, not normalised: an unrecognised stored value must stay
            # visible so the resolver can reject it instead of reading it as
            # "no policy named".
            agent_failure_policy=_raw_text(
                ext.get(f"{prefix}.agent_failure_policy")),
        )

    def to_metadata(self, md) -> None:
        for key, v in {
            "model_name": self.model_name,
            "slice_max_seconds": self.slice_max_seconds,
            "per_attempt_timeout_seconds": self.per_attempt_timeout_seconds,
            "setup_timeout_seconds": self.setup_timeout_seconds,
            "bot_chat_timeout_seconds": self.bot_chat_timeout_seconds,
            "answer_judge_enabled": self.answer_judge_enabled,
            "answer_judge_retry_timeout_seconds": self.answer_judge_retry_timeout_seconds,
            "answer_judge_max_retries": self.answer_judge_max_retries,
            "max_turns": self.max_turns,
            "max_total_agents": self.max_total_agents,
            "max_tokens": self.max_tokens,
            "max_width": self.max_width,
            "max_attempts": self.max_attempts,
            "agent_failure_policy": self.agent_failure_policy,
        }.items():
            if v is not None:
                md.extend[f"agentswarm.options.{key}"] = str(v)

    def resolved_setup_timeout(self, config_value: float,
                               ceiling: float) -> float:
        """Effective provisioning budget (spawn + authorization + READY).

        The deployment's ``orchestration.setup_timeout`` is the fallback;
        an explicitly requested value wins up to ``ceiling`` — the slice
        room the deployment configuration leaves (``slice_max_seconds``
        minus ``per_attempt_timeout``), so a caller can lengthen slow-env
        provisioning from the request alone (no redeploy) but can never
        push one agent's setup past what a single slice can hold."""
        if self.setup_timeout_seconds is None:
            return float(config_value)
        return max(1.0, min(float(self.setup_timeout_seconds), float(ceiling)))

    def resolved_per_attempt_timeout(self, config_value: float) -> float:
        """Effective one-attempt task budget: tighten-only. The deployment's
        ``orchestration.per_attempt_timeout`` is both fallback and cap — a
        per-run value can never outgrow the slice room its setup budget
        already occupies."""
        if self.per_attempt_timeout_seconds is None:
            return float(config_value)
        return max(1.0, min(float(self.per_attempt_timeout_seconds),
                           float(config_value)))

    def resolved_slice_max(self, config_value: float) -> float:
        """Effective slice budget: tighten-only. The deployment's
        ``orchestration.slice_max_seconds`` stays the ceiling so one run
        cannot stretch the scheduling quantum past fleet norms."""
        if self.slice_max_seconds is None:
            return float(config_value)
        return max(1.0, min(float(self.slice_max_seconds), float(config_value)))

    # The caps live at module level (WIRE_MAX_* below): annotated
    # class attributes would become dataclass fields.

    def resolved_max_turns(self, config_value: int) -> int:
        """Effective orchestrator turn budget: the request replaces the
        deployment default (clamped). Wait/deferred decisions stay free,
        so a widened budget only matters when real decisions actually
        churn — e.g. spawns blocked behind human-authorization parks."""
        if self.max_turns is None:
            return int(config_value)
        return max(1, min(int(self.max_turns), WIRE_MAX_TURNS_CAP))

    def resolved_max_total_agents(self, config_value: int) -> int:
        """Effective spawn ceiling: the request replaces the deployment
        default (clamped)."""
        if self.max_total_agents is None:
            return int(config_value)
        return max(1, min(int(self.max_total_agents),
                           WIRE_MAX_TOTAL_AGENTS_CAP))

    def resolved_max_tokens(self, config_value: int) -> int:
        """Effective reply budget: the request replaces the deployment
        default (clamped to the wire cap)."""
        if self.max_tokens is None:
            return int(config_value)
        return max(1, min(int(self.max_tokens), WIRE_MAX_TOKENS_CAP))

    def resolved_bot_chat_timeout(self, config_value: float) -> float:
        """Effective engine-chat deadline: the request replaces the
        deployment default within the wire cap. The runtime per-attempt
        wait_for caps any remaining overflow — a run may give its chats
        more room than the pod default, bounded only by slice math."""
        if self.bot_chat_timeout_seconds is None:
            return float(config_value)
        return max(1.0, min(float(self.bot_chat_timeout_seconds),
                            WIRE_BOT_CHAT_TIMEOUT_CAP))

    def resolved_answer_judge_enabled(self, config_value: bool) -> bool:
        """Whether this run grades its bot answers at all.

        The judge is on by default: the change that introduced it made grading
        part of what a bot run does. A caller that does not want the extra model
        call, or is running an eval that judges the output itself, turns it off;
        the answer is then accepted as-is after one leg. ``max_retries`` is
        meaningless while this is False and is ignored, not rejected, so a
        caller can toggle the flag without clearing the other options.
        """
        if self.answer_judge_enabled is None:
            return bool(config_value)
        return bool(self.answer_judge_enabled)

    def resolved_answer_judge_retry_timeout(self, config_value: float) -> float:
        """Effective deadline for one eval retry leg.

        A retry revises an answer it has already produced, so it needs less
        time than a first attempt; the deployment default reflects that. A
        request may override it, within the wire cap. The attempt's own
        budget still bounds the whole loop, so this only decides how long one
        retry leg may take before the deadline check stops it."""
        if self.answer_judge_retry_timeout_seconds is None:
            return float(config_value)
        return max(1.0, min(float(self.answer_judge_retry_timeout_seconds),
                            WIRE_ANSWER_JUDGE_RETRY_TIMEOUT_CAP))

    def resolved_answer_judge_max_retries(self, config_value: int) -> int:
        """Effective retry ceiling: the request replaces the deployment
        default within the wire cap. Zero is meaningful — it disables the
        retry — so this floors at 0, unlike the turn/agent budgets which
        must stay at least 1."""
        if self.answer_judge_max_retries is None:
            return int(config_value)
        return max(0, min(int(self.answer_judge_max_retries),
                          WIRE_ANSWER_JUDGE_MAX_RETRIES_CAP))

    def resolved_agent_failure_policy(self, config_value: str) -> str:
        """What a subagent's terminal failure does to this run.

        No request value falls to the deployment's. A request value this build
        does not recognise gets ``fail_run``, never the deployment default:
        a typo must not buy tolerance.
        """
        if self.agent_failure_policy is not None:
            policy = normalize_agent_failure_policy(self.agent_failure_policy)
            return policy if policy is not None else AGENT_FAILURE_FAIL_RUN
        return (normalize_agent_failure_policy(config_value)
                or AGENT_FAILURE_FAIL_RUN)

    def continues_on_agent_failure(self, config_value: str) -> bool:
        """Predicate form of :meth:`resolved_agent_failure_policy`."""
        return (self.resolved_agent_failure_policy(config_value)
                == AGENT_FAILURE_CONTINUE)
