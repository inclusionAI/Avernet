from __future__ import annotations

from dataclasses import dataclass, field

from agentclaw.community.core.agentswarm.domain.models.enums import (
    AGENT_FAILURE_CONTINUE,
    AGENT_FAILURE_FAIL_RUN,
    normalize_agent_failure_policy,
)

#: Default output budget for one swarm LLM reply. The reply is the whole
#: decision (analysis + JSON), so 4096 truncated it; deployments can override
#: through the yaml ``llm.max_tokens`` knob, runs through the submit options.
DEFAULT_LLM_MAX_TOKENS = 32768
#: Default call timeout for one swarm LLM reply, in seconds; 32K at the
#: measured 55-120 tok/s needs 270-600 s, so the budget stops a turn.
DEFAULT_LLM_TIMEOUT_SECONDS = 600.0
#: Default slices one worker executes concurrently, and the worker's fallback.
DEFAULT_WORKER_CONCURRENCY = 32


# ── yaml-block parsing (the `agentswarm` user_config block) ─────────────
#
# Defensive parsing in the BotCreateWithManifestConfig.from_block tradition:
# a missing key, an unreadable value and a below-minimum one all take the
# default rather than breaking boot — a half-misconfigured knob downgrades
# to its tested default, it never wedges the worker. Budget/cadence knobs
# (poll/lease/slice/timeout/sweep/grace, pending capacity) carry strict
# minimums: a zero poll interval is a hot loop, a zero slice/timeout/sweep
# budget or pending capacity wedges the worker. ``open_seconds`` alone
# still accepts 0 — an immediate-retry breaker is a valid setting, pinned
# at the runtime level by the drain-breaker tests. The bare-default
# contract matters as much: an absent block parses to exactly what
# ``AgentSwarmConfig()`` constructs, so profiles that ship no block keep
# their current behavior (missing LLM stays fail-clear at submit, /tmp
# artifact root, every limit at its default).


def _as_int(block: dict, key: str, default: int, minimum: int = 0,
            exclusive: bool = False) -> int:
    try:
        value = int(block.get(key, default))
    except (TypeError, ValueError):
        return default
    if exclusive and value <= minimum:
        return default
    return value if value >= minimum else default


def _as_float(block: dict, key: str, default: float, minimum: float = 0.0,
              exclusive: bool = False) -> float:
    try:
        value = float(block.get(key, default))
    except (TypeError, ValueError):
        return default
    if exclusive and value <= minimum:
        return default
    return value if value >= minimum else default


def _as_bool(block: dict, key: str, default: bool) -> bool:
    value = block.get(key, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return default


def _as_str(block: dict, key: str, default: str = "") -> str:
    value = block.get(key, default)
    return value if isinstance(value, str) else default


def _as_policy(block: dict, key: str, default: str) -> str:
    """Read a closed-set policy name.

    Absent keeps ``default``. Present but unrecognised falls to ``fail_run``,
    not to the default: a typo must never be what widens tolerance.
    """
    raw = block.get(key)
    if raw is None:
        return default
    return normalize_agent_failure_policy(raw) or AGENT_FAILURE_FAIL_RUN


def _as_path(block: dict, key: str, default: str) -> str:
    value = block.get(key, default)
    return value if isinstance(value, str) and value.strip() else default


@dataclass(frozen=True)
class LlmConfig:
    base_url: str = ""
    api_key: str = ""
    default_model: str = ""
    orchestrator_model: str | None = None
    timeout_seconds: float = DEFAULT_LLM_TIMEOUT_SECONDS
    max_tokens: int = DEFAULT_LLM_MAX_TOKENS
    max_retries: int = 3


    @classmethod
    def from_block(cls, block: dict) -> "LlmConfig | None":
        """Parse the ``llm`` yaml block — the SAME block the harness reads.

        ``base_url`` and ``secret_name`` come from the existing llm yaml
        configuration; ``api_key`` carries the secret_name (DI resolves via
        SecretResolver). ``model`` and ``timeout_ms`` read the block's
        per-deployment knobs. None gravitates to the fail-clear 400.
        """
        block = block or {}
        base_url = _as_str(block, "base_url").strip()
        model = _as_str(block, "model").strip() or "glm-5.2"
        if not base_url or not model:
            return None
        secret_name = _as_str(block, "secret_name").strip()
        return cls(
            base_url=base_url,
            api_key=secret_name,
            default_model=model,
            orchestrator_model=_as_str(block, "orchestrator_model").strip() or None,
            timeout_seconds=_as_float(block, "timeout_ms", cls().timeout_seconds * 1000.0, exclusive=True) / 1000.0,
            max_tokens=_as_int(block, "max_tokens", cls().max_tokens, minimum=1),
            max_retries=_as_int(block, "max_retries", cls().max_retries, minimum=0),
        )


@dataclass(frozen=True)
class AgentSwarmOrchestrationConfig:
    max_turns: int = 2048
    max_total_agents: int = 512
    max_width: int = 16
    max_depth: int = 5
    repair_max: int = 2
    agent_max_attempts: int = 3
    per_attempt_timeout: float = 1800.0
    setup_timeout: float = 900.0
    orchestrator_turn_interval: float = 1.0
    slice_max_seconds: float = 3600.0
    slice_interval: float = 1.0
    respawn_max: int = 3
    reclaim_max: int = 5
    lease_seconds: int = 60
    poll_interval: float = 2.0
    poll_jitter: float = 0.5
    batch_size: int = 10
    # Dispatches this worker runs CONCURRENTLY. Each run now gets its own
    # runtime, so overlapping runs share no execution state; the bound just
    # stops one poll tick from opening unbounded work on a single pod. Each
    # concurrent run can fan out to ``max_width`` agents; the platform pools
    # size for one wave and let a deeper burst queue for seconds.
    worker_concurrency: int = DEFAULT_WORKER_CONCURRENCY
    wall_clock_seconds: float = 86400.0
    no_progress_threshold: int = 3
    # A turn whose repair budget is spent is a transient orchestrator
    # failure, not a verdict on the run: the PRE failures were three
    # consecutive unparseable replies from the provider, and the run's
    # finished siblings died with it. Retry the TURN this many times with
    # exponential backoff before letting NO_DECISION terminate.
    no_decision_retry_max: int = 2
    no_decision_retry_backoff: float = 5.0
    # Simulator-only fault injection: artificial delay inside each
    # subagent's setup() — llm and bot kind alike — defaulting to zero
    # everywhere that does not configure it (prod/pre never set the key).
    subagent_setup_delay_seconds: float = 0.0
    # One model-written summary per shortened result, at most a few per turn.
    result_summary_enabled: bool = True
    # Rollout gate for the spawn ``key``: an image that predates the field
    # builds ``TaskEnvelope(**raw)`` and would raise on a stored ``key``, so
    # keys are only asked for, deduped on and persisted once every pod (and the
    # rollback baseline) can read them. Off = the pre-key behaviour.
    spawn_keys_enabled: bool = False

    @classmethod
    def from_block(cls, block: dict) -> "AgentSwarmOrchestrationConfig":
        d = cls()
        block = block or {}
        cfg = cls(
            max_turns=_as_int(block, "max_turns", d.max_turns, minimum=1),
            max_total_agents=_as_int(block, "max_total_agents", d.max_total_agents, minimum=1),
            max_width=_as_int(block, "max_width", d.max_width, minimum=1),
            max_depth=_as_int(block, "max_depth", d.max_depth, minimum=1),
            repair_max=_as_int(block, "repair_max", d.repair_max, minimum=0),
            agent_max_attempts=_as_int(block, "agent_max_attempts", d.agent_max_attempts, minimum=1),
            per_attempt_timeout=_as_float(block, "per_attempt_timeout", d.per_attempt_timeout),
            setup_timeout=_as_float(block, "setup_timeout", d.setup_timeout),
            orchestrator_turn_interval=_as_float(block, "orchestrator_turn_interval", d.orchestrator_turn_interval),
            slice_max_seconds=_as_float(block, "slice_max_seconds", d.slice_max_seconds, exclusive=True),
            slice_interval=_as_float(block, "slice_interval", d.slice_interval, exclusive=True),
            respawn_max=_as_int(block, "respawn_max", d.respawn_max, minimum=0),
            reclaim_max=_as_int(block, "reclaim_max", d.reclaim_max, minimum=0),
            lease_seconds=_as_int(block, "lease_seconds", d.lease_seconds, minimum=1),
            poll_interval=_as_float(block, "poll_interval", d.poll_interval, exclusive=True),
            poll_jitter=_as_float(block, "poll_jitter", d.poll_jitter),
            batch_size=_as_int(block, "batch_size", d.batch_size, minimum=1),
            worker_concurrency=_as_int(
                block, "worker_concurrency", d.worker_concurrency, minimum=1),
            # Termination knobs (the TerminationEvaluator's budget): zero
            # wedges every run — an instant WALL_CLOCK / NO_PROGRESS at the
            # first evaluate — so both downgrade like other budget knobs.
            wall_clock_seconds=_as_float(
                block, "wall_clock_seconds", d.wall_clock_seconds, exclusive=True),
            no_progress_threshold=_as_int(
                block, "no_progress_threshold", d.no_progress_threshold, minimum=1),
            no_decision_retry_max=_as_int(
                block, "no_decision_retry_max", d.no_decision_retry_max, minimum=0),
            no_decision_retry_backoff=_as_float(
                block, "no_decision_retry_backoff", d.no_decision_retry_backoff),
            subagent_setup_delay_seconds=_as_float(
                block, "subagent_setup_delay_seconds", d.subagent_setup_delay_seconds),
            result_summary_enabled=_as_bool(
                block, "result_summary_enabled", d.result_summary_enabled),
            spawn_keys_enabled=_as_bool(
                block, "spawn_keys_enabled", d.spawn_keys_enabled),
        )
        # A single attempt is setup() then run_task(); if their budgets do
        # not fit inside one slice, the slice cancels the attempt mid-phase,
        # no completion is produced, and the agent wedges non-terminal
        # forever. Fail clear at config load rather than wedge at runtime.
        if (cfg.setup_timeout + cfg.per_attempt_timeout) > cfg.slice_max_seconds:
            raise ValueError(
                "orchestration.setup_timeout + per_attempt_timeout "
                f"({cfg.setup_timeout} + {cfg.per_attempt_timeout} = "
                f"{cfg.setup_timeout + cfg.per_attempt_timeout}s) exceeds "
                f"slice_max_seconds ({cfg.slice_max_seconds}s): an attempt "
                "cannot finish inside a slice and every agent would wedge."
            )
        # The worker renews a held lease every lease_seconds/3 on a dedicated
        # wall-clock thread (starvation-proof), so the lease need not outlast
        # a whole slice. Very small leases still leave no room for a single
        # renewal round-trip plus jitter, and a lapsed lease hands the dispatch to
        # a peer's reclaim — fail clear at config load.
        if cfg.lease_seconds < 30:
            raise ValueError(
                f"orchestration.lease_seconds ({cfg.lease_seconds}) too low; "
                "the heartbeat renews every lease/3 and a lost lease reclaims "
                "the dispatch — use >= 30"
            )
        return cfg


@dataclass(frozen=True)
class AgentSwarmTenantLimits:
    max_concurrent_runs: int = 256
    """Concurrent runs allowed for one tenant.

    Raised from 8 to 256 because 8 was below the size of a single realistic
    roster deployment: one team's agent fleet saturates it, and the tenant
    then starves itself. Per-caller fairness is the user cap below. Above the
    global cap on purpose: that one is the fleet ceiling, this one bounds a
    single tenant once the fleet grows.
    """

    max_concurrent_runs_per_user: int = 32
    """Concurrent runs allowed for one caller (``owner_id``) within the tenant.

    The tenant cap alone let one caller take every slot, leaving colleague
    submits queued behind an individual's fan-out. This bound is scoped to
    the authenticated submitter, which the tenant cap does not distinguish.
    One ``worker_concurrency`` (32) lets a caller fill a single pod's slices.
    """

    @classmethod
    def from_block(cls, block: dict) -> "AgentSwarmTenantLimits":
        d = cls()
        block = block or {}
        return cls(
            max_concurrent_runs=_as_int(block, "max_concurrent_runs", d.max_concurrent_runs, minimum=1),
            max_concurrent_runs_per_user=_as_int(
                block, "max_concurrent_runs_per_user",
                d.max_concurrent_runs_per_user, minimum=1),
        )


@dataclass(frozen=True)
class AgentSwarmAdmissionConfig:
    """Fleet-wide admission: 128 runs is four pods of 32 slices."""

    max_global_concurrent_runs: int = 128
    max_pending_dispatches: int = 500

    @classmethod
    def from_block(cls, block: dict) -> "AgentSwarmAdmissionConfig":
        d = cls()
        block = block or {}
        return cls(
            max_global_concurrent_runs=_as_int(block, "max_global_concurrent_runs", d.max_global_concurrent_runs, minimum=1),
            max_pending_dispatches=_as_int(block, "max_pending_dispatches", d.max_pending_dispatches, minimum=1),
        )


@dataclass(frozen=True)
class AgentSwarmDrainConfig:
    grace_seconds: float = 30.0
    stop_claiming_signal: str = "SIGTERM"

    @classmethod
    def from_block(cls, block: dict) -> "AgentSwarmDrainConfig":
        d = cls()
        block = block or {}
        return cls(
            grace_seconds=_as_float(block, "grace_seconds", d.grace_seconds, exclusive=True),
            stop_claiming_signal=_as_str(block, "stop_claiming_signal", d.stop_claiming_signal),
        )


@dataclass(frozen=True)
class AgentSwarmUpstreamBreakerConfig:
    # How many consecutive upstream failures trip the breaker OPEN. The breaker
    # no longer sheds attempts (pool waits for it to close), so this is purely a
    # signal that the upstream is unhealthy — a wider run legitimately produces
    # more failures in flight, and 5 tripped on ordinary concurrency bursts.
    failure_threshold: int = 20
    open_seconds: float = 60.0

    @classmethod
    def from_block(cls, block: dict) -> "AgentSwarmUpstreamBreakerConfig":
        d = cls()
        block = block or {}
        return cls(
            failure_threshold=_as_int(block, "failure_threshold", d.failure_threshold, minimum=1),
            open_seconds=_as_float(block, "open_seconds", d.open_seconds),
        )


@dataclass(frozen=True)
class AgentSwarmMaintenanceConfig:
    """The ``agentswarm.maintenance`` block — worker-hosted maintenance loops.

    The orphan reaper (async-run-and-resume D-C) is the block's tenant: a
    jittered sweep at ``reaper_interval_seconds`` cadence that re-enqueues
    a fresh READY dispatch for queue-orphans and forces fenced TIMED_OUT on
    runs past their wall-clock deadline. ``enabled`` is the single-knob
    rollback — false stops the loop without touching the worker or the
    queue itself.
    """

    enabled: bool = True
    reaper_interval_seconds: float = 300.0

    @classmethod
    def from_block(cls, block: dict) -> "AgentSwarmMaintenanceConfig":
        d = cls()
        block = block or {}
        return cls(
            enabled=_as_bool(block, "enabled", d.enabled),
            reaper_interval_seconds=_as_float(
                block, "reaper_interval_seconds",
                d.reaper_interval_seconds, exclusive=True),
        )


@dataclass(frozen=True)
class AgentSwarmExecutorConfig:
    """The ``agentswarm.executor`` block — platform-bridge concurrency.

    ``max_platform_workers`` bounds the module-scoped thread pool that
    carries the sync ``BotPlatform`` legs (create/status/delete/chat) off
    the event loop (async-run-and-resume D-B): the pool caps how many
    platform calls one pod may have in flight, below and independently of
    ``max_width`` agent slots.
    """

    # Threads that carry every sync BotPlatform leg (create/status/delete/chat)
    # off the event loop.
    #
    # This is a POD-wide ceiling, not a per-run one: every run on the pod draws
    # from the same pool, and each leg holds its thread for the whole round trip
    # — seconds for status, minutes for create, up to bot_chat_timeout for a
    # chat. 512 covers every slice at the default max_width 16 (the full
    # ``worker_concurrency`` fan-out); a deeper overlap queues instead of
    # failing.
    #
    # Overshooting costs stack, not correctness: a thread parked on a socket
    # uses little CPU, and the pool only creates threads on demand up to this
    # bound. Undershooting now costs latency rather than results, because the
    # execution pool waits out an open upstream breaker instead of shedding the
    # attempt (see runtime/pool). Deployments with tight memory may lower this;
    # the failure mode is queueing, not data loss.
    max_platform_workers: int = 512
    # Threads for the SHORT platform legs (create / status / delete). These hold
    # a thread for seconds rather than minutes, so they get their own pool: a
    # saturated chat bridge must not starve bot creation.
    #
    # Sized for whole waves, not the pod-wide product: 64 carries four runs at
    # max_width 16 at once. A deeper burst (``worker_concurrency * max_width``
    # = 512 at defaults) queues a few waves of creations for seconds each,
    # which setup_timeout (900s) absorbs; the stall this pool exists to avoid
    # is creations stuck behind minute-long chat legs.
    max_platform_leg_workers: int = 64
    # The bot persona chat leg's own deadline (host adapter): one engine
    # chat round trip may occupy the whole per-attempt task budget on
    # long-running coding/review turns, so the default follows
    # orchestration.per_attempt_timeout (1800s) rather than the old 300s
    # slice cadence — setup(900) + chat(1800) still fits slice_max(3600).
    bot_chat_timeout_seconds: float = 1800.0
    # One eval retry revises an answer instead of producing one, so it gets a
    # shorter deadline than a first attempt. The attempt budget (1800s) still
    # bounds the whole loop: two 900s legs plus the judge call would leave no
    # headroom, while 600 + 600 leaves room for the judge and overhead.
    # Whether a bot run grades its answers at all. On by default: grading is
    # part of what a bot run does since the answer judge was added.
    answer_judge_enabled: bool = True
    answer_judge_retry_timeout_seconds: float = 600.0
    # Retries allowed after the judge rejects an answer. A ceiling rather than
    # an expectation — at the default attempt budget the deadline usually binds
    # first; it protects deployments that widen the budget.
    answer_judge_max_retries: int = 5
    # What one subagent's terminal failure does to the run it belongs to.
    #
    # ``continue`` (default): drop the dead ref from the wait, surface the
    # failure to the orchestrator, finish with the results already collected,
    # and let it re-spawn the objective if it wants to. Measured on the
    # simulator: with one item that cannot be answered inside the chat cap,
    # ``fail_run`` ended a run already holding two correct answers; ``continue``
    # finished the same body with every item answered.
    # ``fail_run``: an awaited agent that can never deliver fails the run —
    # what a caller wants when a partial answer is worthless.
    #
    # A typo is neither: both layers fall back to ``fail_run`` for an
    # unrecognised value (see ``_as_policy`` and
    # ``RunOptions.resolved_agent_failure_policy``).
    agent_failure_policy: str = AGENT_FAILURE_CONTINUE

    @classmethod
    def from_block(cls, block: dict) -> "AgentSwarmExecutorConfig":
        d = cls()
        block = block or {}
        return cls(
            max_platform_workers=_as_int(
                block, "max_platform_workers",
                d.max_platform_workers, minimum=1),
            max_platform_leg_workers=_as_int(
                block, "max_platform_leg_workers",
                d.max_platform_leg_workers, minimum=1),
            bot_chat_timeout_seconds=_as_float(
                block, "bot_chat_timeout_seconds",
                d.bot_chat_timeout_seconds),
            answer_judge_enabled=_as_bool(
                block, "answer_judge_enabled", d.answer_judge_enabled),
            answer_judge_retry_timeout_seconds=_as_float(
                block, "answer_judge_retry_timeout_seconds",
                d.answer_judge_retry_timeout_seconds),
            answer_judge_max_retries=_as_int(
                block, "answer_judge_max_retries", d.answer_judge_max_retries, minimum=0),
            agent_failure_policy=_as_policy(
                block, "agent_failure_policy", d.agent_failure_policy),
        )


@dataclass(frozen=True)
class AgentSwarmEgressConfig:
    allowed_hosts: tuple[str, ...] = ()
    require_https: bool = False

    @classmethod
    def from_block(cls, block: dict) -> "AgentSwarmEgressConfig":
        d = cls()
        block = block or {}
        hosts = block.get("allowed_hosts", list(d.allowed_hosts))
        allowed_hosts = tuple(h for h in hosts if isinstance(h, str) and h.strip()) if isinstance(hosts, (list, tuple)) else d.allowed_hosts
        return cls(
            allowed_hosts=allowed_hosts,
            require_https=_as_bool(block, "require_https", d.require_https),
        )


@dataclass(frozen=True)
class AgentSwarmRetentionConfig:
    artifact_ttl_days: int = 7
    sweep_interval_seconds: float = 3600.0

    @classmethod
    def from_block(cls, block: dict) -> "AgentSwarmRetentionConfig":
        d = cls()
        block = block or {}
        return cls(
            artifact_ttl_days=_as_int(block, "artifact_ttl_days", d.artifact_ttl_days, minimum=1),
            sweep_interval_seconds=_as_float(block, "sweep_interval_seconds", d.sweep_interval_seconds, exclusive=True),
        )


@dataclass(frozen=True)
class AgentSwarmChatBaasConfig:
    """The ``agentswarm.chat.baas_gateway`` block — platform chat channel.

    Only read when ``agentswarm.chat.transport`` names the BaaS channel; the
    engine channel needs none of it. ``resource_key_prefix`` is combined with
    the platform tenant into the key the platform authorizes against
    (``<prefix>_<tenant>``) — encoding the tenant into the key is what keeps
    ``baas_resource_key``'s single-column unique constraint satisfiable while
    the platform looks rows up by ``(resource_key, tenant)``.

    The chat deadline is deliberately NOT a key here: the deployment default
    is ``agentswarm.executor.bot_chat_timeout_seconds``, the same value the
    engine channel receives, so both channels agree on what "the deployment
    default" means. A per-run ``bot_chat_timeout_seconds`` overrides either.
    """

    resource_key_prefix: str = "agent_swarm"
    issuer: str = "backend"
    audience: str = "baas"
    key_id: str = "bare"

    @classmethod
    def from_block(cls, block: dict) -> "AgentSwarmChatBaasConfig":
        d = cls()
        block = block or {}
        return cls(
            resource_key_prefix=_as_str(
                block, "resource_key_prefix", d.resource_key_prefix),
            issuer=_as_str(block, "issuer", d.issuer),
            audience=_as_str(block, "audience", d.audience),
            key_id=_as_str(block, "key_id", d.key_id),
        )


@dataclass(frozen=True)
class AgentSwarmChatConfig:
    """The ``agentswarm.chat`` block — which chat transport the pod uses.

    ``transport`` is ``engine_ws`` (default) or ``baas_gateway``. The default
    is the pre-existing engine leg, so a profile that ships this block with no
    value keeps today's behaviour and an unconfigured deployment cannot
    silently switch channels.
    """

    transport: str = "engine_ws"
    baas_gateway: AgentSwarmChatBaasConfig = field(
        default_factory=AgentSwarmChatBaasConfig
    )

    @classmethod
    def from_block(cls, block: dict) -> "AgentSwarmChatConfig":
        d = cls()
        block = block or {}
        transport = _as_str(block, "transport", d.transport).strip().lower()
        if transport not in ("engine_ws", "baas_gateway"):
            raise ValueError(
                f"agentswarm.chat.transport must be 'engine_ws' or "
                f"'baas_gateway', got {transport!r}"
            )
        return cls(
            transport=transport,
            baas_gateway=AgentSwarmChatBaasConfig.from_block(
                block.get("baas_gateway")),
        )


@dataclass(frozen=True)
class AgentSwarmConfig:
    llm: LlmConfig | None = None
    orchestration: AgentSwarmOrchestrationConfig = field(
        default_factory=AgentSwarmOrchestrationConfig
    )
    tenant_limits: AgentSwarmTenantLimits = field(
        default_factory=AgentSwarmTenantLimits
    )
    admission: AgentSwarmAdmissionConfig = field(
        default_factory=AgentSwarmAdmissionConfig
    )
    drain: AgentSwarmDrainConfig = field(
        default_factory=AgentSwarmDrainConfig
    )
    upstream_breaker: AgentSwarmUpstreamBreakerConfig = field(
        default_factory=AgentSwarmUpstreamBreakerConfig
    )
    maintenance: AgentSwarmMaintenanceConfig = field(
        default_factory=AgentSwarmMaintenanceConfig
    )
    executor: AgentSwarmExecutorConfig = field(
        default_factory=AgentSwarmExecutorConfig
    )
    retention: AgentSwarmRetentionConfig = field(
        default_factory=AgentSwarmRetentionConfig
    )
    egress: AgentSwarmEgressConfig = field(
        default_factory=AgentSwarmEgressConfig
    )
    chat: AgentSwarmChatConfig = field(
        default_factory=AgentSwarmChatConfig
    )
    artifact_store_root: str = "/tmp/agentswarm/artifacts"
    artifact_inline_threshold: int = 16384
    message_retention_tail: int = 50
    enabled: bool = True

    @classmethod
    def from_block(cls, block: dict) -> "AgentSwarmConfig":
        """Parse the ``agentswarm`` user_config block.

        An absent or empty block parses to exactly what ``AgentSwarmConfig()``
        constructs, so a profile that ships no block keeps the bare-defaults
        contract (missing LLM = fail-clear at submit). Env-expanded blanks
        land the same way: placeholders like ``${AGENTSWARM_LLM_BASE_URL:-}``
        that come up empty leave the LLM unconfigured.
        """
        block = block or {}
        return cls(
            llm=LlmConfig.from_block(block.get("llm")),
            orchestration=AgentSwarmOrchestrationConfig.from_block(
                block.get("orchestration")),
            tenant_limits=AgentSwarmTenantLimits.from_block(
                block.get("tenant_limits")),
            admission=AgentSwarmAdmissionConfig.from_block(
                block.get("admission")),
            drain=AgentSwarmDrainConfig.from_block(block.get("drain")),
            upstream_breaker=AgentSwarmUpstreamBreakerConfig.from_block(
                block.get("upstream_breaker")),
            maintenance=AgentSwarmMaintenanceConfig.from_block(
                block.get("maintenance")),
            executor=AgentSwarmExecutorConfig.from_block(
                block.get("executor")),
            retention=AgentSwarmRetentionConfig.from_block(
                block.get("retention")),
            egress=AgentSwarmEgressConfig.from_block(block.get("egress")),
            chat=AgentSwarmChatConfig.from_block(block.get("chat")),
            artifact_store_root=_as_path(
                block, "artifact_store_root", cls().artifact_store_root),
            artifact_inline_threshold=_as_int(
                block, "artifact_inline_threshold",
                cls().artifact_inline_threshold, minimum=1),
            message_retention_tail=_as_int(
                block, "message_retention_tail",
                cls().message_retention_tail, minimum=0),
            enabled=_as_bool(block, "agentswarm_enabled", True),
        )

