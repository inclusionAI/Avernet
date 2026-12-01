"""Bounded, payload-free diagnostics shared by the Method runtime entrypoints."""

import asyncio
from functools import wraps
from inspect import iscoroutinefunction, signature
import json
from pathlib import PurePath
from time import monotonic

from agentclaw.community.log import get_logger

logger = get_logger()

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
    for key in ("intent", "report", "context", "event", "route", "command"):
        source = values.get(key)
        if source is not None:
            if key == "intent" and type(source) is dict:
                values["intent_id"] = source.get("id")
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


def runtime_logged(function):
    """Log entry/return/failure without changing results, exceptions or cancellation.

    Error text may contain an Agent response or caller body. Record the exception
    class and innermost code location instead; never stringify the exception.
    """
    parameters = signature(function)

    def started(args, kwargs):
        fields = _fields(parameters.bind(*args, **kwargs).arguments)
        logger.info(
            "CONTEXT_COLLAB， %s state=entered fields=%s", function.__qualname__, fields
        )
        return fields, monotonic()

    def finished(fields, start, error=None):
        elapsed_ms = int((monotonic() - start) * 1000)
        if error is None:
            logger.info(
                "CONTEXT_COLLAB， %s state=returned elapsed_ms=%d fields=%s",
                function.__qualname__,
                elapsed_ms,
                fields,
            )
        else:
            site = runtime_error_site(error)
            logger.info(
                "CONTEXT_COLLAB， %s state=%s elapsed_ms=%d error_type=%s error_site=%s fields=%s",
                function.__qualname__,
                "cancelled" if isinstance(error, asyncio.CancelledError) else "failed",
                elapsed_ms,
                type(error).__name__,
                site,
                fields,
            )

    if iscoroutinefunction(function):

        @wraps(function)
        async def async_call(*args, **kwargs):
            fields, start = started(args, kwargs)
            try:
                result = await function(*args, **kwargs)
            except BaseException as error:
                finished(fields, start, error)
                raise
            finished(fields, start)
            return result

        return async_call

    @wraps(function)
    def sync_call(*args, **kwargs):
        fields, start = started(args, kwargs)
        try:
            result = function(*args, **kwargs)
        except BaseException as error:
            finished(fields, start, error)
            raise
        finished(fields, start)
        return result

    return sync_call
