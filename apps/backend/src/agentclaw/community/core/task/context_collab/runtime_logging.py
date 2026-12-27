"""Layer-neutral, payload-free collaboration entrypoint and Bot-call diagnostics."""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from inspect import iscoroutinefunction, signature
import json
from pathlib import PurePath
from time import monotonic

from agentclaw.community.log import get_logger

logger = get_logger()

NORMAL_PREFIX = "CONTEXT_COLLAB， "
NEW_NORMAL_PREFIX = "CONTEXT_COLLAB_NEW， "
ERROR_PREFIX = "CONTEXT_COLLAB_ERROR, "
NEW_ERROR_PREFIX = "CONTEXT_COLLAB_NEW_ERROR, "
# Stable engine/rule axis for G2 harness lifecycle logs: the line carries the
# rule kind and lifecycle event as positional tokens so operators can grep by
# engine and rule without parsing a background field.
HARNESS_PREFIX = "CONTEXT_COLLAB_HARNESS"
_context = ContextVar("context_collab_log_fields", default={})
_new_runtime = ContextVar("context_collab_new_runtime_mode", default=False)

# Deliberately exclude content, feedback, instructions, artifacts, routes and fences.
_ID_FIELDS = (
    "collet_id",
    "profile_id",
    "rollout_id",
    "collet_rollout_id",
    "stage_id",
    "stage_rollout_id",
    "binding_id",
    "stage_ref",
    "allocation_ref",
    "request_id",
    "attempt",
    "expected_revision",
    "expected_version",
    "revision",
    "kind",
    "limit",
    "intent_id",
    "generation",
    "phase",
    "run_id",
    "provider",
    "bot_id",
    "session_id",
    "message_id",
    "todo_id",
    "collab_context_id",
    "template_id",
    "collaboration_mode",
    "operation_id",
    "worker_id",
    "lease_owner",
    "task_id",
    "attempt_id",
    "group_id",
)
# Diagnostic values must be explicitly supplied by code, never auto-extracted
# from method arguments/metadata where e.g. "reason" may be free-form task prose.
_DIAGNOSTIC_FIELDS = (
    "scope_kind",
    "candidate_count",
    "checked_count",
    "eligible_count",
    "rejected_count",
    "duplicate_count",
    "excluded_count",
    "required_count",
    "participant_count",
    "skill_name",
    "match_count",
    "mapping_status",
    "valid",
    "reason",
    "budget_exhausted",
    "assistant_result",
)


def _field_values(arguments):
    values = dict(arguments)
    owner = values.get("self")
    if owner is not None and hasattr(owner, "collet_id"):
        values.setdefault("collet_id", owner.collet_id)
    snapshot = values.get("snapshot")
    if snapshot is not None:
        values.update(
            collet_id=getattr(getattr(snapshot, "collet", None), "id", None),
            rollout_id=getattr(snapshot, "current_rollout_id", None),
            revision=getattr(snapshot, "revision", None),
        )
        control = getattr(snapshot, "multi", None)
        if control is not None:
            values.update(
                generation=getattr(control, "generation", None),
                phase=getattr(control, "phase", None),
            )
    for key in (
        "intent",
        "report",
        "context",
        "event",
        "route",
        "command",
        "request",
        "metadata",
    ):
        source = values.get(key)
        if source is not None:
            if key == "intent" and type(source) is dict:
                values["intent_id"] = source.get("id")
            if key == "metadata":
                for name in ("collet_id", "rollout_id", "profile_id"):
                    if (value := source.get(f"product_{name}")) is not None:
                        values.setdefault(name, value)
                if (value := source.get("product_stage_attempt")) is not None:
                    values.setdefault("attempt", value)
            for field in _ID_FIELDS:
                value = (
                    source.get(field)
                    if type(source) is dict
                    else getattr(source, field, None)
                )
                if value is not None:
                    values.setdefault(field, value)
    # Only technical envelope IDs, never task/command bodies or handoff contents.
    payload = values.get("payload")
    if type(payload) is dict:
        for key in ("collet_id", "task_id", "attempt_id"):
            if key in payload:
                values.setdefault(key, payload[key])
    return {
        key: (
            value[:16384]
            if key == "assistant_result" and type(value) is str
            else value[:128]
            if type(value) is str
            else value
        )
        for key in (*_ID_FIELDS, *_DIAGNOSTIC_FIELDS)
        if type(value := values.get(key)) in (str, int, bool)
    }


def _fields(arguments):
    return json.dumps(
        {**_context.get(), **_field_values(arguments)},
        ensure_ascii=False,
        sort_keys=True,
    )


@contextmanager
def new_runtime_logging():
    """Mark the current proxy-mode chain for new diagnostics."""
    token = _new_runtime.set(True)
    try:
        yield
    finally:
        _new_runtime.reset(token)


def new_runtime_active() -> bool:
    return _new_runtime.get()


def _prefixes():
    if _new_runtime.get():
        return NEW_NORMAL_PREFIX, NEW_ERROR_PREFIX
    return NORMAL_PREFIX, ERROR_PREFIX


def runtime_error_site(error: BaseException) -> str:
    """Locate the failure without serializing a potentially sensitive exception."""
    trace = error.__traceback__
    if trace is None:
        return "unavailable"
    while trace.tb_next is not None:
        trace = trace.tb_next
    return f"{PurePath(trace.tb_frame.f_code.co_filename).name}:{trace.tb_lineno}"


def runtime_error_cause(error: BaseException) -> BaseException:
    """Follow explicit wrapping, bounded against cycles, without reading messages."""
    seen = set()
    while error.__cause__ is not None and id(error) not in seen:
        seen.add(id(error))
        error = error.__cause__
    return error


def runtime_error_reason(error: BaseException) -> str | None:
    """Read an opt-in, code-composed failure reason published by the error chain.

    Only exception types that expose a ``collab_reason`` attribute participate:
    such types guarantee their reason is code-composed diagnostic text (status
    codes, enumerated operation names), never provider reply or input text.
    Unmarked provider exceptions keep their message text out of the log.
    """
    seen: set[int] = set()
    while isinstance(error, BaseException) and id(error) not in seen:
        seen.add(id(error))
        reason = getattr(error, "collab_reason", None)
        if isinstance(reason, str) and reason.strip():
            return " ".join(reason.split())[:256]
        error = error.__cause__
    return None


def _reason_suffix(error: BaseException) -> str:
    reason = runtime_error_reason(error)
    return f" error_reason={reason}" if reason else ""


def runtime_event(operation: str, /, **identities):
    """Emit a payload-free progression/selection summary in the current span."""
    normal_prefix, _ = _prefixes()
    logger.info("%s%s fields=%s", normal_prefix, operation, _fields(identities))


def runtime_failure(
    operation: str,
    error: BaseException | None = None,
    /,
    *,
    recoverable: bool = False,
    **identities,
):
    """Log a rejected prerequisite or handled failure using safe reason codes."""
    log = logger.warning if recoverable else logger.error
    _, error_prefix = _prefixes()
    if error is None:
        log("%s%s fields=%s", error_prefix, operation, _fields(identities))
    else:
        cause = runtime_error_cause(error)
        log(
            "%s%s error_type=%s error_site=%s cause_type=%s cause_site=%s%s fields=%s",
            error_prefix,
            operation,
            type(error).__name__,
            runtime_error_site(error),
            type(cause).__name__,
            runtime_error_site(cause),
            _reason_suffix(error),
            _fields(identities),
        )


@contextmanager
def runtime_span(
    operation: str, /, *, expected: tuple[type[BaseException], ...] = (), **identities
):
    """Time one boundary call, preserving its result, failure and cancellation.

    Only allowlisted technical identities are emitted. Provider exception text
    and traceback locals are deliberately excluded because they can contain
    input; an exception type may still opt in with a code-composed
    ``collab_reason`` attribute, which is surfaced as ``error_reason``.
    ``expected`` lists domain outcomes the caller serves on purpose; they stay
    rethrown and are logged as normal-level ``state=expected`` diagnostics, not
    error-path noise, while every other failure remains an error.
    """
    values = {**_context.get(), **_field_values(identities)}
    fields = json.dumps(values, ensure_ascii=False, sort_keys=True)
    normal_prefix, error_prefix = _prefixes()
    logger.info("%s%s state=entered fields=%s", normal_prefix, operation, fields)
    start = monotonic()
    token = _context.set(values)
    try:
        yield
    except BaseException as error:
        elapsed_ms = int((monotonic() - start) * 1000)
        cancelled = isinstance(error, asyncio.CancelledError)
        anticipated = not cancelled and isinstance(error, expected)
        log = logger.info if cancelled or anticipated else logger.error
        cause = runtime_error_cause(error)
        log(
            "%s%s state=%s elapsed_ms=%d error_type=%s error_site=%s cause_type=%s cause_site=%s%s fields=%s",
            normal_prefix if cancelled or anticipated else error_prefix,
            operation,
            "cancelled" if cancelled else ("expected" if anticipated else "failed"),
            elapsed_ms,
            type(error).__name__,
            runtime_error_site(error),
            type(cause).__name__,
            runtime_error_site(cause),
            _reason_suffix(error),
            fields,
        )
        raise
    else:
        logger.info(
            "%s%s state=returned elapsed_ms=%d fields=%s",
            normal_prefix,
            operation,
            int((monotonic() - start) * 1000),
            fields,
        )
    finally:
        _context.reset(token)


def runtime_logged(function=None, /, *, expected: tuple[type[BaseException], ...] = ()):
    """Log sync/async entrypoints without changing their invocation contract.

    Used bare (``@runtime_logged``) it reports every failure as an error; with
    ``expected`` it classifies the listed rethrown domain outcomes as
    normal-level ``state=expected`` diagnostics instead, mirroring how
    cancellation is reported separately from failures.
    """

    def decorate(function):
        parameters = signature(function)

        def identities(args, kwargs):
            return {
                key: value
                for key, value in parameters.bind(*args, **kwargs).arguments.items()
                if key != "expected" and key not in _DIAGNOSTIC_FIELDS
            }

        if iscoroutinefunction(function):

            @wraps(function)
            async def async_call(*args, **kwargs):
                with runtime_span(
                    function.__qualname__,
                    expected=expected,
                    **identities(args, kwargs),
                ):
                    return await function(*args, **kwargs)

            return async_call

        @wraps(function)
        def sync_call(*args, **kwargs):
            with runtime_span(
                function.__qualname__,
                expected=expected,
                **identities(args, kwargs),
            ):
                return function(*args, **kwargs)

        return sync_call

    if function is None:
        return decorate

    return decorate(function)


def runtime_logged_new(function):
    """Log an entrypoint as part of the proxy-mode diagnostics chain."""
    logged = runtime_logged(function)

    if iscoroutinefunction(function):

        @wraps(function)
        async def async_call(*args, **kwargs):
            with new_runtime_logging():
                return await logged(*args, **kwargs)

        return async_call

    @wraps(function)
    def sync_call(*args, **kwargs):
        with new_runtime_logging():
            return logged(*args, **kwargs)

    return sync_call
