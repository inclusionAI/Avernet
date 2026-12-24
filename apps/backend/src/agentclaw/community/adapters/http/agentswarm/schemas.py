from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentclaw.community.core.agentswarm.domain.models import (
    WIRE_BOT_CHAT_TIMEOUT_CAP, WIRE_ANSWER_JUDGE_RETRY_TIMEOUT_CAP,
    WIRE_ANSWER_JUDGE_MAX_RETRIES_CAP, WIRE_MAX_TOTAL_AGENTS_CAP,
    WIRE_MAX_TOKENS_CAP, WIRE_MAX_TURNS_CAP, WIRE_MAX_WIDTH_CAP, AgentKind,
    ProviderKind,
)


class AgentSpecDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(max_length=128)
    role: str = Field(max_length=20000)
    instructions: str = Field(default="", max_length=20000)
    # Required, not defaulted — same reason as CreateDefinitionDTO.kind: the
    # kind decides whether the agent answers in-process or provisions a
    # persona. The interface creates bot agents only (``llm`` is test-only and
    # has no entry point), so a silent default was the wrong one to fall back
    # to: an omitted kind produced an llm agent that looked like a bot request.
    kind: AgentKind
    model: str | None = None
    engine: str | None = None
    bot_type: str | None = None
    identity_file: str | None = None
    metadata: dict[
        Annotated[str, Field(max_length=200)],
        Annotated[str, Field(max_length=2000)],
    ] = Field(default_factory=dict, max_length=32)
    config_manifest: str = Field(
        default="", max_length=200_000,
        description=(
            "Full five-category bot_config_manifest YAML document for "
            "this agent (mcp/resources/skills/cli_tools/identity + "
            "sources + script), exactly as POST /openapi/v1/bots/"
            "with-manifest accepts it. When present, the swarm "
            "provisions the agent's bot from this document verbatim; "
            "the platform's preflight validates its grammar."
        ),
    )


class RunOptionsDTO(BaseModel):
    """Per-request operational overrides — values absent from the request
    fall back to the deployment's `agentswarm.orchestration.*` config.

    Keys mirror the yaml config keys so operators think in one
    vocabulary. Honored at runtime, clamped to deployment authority:
    model_name (provider default when unset), max_width and
    max_attempts (tighten-only), per_attempt_timeout_seconds and
    slice_max_seconds (tighten-only), and setup_timeout_seconds —
    which may raise up to the deployment's slice room
    (slice_max_seconds minus per_attempt_timeout), so slow-env
    provisioning can be re-budgeted from the request alone.
    bot_chat_timeout_seconds and the bot_chat/per-attempt pairing
    follow the same slice math: the request may re-budget one engine
    chat round trip up to 3600s, with the per-attempt wait_for as the
    runtime cap.
    max_turns and max_total_agents are the run's own budgets: a
    request value replaces the deployment default, bounded by the
    wire caps below (a run may widen its turn budget for slow
    human-in-the-loop authorizations, or tighten its spawn ceiling).
    agent_failure_policy chooses what a subagent's terminal failure does to
    the run — continue with the results already collected (default) or fail
    the run. An unrecognised value is refused at the wire by the literal
    below and resolves to fail_run anywhere else, so a typo never widens a
    run's tolerance."""

    model_config = ConfigDict(extra="forbid")

    model_name: str | None = Field(
        default=None, max_length=128,
        description="Model for agents that don't specify their own.")
    slice_max_seconds: float | None = Field(
        default=None, gt=0, le=3600,
        description="Orchestrator deadline per slice (seconds).")
    per_attempt_timeout_seconds: float | None = Field(
        default=None, gt=0, le=1800,
        description="Upper bound for one attempt task (seconds).")
    bot_chat_timeout_seconds: float | None = Field(
        default=None, gt=0, le=WIRE_BOT_CHAT_TIMEOUT_CAP,
        description="Upper bound for one engine chat round trip (seconds). "
        "Replaces the deployment's executor.bot_chat_timeout_seconds "
        "(default 1800) within this cap, so long-running turns can be "
        "given more room without a redeploy; the per-attempt timeout "
        "still bounds the whole leg.")
    setup_timeout_seconds: float | None = Field(
        default=None, gt=0, le=1800,
        description="Upper bound for one agent's provisioning phase "
        "(spawn + authorization + READY, seconds). Parked time waiting "
        "on human consent never counts against it. Falls to the "
        "deployment's setup_timeout; a requested value wins up to the "
        "deployment's slice room (slice_max_seconds minus "
        "per_attempt_timeout).")
    answer_judge_enabled: bool | None = Field(
        default=None,
        description="Whether this run grades each bot agent's answer. On by "
        "default. Set false to accept the first answer with no judge call — "
        "useful when the caller already validates the output, or to avoid the "
        "extra model call. answer_judge_max_retries is ignored while this is "
        "false, not rejected, so the two may be toggled independently.")
    answer_judge_retry_timeout_seconds: float | None = Field(
        default=None, gt=0, le=WIRE_ANSWER_JUDGE_RETRY_TIMEOUT_CAP,
        description="Upper bound for one eval retry leg (seconds). A retry "
        "revises an answer rather than producing one, so it defaults to "
        "executor.answer_judge_retry_timeout_seconds (600) — shorter than a "
        "first attempt. The attempt's own budget still bounds the loop.")
    answer_judge_max_retries: int | None = Field(
        default=None, ge=0, le=WIRE_ANSWER_JUDGE_MAX_RETRIES_CAP,
        description="How many times a bot agent's rejected answer may be "
        "re-prompted before the turn fails. Replaces the deployment's "
        "executor.answer_judge_max_retries (5) within this cap; 0 disables the "
        "retry. The attempt deadline is checked too, so the retries that "
        "actually happen may be fewer.")
    max_turns: int | None = Field(
        default=None, ge=1, le=WIRE_MAX_TURNS_CAP,
        description="Orchestrator decision-turn budget. Replaces the "
        "deployment default within this cap — human-in-the-loop runs "
        "(bot personas parked on authorization) can widen it.")
    max_total_agents: int | None = Field(
        default=None, ge=1, le=WIRE_MAX_TOTAL_AGENTS_CAP,
        description="Total spawn ceiling for the run.")
    max_tokens: int | None = Field(
        default=None, ge=1, le=WIRE_MAX_TOKENS_CAP,
        description="Output-token budget for one swarm LLM reply. Replaces "
        "the deployment's llm.max_tokens within this cap; the orchestrator's "
        "whole decision (analysis + JSON) has to fit in a single reply.")
    max_width: int | None = Field(
        default=None, ge=1, le=WIRE_MAX_WIDTH_CAP,
        description="Max concurrently in-flight agents (e.g. 10 tasks "
        "with max_width=3: only 3 run at a time, the rest queue).")
    max_attempts: int | None = Field(
        default=None, ge=1, le=3,
        description="Per-agent retry cap for this run (fresh-context attempts). "
        "Omitted falls to the deployment default (3). Non-retryable failures "
        "(e.g. a space quota ceiling) stop at the first attempt regardless.")
    agent_failure_policy: Literal["fail_run", "continue"] | None = Field(
        default=None,
        description="What one subagent's terminal failure does to the run. "
        "'continue' (default) drops that agent's wait ref, reports it to the "
        "orchestrator as failed and lets the run finish with the results it "
        "does have. 'fail_run' fails the run instead. Replaces the "
        "deployment's executor.agent_failure_policy for this run.")


class AgentDefinitionRefDTO(BaseModel):
    """A reference to a stored agent definition."""

    model_config = ConfigDict(extra="forbid")

    definition_id: str = Field(
        max_length=128,
        description="The definition to provision this agent from.",
    )
    alias: str | None = Field(
        default=None,
        max_length=128,
        description=(
            "Optional catalog name to spawn this agent under. Defaults to the "
            "definition's own name; a run may reference the same definition "
            "twice with distinct aliases."
        ),
    )


class BotRefDTO(BaseModel):
    """An agent described by an existing Bot.

    The Bot's configuration is exported at submit and snapshotted onto the run,
    so the run executes what it was submitted with even if the Bot is edited or
    deleted afterwards. No definition is created and no template is stored: this
    is a roster source, not a durable artifact.
    """

    model_config = ConfigDict(extra="forbid")

    bot_id: str = Field(
        max_length=64,
        description="The Bot whose configuration this agent is provisioned from.",
    )
    owner_id: str = Field(
        max_length=128,
        description=(
            "The Bot's owner. A bot_id is not globally unique — the reserved "
            "`default` bot has a row per account — so the owner disambiguates "
            "the row the export reads."
        ),
    )
    alias: str | None = Field(
        default=None,
        max_length=128,
        description=(
            "Optional catalog name to spawn this agent under. Defaults to the "
            "source Bot's name; a run may reference the same Bot twice with "
            "distinct aliases."
        ),
    )
    role: str = Field(default="", max_length=20000)
    instructions: str = Field(default="", max_length=20000)
    kind: AgentKind | None = Field(
        default=None,
        description=(
            "Defaults to a bot-kind agent: a Bot reference describes a persona "
            "to provision, so omitting this never silently produces an "
            "in-process agent."
        ),
    )
    engine: str | None = Field(default=None, max_length=64)
    bot_type: str | None = Field(default=None, max_length=32)
    identity_bot_id: str | None = Field(
        default=None,
        max_length=64,
        description=(
            "The Bot whose AgentPass identity this agent runs under. Defaults "
            "to this reference's own Bot — an agent exported from a Bot runs as "
            "that Bot unless the caller says otherwise. Naming one here "
            "overrides that default; the run-level `identity_bot_id` is not "
            "consulted while this agent has a source of its own."
        ),
    )


class ExpertRefDTO(BaseModel):
    """An agent described by an expert from the collaboration-square catalog.

    The expert is exported at submit and the document snapshotted onto the run,
    so the run executes what it was submitted with even if the catalog entry
    changes afterwards. No definition is created and no bot is created: this is
    a roster source, not a durable artifact.

    Deliberately simpler than :class:`BotRefDTO`. An expert has no owner (the
    catalog is platform-owned and scoped by tenant, never by the caller), no
    ``bot_id``, and no identity source of its own — it therefore carries no
    ``identity_bot_id`` and falls through to the run-level one, exactly as an
    inline agent does.
    """

    model_config = ConfigDict(extra="forbid")

    expert_id: str = Field(
        max_length=64,
        description=(
            "The expert whose persona this agent is provisioned from. Resolved "
            "in the caller's catalog scope; an expert outside it is refused "
            "exactly as an unknown one."
        ),
    )
    alias: str | None = Field(
        default=None,
        max_length=128,
        description=(
            "Optional catalog name to spawn this agent under. Defaults to the "
            "expert's own name; a run may reference the same expert twice with "
            "distinct aliases."
        ),
    )
    role: str = Field(default="", max_length=20000)
    instructions: str = Field(default="", max_length=20000)
    engine: str | None = Field(default=None, max_length=64)
    bot_type: str | None = Field(default=None, max_length=32)


class SubmitRunDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant: str = Field(min_length=1, max_length=64)
    goal: str = Field(max_length=8000)
    agents: list[AgentSpecDTO] = Field(default_factory=list, max_length=64)
    agent_refs: list[AgentDefinitionRefDTO] = Field(
        default_factory=list,
        max_length=64,
        description=(
            "The roster as references to stored agent definitions. Supply "
            "either this or `agents`, never both: mixing them is refused. "
            "This may be combined with `bot_refs` and `expert_refs`, which are "
            "independent roster sources."
        ),
    )
    bot_refs: list[BotRefDTO] = Field(
        default_factory=list,
        max_length=64,
        description=(
            "The roster as references to existing Bots. Each Bot's "
            "configuration is exported at submit and snapshotted onto the run. "
            "Supply at least one of `agents`, `agent_refs`, `bot_refs` or "
            "`expert_refs`. `bot_refs` and `expert_refs` compose freely with "
            "each other and with `agent_refs`; inline `agents` is the one form "
            "that cannot be combined with `agent_refs`."
        ),
    )
    expert_refs: list[ExpertRefDTO] = Field(
        default_factory=list,
        max_length=64,
        description=(
            "The roster as references to experts from the collaboration-square "
            "catalog. Each expert is exported at submit as a self-contained "
            "document and snapshotted onto the run. Supply at least one of "
            "`agents`, `agent_refs`, `bot_refs` or `expert_refs`; the reference "
            "forms compose freely with one another."
        ),
    )
    provider: ProviderKind | None = None
    model: str | None = None
    idempotency_key: str | None = Field(default=None, max_length=190)
    identity_bot_id: str | None = Field(
        default=None,
        max_length=64,
        description=(
            "The Bot whose AgentPass identity this run's Bot agents run under. "
            "Required when any agent is bot-kind: a submit that omits it is "
            "refused with 400, and one naming a Bot the caller does not own, or "
            "that holds no issued passport, with 422. An llm-only run needs none "
            "and any value supplied is ignored."
        ),
    )
    options: RunOptionsDTO | None = None

    @model_validator(mode="after")
    def _at_least_one_roster_form(self) -> "SubmitRunDTO":
        # The three reference forms are roster *sources* and compose freely: a
        # run whose executor is an existing Bot and whose reviewer is an expert
        # is the ordinary case, and by the time the service sees them they are
        # one catalog either way. Inline ``agents`` stays exclusive with
        # ``agent_refs``: both are documents the caller authors directly, and
        # merging them would have to decide what an inline name colliding with
        # a definition alias means, which is a separate question.
        if self.agents and self.agent_refs:
            raise ValueError(
                "supply either 'agents' or 'agent_refs', not both; reference "
                "forms 'bot_refs' and 'expert_refs' may be combined with "
                "'agent_refs'"
            )
        if not (self.agents or self.agent_refs or self.bot_refs or self.expert_refs):
            raise ValueError(
                "a submit needs 'agents', 'agent_refs', 'bot_refs' or "
                "'expert_refs'"
            )
        return self


class SubmitRunResponseDTO(BaseModel):
    run_id: str


class RunSummaryDTO(BaseModel):
    run_id: str
    row_id: int = 0
    """The stored row key, shown next to ``run_id`` in listings.

    Defaulted so an older payload (or a run built without a row) still parses;
    it is not an identity, only the submission order made visible.
    """
    status: str
    termination_reason: str | None = None
    final_answer: Any = None
    error: str | None = None
    started_at: int | None = None
    ended_at: int | None = None
    goal_excerpt: str = ""
    """The goal's prefix, for telling one run from another in a list.

    `goal` is up to 8000 characters; a full page of them would be the whole
    prompt each. The full text stays on ``GET /runs/{id}/detail``.

    Defaulted rather than required because an empty goal is a legitimate state:
    a run with no goal yields an empty excerpt, and a reader must be able to tell
    that apart from a missing field. Declaring it required would also publish a
    backward-incompatible change for a field that is purely additive.
    """


class RunListDTO(BaseModel):
    items: list[RunSummaryDTO]
    total: int
    page: int
    page_size: int


class AgentResultDetailDTO(BaseModel):
    payload: Any | None = None
    artifact_key: str | None = None
    routed_at: int


class BotAuthorizationDTO(BaseModel):
    """Pending human-authorization gate for one agent's bot (additive).

    Present on an agent exactly while its bot sits at the human gate
    (``state=AWAITING_AUTHORIZATION``): ``iframe_url``/``redirect_url``
    are the tcauthmng consent surfaces, ``deadline`` the window horizon as
    the ISO-8601 spelling the creation-job payload itself carries —
    empty strings when the payload cannot answer a fact.
    ``application_id`` is the passport application's identifier so a
    consumer can address the decision surface from this read alone.
    """
    state: str
    iframe_url: str
    redirect_url: str
    deadline: str
    application_id: str


class AgentAttemptDetailDTO(BaseModel):
    claim_epoch: int
    slice_retry_index: int
    executor_kind: str
    executor_id: str
    executor_name: str
    binding_state: str
    result_status: str | None = None
    result_message: str | None = None
    started_at: int | None = None


class AgentMessageDetailDTO(BaseModel):
    message_id: str
    agent_id: str
    seq: int
    role: str
    content: Any | None = None
    decision: Any | None = None
    token_usage: Any | None = None
    artifact_key: str | None = None
    created_at: int


class AgentCatalogSpecDTO(BaseModel):
    name: str
    role: str | None = None
    kind: str
    model: str | None = None
    engine: str | None = None
    definition_id: str | None = Field(
        default=None,
        description=(
            "The stored definition this entry came from; null for an inline "
            "roster. Reported per catalog entry, not per spawned agent: every "
            "spawn of one entry shares the same definition version."
        ),
    )
    definition_row_id: int | None = Field(
        default=None,
        description="The exact definition version (row id) captured at submit.",
    )
    source_bot_id: str | None = Field(
        default=None,
        description=(
            "The existing Bot this entry was exported from; null unless the run "
            "was submitted with `bot_refs`. Like the definition fields, it is "
            "per catalog entry: the export is taken once at submit and every "
            "spawn of this entry runs the snapshot captured then, even if the "
            "Bot has since been edited or deleted."
        ),
    )
    source_bot_owner_id: str | None = Field(
        default=None,
        description=(
            "The source Bot's owner, reported beside the id because a bot_id is "
            "not globally unique."
        ),
    )
    source_bot_name: str | None = Field(
        default=None,
        description=(
            "The source Bot's display name, resolved when the detail is read. "
            "The snapshot keeps the pair (bot_id, owner_id), not a name, so this "
            "is the Bot's name *now* — a rename after submit changes it. Null "
            "when the source has since been deleted, which is why a reader must "
            "fall back to `source_bot_id`."
        ),
    )
    definition_name: str | None = Field(
        default=None,
        description=(
            "The stored definition's name, resolved when the detail is read, "
            "for the same reason as `source_bot_name`: the snapshot keeps "
            "`definition_id`, and a definition can be renamed or deleted after "
            "the run. Null when it was deleted; fall back to `definition_id`."
        ),
    )
    source_expert_id: str | None = Field(
        default=None,
        description=(
            "The collaboration-square expert this entry was exported from; null "
            "unless the run was submitted with `expert_refs`. Reported per "
            "catalog entry like the Bot and definition fields, so a reader can "
            "tell all three roster sources apart."
        ),
    )
    source_expert_name: str | None = Field(
        default=None,
        description=(
            "The expert's display name at submit, so a reader can show what the "
            "operator picked instead of a catalogue slug. Captured with the id "
            "on the run's snapshot; a later rename does not change what this "
            "run reports."
        ),
    )


class AgentDetailDTO(BaseModel):
    agent_id: str
    name: str
    catalog_name: str | None = Field(
        default=None,
        description=(
            "The catalog entry this spawned agent came from. A spawned agent is "
            "named `{catalog_name}_{agent_id[:12]}`, so several agents can share "
            "one catalog entry — and therefore one definition version."
        ),
    )
    role: str | None = None
    objective: str | None = Field(
        default=None,
        description=(
            "The instruction this dispatch was given (`task_spec.objective`). "
            "Read from the agent row, which is created per dispatch: one catalog "
            "entry dispatched twice yields two agents with their own objective, "
            "and the same entry can be re-dispatched with a different one."
        ),
    )
    kind: str
    status: str
    parent_agent_id: str | None = None
    depth: int
    spawn_round: int
    idempotency_key: str
    attempts: int
    bot_id: str | None = None
    bot_state: str | None = None
    error: str | None = None
    output: Any | None = None
    started_at: int | None = None
    ended_at: int | None = None
    result: AgentResultDetailDTO | None = None
    attempt_ledger: list[AgentAttemptDetailDTO] = Field(default_factory=list)
    messages: list[AgentMessageDetailDTO] = Field(default_factory=list)
    authorization: BotAuthorizationDTO | None = None


class RoundDetailDTO(BaseModel):
    round_id: str
    stage_index: int
    orchestrator_steps: int
    slowest_attempt_steps: int
    cohort_agent_ids: list[str]
    started_at: int
    ended_at: int | None = None


class GuardEventDetailDTO(BaseModel):
    event_id: str
    agent_id: str | None = None
    kind: str
    details: Any | None = None
    created_at: int


class FailedAgentDetailDTO(BaseModel):
    """One agent that ended without a result."""

    agent_id: str
    name: str
    objective: str | None = Field(
        default=None,
        description="What the agent was asked; the join key with the run's "
        "subtask list when the caller maps failures back onto items.",
    )
    status: str
    error: str | None = Field(
        default=None,
        description="Why it stopped, as the executor recorded it.",
    )


class RunDetailDTO(RunSummaryDTO):
    tenant: str
    goal: str
    provider: str
    agent_catalog: list[AgentCatalogSpecDTO] = Field(default_factory=list)
    agents: list[AgentDetailDTO] = Field(default_factory=list)
    rounds: list[RoundDetailDTO] = Field(default_factory=list)
    guards: list[GuardEventDetailDTO] = Field(default_factory=list)
    failed_agents: list[FailedAgentDetailDTO] = Field(
        default_factory=list,
        description="Agents that ended without a result. Read this beside "
        "`status`: a run can be COMPLETED and still have a dispatch that "
        "failed. Whether a later agent covered that objective is not "
        "inferable from the rows — the orchestrator rewords the objective "
        "when it re-spawns — so this reports the failures, not a verdict.",
    )


class CancelResponseDTO(BaseModel):
    run_id: str
    status: str


class StreamEventDTO(BaseModel):
    event: str
    run_id: str
    data: dict[str, Any] = {}


class PageDTO(BaseModel):
    page: int = 1
    page_size: int = 20
    status: str | None = None

class CreateDefinitionDTO(BaseModel):
    """Create an agent definition for the authenticated caller."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    role: str = Field(default="", max_length=20000)
    instructions: str = Field(default="", max_length=20000)
    # Required, not defaulted. A definition's kind decides how it is executed
    # (an llm agent answers in-process; a bot agent provisions a persona), so a
    # caller that forgets it would silently get the other one — llm agents have
    # no persona, no engine and no manifest, and the mistake only surfaces much
    # later as a run that behaves nothing like the request. Asking for it makes
    # an omitted kind a 422 at the call site instead.
    kind: AgentKind
    model: str | None = Field(default=None, max_length=128)
    engine: str | None = Field(default=None, max_length=64)
    bot_type: str | None = Field(default=None, max_length=32)
    manifest_document: str = Field(
        default="", max_length=200_000,
        description=(
            "Full five-category bot_config_manifest YAML, validated once here "
            "and stored verbatim. Blank means \"no manifest\"."
        ),
    )


class UpdateDefinitionDTO(CreateDefinitionDTO):
    """Revise a definition: writes a new version under the same id."""

    definition_id: str = Field(min_length=1, max_length=128)
    model_config = ConfigDict(extra="forbid",)

    definition_row_id: int = Field(
        gt=0,
        description=(
            "The version you read (every read returns it). A stale value is "
            "refused with 409 and no version is created; the field exists so "
            "that refusal can name the version that moved on, not to detect the "
            "conflict itself. There is no revision counter — a version is a "
            "row, so this is its id."
        ),
    )


class DefinitionDTO(BaseModel):
    definition_id: str
    name: str
    role: str
    instructions: str
    kind: str
    model: str | None = None
    engine: str | None = None
    bot_type: str
    manifest_document: str
    manifest_digest: str
    owner_id: str
    creator_id: str
    modifier_id: str
    definition_row_id: int
    created_at: int


class DefinitionVersionDTO(BaseModel):
    """One version in a definition's history. Never carries a retired body."""

    definition_row_id: int
    is_live: bool
    manifest_digest: str
    creator_id: str
    modifier_id: str
    created_at: int


class DefinitionVersionsDTO(BaseModel):
    """A definition's whole history, plus whether the definition is deleted.

    ``deleted`` is stated rather than inferred. A deleted definition and a
    superseded version both retire a row the same way, so without this a caller
    would have to deduce "deleted" from every entry reporting ``is_live=false``
    — which is also what a definition whose only version was never edited looks
    like. The history itself is still returned either way: retired versions stay
    readable as history.
    """

    definition_id: str
    deleted: bool
    versions: list[DefinitionVersionDTO]


class DefinitionListDTO(BaseModel):
    items: list[DefinitionDTO]
    total: int
    page: int
    page_size: int


class DefinitionIdDTO(BaseModel):
    """The target of a POST-only definition read, version list, or delete."""

    model_config = ConfigDict(extra="forbid")

    definition_id: str = Field(min_length=1, max_length=128)


class QueryDefinitionsDTO(BaseModel):
    """Filter/paging for the definition listing (POST, so no query string)."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, description="narrow by name")
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)
