"""Layer-neutral, payload-free collaboration entrypoint and Bot-call diagnostics."""

import asyncio
from contextlib import contextmanager
from functools import wraps
from inspect import iscoroutinefunction, signature
import json
from pathlib import PurePath
from time import monotonic

from agentclaw.community.log import get_logger

logger = get_logger()

ERROR_PREFIX = "CONTEXT_COLLAB_ERROR, "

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
)


def _fields(arguments):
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
    return json.dumps(
        {
            key: value[:128] if type(value) is str else value
            for key in _ID_FIELDS
            if type(value := values.get(key)) in (str, int, bool)
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def runtime_error_site(error: BaseException) -> str:
    """Locate the failure without serializing a potentially sensitive exception."""
    trace = error.__traceback__
    if trace is None:
        return "unavailable"
    while trace.tb_next is not None:
        trace = trace.tb_next
    return f"{PurePath(trace.tb_frame.f_code.co_filename).name}:{trace.tb_lineno}"


@contextmanager
def runtime_span(
    operation: str, /, *, expected: tuple[type[BaseException], ...] = (), **identities
):
    """Time one boundary call, preserving its result, failure and cancellation.

    Only allowlisted technical identities are emitted. Provider exception text
    and traceback locals are deliberately excluded because they can contain input.
    ``expected`` lists domain outcomes the caller serves on purpose; they stay
    rethrown and are logged as normal-level ``state=expected`` diagnostics, not
    error-path noise, while every other failure remains an error.
    """
    fields = _fields(identities)
    logger.info("CONTEXT_COLLAB， %s state=entered fields=%s", operation, fields)
    start = monotonic()
    try:
        yield
    except BaseException as error:
        elapsed_ms = int((monotonic() - start) * 1000)
        cancelled = isinstance(error, asyncio.CancelledError)
        anticipated = not cancelled and isinstance(error, expected)
        log = logger.info if cancelled or anticipated else logger.error
        log(
            "%s%s state=%s elapsed_ms=%d error_type=%s error_site=%s fields=%s",
            "CONTEXT_COLLAB， " if cancelled or anticipated else ERROR_PREFIX,
            operation,
            "cancelled" if cancelled else ("expected" if anticipated else "failed"),
            elapsed_ms,
            type(error).__name__,
            runtime_error_site(error),
            fields,
        )
        raise
    else:
        logger.info(
            "CONTEXT_COLLAB， %s state=returned elapsed_ms=%d fields=%s",
            operation,
            int((monotonic() - start) * 1000),
            fields,
        )


def runtime_logged(function=None, /, *, expected: tuple[type[BaseException], ...] = ()):
    """Log sync/async entrypoints without changing their invocation contract.

    Used bare (``@runtime_logged``) it reports every failure as an error; with
    ``expected`` it classifies the listed rethrown domain outcomes as
    normal-level ``state=expected`` diagnostics instead, mirroring how
    cancellation is reported separately from failures.
    """

    def decorate(function):
        parameters = signature(function)

        if iscoroutinefunction(function):

            @wraps(function)
            async def async_call(*args, **kwargs):
                with runtime_span(
                    function.__qualname__,
                    expected=expected,
                    **parameters.bind(*args, **kwargs).arguments,
                ):
                    return await function(*args, **kwargs)

            return async_call

        @wraps(function)
        def sync_call(*args, **kwargs):
            with runtime_span(
                function.__qualname__,
                expected=expected,
                **parameters.bind(*args, **kwargs).arguments,
            ):
                return function(*args, **kwargs)

        return sync_call

    if function is None:
        return decorate

    return decorate(function)
