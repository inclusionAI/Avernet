"""Request/response models for the routines group (was cron).

Docstrings and field descriptions here are published verbatim into the OpenAPI
document external tenants read — keep them caller-facing prose. Rationale and
internal names belong in ``#`` comments.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr, model_validator

from agentclaw.community.adapters.http.openapi_v1.contracts import Page
from .params import validate_target
from .schemas_engine_properties import RoutineEngineProperties

# `command` is a natural-language instruction handed to the bot as the user
# message at fire time (session policy is engine-specific) — it was never a
# shell command. Stated once here and reused so create/read cannot drift.
_COMMAND_DESC = (
    "The instruction the bot receives when the routine fires — free-form "
    "natural language, delivered as a user message when the routine fires. "
    "Session reuse depends on the engine and job policy. Not a shell command."
)

_TIMEZONE_DESC = (
    "IANA time-zone name the schedule is evaluated in, e.g. 'Asia/Shanghai' "
    "(the default when omitted on create). When updating the trigger, send "
    "the timezone alongside it — a trigger update without one resets the "
    "schedule to its default zone."
)

# The two execution-environment settings the retiring internal cron contract
# (adapters/http/cron) always carried: which model the firing session runs
# with, and how long one firing may run before it is cut off. Published once,
# on the create body — the retiring address inherits this shape by
# subclassing, while read and update carry their own wording because their
# field semantics genuinely differ (nullable readback, omit-to-keep).
_MODEL_DESC = (
    "Model override for the fresh sessions this routine starts — the firing "
    "sessions run on this model instead of the bot's default. Omit or let "
    "it be null to keep using the bot's default model."
)

_TIMEOUT_SECS_DESC = (
    "How long a single firing of the routine may run, in seconds — a run "
    "that exceeds it is cut off. Positive; null or omitted falls back to "
    "86400 (a full day), so a read-back value copies back safely."
)


def _coerce_timeout_secs(value: object) -> int | None:
    # The engine reports timeouts as bare numbers; anything unparsable reads
    # as "not reported" rather than failing the whole read.
    if value is None:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


class ScheduleTrigger(BaseModel):
    """A schedule trigger. Modeled as a typed nested object so other trigger
    kinds (event, webhook) can be added later without a breaking change."""

    model_config = ConfigDict(
        json_schema_extra={"example": {"type": "schedule", "cron": "0 9 * * 1-5"}}
    )

    type: Literal["schedule"] = Field(
        default="schedule",
        description="Trigger kind; 'schedule' (a cron schedule) is the only "
        "kind today.",
    )
    cron: str = Field(
        description="Standard 5-field cron expression — minute, hour, "
        "day-of-month, month, day-of-week — e.g. '0 9 * * 1-5' for 09:00 on "
        "weekdays. Minute granularity; seconds are not supported. Evaluated "
        "in the routine's timezone."
    )


class Routine(BaseModel):
    """A scheduled task run by a bot."""

    runtime: str | None = Field(default=None, description="Execution runtime paired with the model override; omit or null to leave engine behavior unchanged.")
    engine_properties: RoutineEngineProperties | None = Field(default=None, description="Supported job policies only; omit or null to leave existing policies unchanged. Not authentication or runtime-target configuration.")

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "routine_id": "5f0f2c9a-b1c3-4f6e-9a0d-2e7c8b1d4a55",
                # The *response* still carries the bot — it is a property of the
                # routine, not a way of addressing it, and the model requires
                # it. Only the create *body* lost it, to the path.
                "bot_id": "20260813_a7k2m9p1",
                "bot_name": "TicketBot",
                "owner_id": "209800",
                "runtime_stage": "draft",
                "name": "morning-brief",
                "trigger": {"type": "schedule", "cron": "0 9 * * 1-5"},
                "command": "Summarize yesterday's tickets and post the brief.",
                "enabled": True,
                "timezone": "Asia/Shanghai",
                "model": "qwen-max",
                "timeout_secs": 3600,
                "gmt_create": "2026-08-01T02:00:00+00:00",
                "next_run_at": "2026-08-11T01:00:00+00:00",
                "gmt_modified": "2026-08-10T02:00:00+00:00",
            }
        }
    )

    device_uuid: str | None = Field(default=None, description="Resolved runtime device UUID; null when unreported.")
    operator_id: str | None = Field(default=None, description="Resolved Caller identity; not a historical creator guarantee.")

    routine_id: str = Field(
        description="Identifier of the routine — an opaque string assigned by "
        "the bot's engine; treat it as a token."
    )
    bot_id: str = Field(
        description="The bot the routine belongs to; may be empty on the "
        "detail read — keep the bot_id you queried with."
    )
    bot_name: str | None = Field(
        default=None,
        description="Name of the bot the routine belongs to; null when the "
        "engine reports none.",
    )
    owner_id: str | None = Field(
        default=None,
        description="The bot owner's staff id; null when the engine reports "
        "none.",
    )
    runtime_stage: str | None = Field(
        default=None,
        description="Which runtime holds this definition — 'draft', 'verify' "
        "or 'online' for a service bot, null otherwise. The same definition "
        "can exist in several runtimes and instances. A row is identified by "
        "(owner_id, bot_id, runtime_stage, device_uuid, operator_id, routine_id).",
    )
    name: str = Field(description="Human-readable routine name.")
    trigger: ScheduleTrigger = Field(description="When the routine fires.")
    command: str = Field(description=_COMMAND_DESC)
    enabled: bool = Field(
        description="Whether the schedule is armed; a disabled routine keeps "
        "its definition but never fires."
    )
    timezone: str | None = Field(default=None, description=_TIMEZONE_DESC)
    model: str | None = Field(
        default=None,
        description="Model the firing sessions run on; null when the routine "
        "has no override or the engine reports none — the bot's default "
        "model then applies.",
    )
    timeout_secs: int | None = Field(
        default=None,
        description="How long a single firing may run (seconds); null when "
        "the engine reports none.",
    )
    next_run_at: str | None = Field(
        default=None,
        description="Next scheduled firing (ISO 8601 UTC); null when not reported.",
    )
    gmt_create: str = Field(
        description="When the routine was created (ISO 8601 UTC); empty when "
        "the engine reports none."
    )
    gmt_modified: str = Field(
        description="When the routine last changed (ISO 8601 UTC); empty "
        "when the engine reports none."
    )


# Named `RoutineSpec` rather than `RoutineCreate` because the retiring address
# still publishes a `RoutineCreate` — the shape it always had, with `bot_id` in
# the body. A component name is part of what a generated client is written
# against: had the two swapped, a caller who regenerated an SDK while staying on
# the old address would find `RoutineCreate` still present but missing the field
# they set. The retiring contract keeps the retiring name, and this one is
# chosen to still read well once that name is gone.
#
# A model docstring is published verbatim as the schema's description, so the
# reasoning lives here rather than there.
class RoutineSpec(BaseModel):
    """Create-a-routine request body."""

    runtime: str | None = Field(default=None, description="Execution runtime paired with the model override; omit or null to leave engine behavior unchanged.")
    engine_properties: RoutineEngineProperties | None = Field(default=None, description="Supported job policies only; omit or null to leave existing policies unchanged. Not authentication or runtime-target configuration.")

    model_config = ConfigDict(
        # No ``bot_id``: it moved to the path, and this model no longer declares
        # it. Pydantic ignores unknown fields rather than rejecting them, so an
        # example that still showed one would be copied into real requests and
        # silently dropped — the caller believing they had named a bot while the
        # path decided. ``LegacyRoutineCreate`` keeps it, because there it is
        # read.
        json_schema_extra={
            "example": {
                "name": "morning-brief",
                "trigger": {"type": "schedule", "cron": "0 9 * * 1-5"},
                "command": "Summarize yesterday's tickets and post the brief.",
                "timezone": "Asia/Shanghai",
                "model": "qwen-max",
                "timeout_secs": 3600,
                "enabled": True,
            }
        }
    )

    name: str = Field(description="Human-readable routine name.")
    trigger: ScheduleTrigger = Field(description="When the routine fires.")
    command: str = Field(description=_COMMAND_DESC)
    timezone: str | None = Field(default=None, description=_TIMEZONE_DESC)
    model: str | None = Field(default=None, description=_MODEL_DESC)
    # Optional rather than plain int: a read-back ``null`` (engine reported no
    # timeout) must copy back into a create without tripping a 422 — the read
    # model legitimately answers null, so the create model has to accept it.
    timeout_secs: int | None = Field(
        default=86400, ge=1, description=_TIMEOUT_SECS_DESC
    )
    enabled: bool = Field(
        default=True,
        description="Whether the schedule starts armed; defaults to true.",
    )


class RoutineTargetSpec(RoutineSpec):
    """Create a routine in an existing runtime; routing fields are not job content."""

    runtime_stage: Literal["draft", "verify", "online"] | None = Field(default=None, description="Existing runtime to create in. Omit for draft creation.")
    device_uuid: StrictStr | None = Field(default=None, min_length=1, description="Existing instance UUID; requires an explicit runtime_stage.")
    operator_id: StrictStr | None = Field(default=None, min_length=1, description="Caller identity; requires runtime_stage. Selecting another user requires Bot ADMIN.")

    @model_validator(mode="after")
    def validate_runtime_target(self):
        validate_target(self.runtime_stage, self.device_uuid, self.operator_id)
        return self


class RoutineUpdate(BaseModel):
    """Partial update of a routine. Omitted fields are left unchanged."""

    runtime: str | None = Field(default=None, description="Execution runtime paired with the model override; omit or null to leave engine behavior unchanged.")
    engine_properties: RoutineEngineProperties | None = Field(default=None, description="Supported job policies only; omit or null to leave existing policies unchanged. Not authentication or runtime-target configuration.")

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "trigger": {"type": "schedule", "cron": "30 8 * * 1-5"},
                "timezone": "Asia/Shanghai",
                "model": "qwen-max",
                "timeout_secs": 1800,
            }
        }
    )

    name: str | None = Field(default=None, description="New name; omit to keep.")
    trigger: ScheduleTrigger | None = Field(
        default=None,
        description="New trigger; omit to keep. Send timezone alongside it — "
        "see that field's description.",
    )
    command: str | None = Field(
        default=None, description="New instruction; omit to keep."
    )
    timezone: str | None = Field(default=None, description=_TIMEZONE_DESC)
    model: str | None = Field(
        default=None,
        description="New model override; omit to keep. Clearing a previously "
        "set override means sending a new, different model — this partial "
        "update cannot express 'back to the bot's default'.",
    )
    timeout_secs: int | None = Field(
        default=None,
        ge=1,
        description="New per-firing timeout (seconds); omit to keep.",
    )
    enabled: bool | None = Field(
        default=None,
        description="Arm (true) or disarm (false) the schedule; omit to keep.",
    )


class RoutineRunMessage(BaseModel):
    """Text-only conversation entry; provider/authentication extensions are excluded."""

    role: str = Field(description="Reported message role, or assistant when absent.")
    content: str = Field(description="Reported text content; never interpreted as HTML.")


class RoutineRun(BaseModel):
    """One execution of a routine."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "run_id": "5f0f2c9a-b1c3-4f6e-9a0d-2e7c8b1d4a55",
                "routine_id": "5f0f2c9a-b1c3-4f6e-9a0d-2e7c8b1d4a55",
                "status": "ok",
                "started_at": "2026-08-13T01:00:00+00:00",
                "finished_at": "2026-08-13T01:04:12+00:00",
            }
        }
    )

    bot_id: str | None = Field(default=None, description="Bot addressed by this runtime result; null when unreported.")
    owner_id: str | None = Field(default=None, description="Authorized Bot owner; null when unreported.")
    runtime_stage: str | None = Field(default=None, description="Resolved runtime stage; null when unreported.")
    device_uuid: str | None = Field(default=None, description="Resolved runtime device UUID; null when unreported.")
    operator_id: str | None = Field(default=None, description="Resolved Caller identity; null when unreported.")

    run_id: str = Field(
        description="Identifier of the run entry. Not guaranteed unique "
        "across a routine's history — treat the list positionally."
    )
    routine_id: str = Field(description="The routine that ran.")
    reason: str | None = Field(
        default=None,
        description="Safe reason for a declined trigger attempt, such as already-running, "
        "not-due or invalid-spec. Unknown reasons become cron_api_failed. Null when "
        "the trigger succeeded or no reason was reported; history does not populate this field.",
    )
    input: str | None = Field(default=None, description="Historical run input, or the enclosing history response input; null when unreported.")
    output: str | None = Field(default=None, description="Reported execution output; null when unreported.")
    error: str | None = Field(default=None, description="Reported execution error; null when unreported.")
    messages: list[RoutineRunMessage] = Field(default_factory=list, description="Reported conversation text in order, normalized from messages/conversation/turns. Empty does not imply a complete transcript.")
    # Two producers, two vocabularies — the run-now endpoint synthesizes its
    # own three values, the history read passes the engine's through — so this
    # is documented as open rather than published as an enum either endpoint
    # would violate.
    status: str = Field(
        description="Outcome of the run. In the run history this is the "
        "engine's own label — today 'ok' (the run completed), 'error' (it "
        "failed or timed out) or 'skipped' (fired but not runnable), and "
        "empty when the engine reported none. The run-now endpoint instead "
        "answers 'completed', 'failed' or 'unknown' for the trigger attempt "
        "it just made. Treat unknown values as informational."
    )
    started_at: str | None = Field(
        default=None,
        description="When the run started (ISO 8601 UTC); null when not "
        "reported — including on the run-now response, which reports no "
        "timestamps.",
    )
    finished_at: str | None = Field(
        default=None,
        description="When the run finished (ISO 8601 UTC); null while the "
        "run is still in flight or when not reported.",
    )


class RoutineFailedTarget(BaseModel):
    """A failed runtime read, without private provider error text."""

    bot_id: str | None = Field(default=None, description="Bot addressed by this runtime result; null when unreported.")
    owner_id: str | None = Field(default=None, description="Authorized Bot owner; null when unreported.")
    runtime_stage: str | None = Field(default=None, description="Resolved runtime stage; null when unreported.")
    device_uuid: str | None = Field(default=None, description="Resolved runtime device UUID; null when unreported.")
    operator_id: str | None = Field(default=None, description="Resolved Caller identity; null when unreported.")
    reason: str = Field(description="Safe runtime failure category, without private provider details.")


class RoutinePage(Page[Routine]):
    failed_targets: list[RoutineFailedTarget] = Field(default_factory=list, description="Targets that could not complete the operation; successful rows are retained.")


class RoutineRunPage(Page[RoutineRun]):
    failed_targets: list[RoutineFailedTarget] = Field(default_factory=list, description="Targets that could not complete the operation; successful rows are retained.")


class RoutineOperationResult(BaseModel):
    """One instance's acknowledged operation; run timestamps remain unreported."""

    bot_id: str | None = Field(default=None, description="Bot addressed by this runtime result; null when unreported.")
    owner_id: str | None = Field(default=None, description="Authorized Bot owner; null when unreported.")
    runtime_stage: str | None = Field(default=None, description="Resolved runtime stage; null when unreported.")
    device_uuid: str | None = Field(default=None, description="Resolved runtime device UUID; null when unreported.")
    operator_id: str | None = Field(default=None, description="Resolved Caller identity; null when unreported.")
    success: bool = Field(description="Whether this runtime acknowledged the operation successfully.")
    routine: Routine | None = Field(default=None, description="Updated definition for a successful instance; otherwise null.")
    run: RoutineRun | None = Field(default=None, description="Trigger acknowledgement for a successful instance; otherwise null.")
    reason: str | None = Field(default=None, description="Safe failure category; null for a successful operation.")


class RoutineOperationBatch(BaseModel):
    """Per-instance results from an existing published-runtime broadcast."""

    results: list[RoutineOperationResult] = Field(description="One result per runtime instance; identical routine IDs are retained.")
    succeeded: int = Field(ge=0, description="Number of successful instances reported by the relay.")
    failed: int = Field(ge=0, description="Number of failed targets reported by the relay.")
    failed_targets: list[RoutineFailedTarget] = Field(default_factory=list, description="Targets that could not complete the operation; successful rows are retained.")
