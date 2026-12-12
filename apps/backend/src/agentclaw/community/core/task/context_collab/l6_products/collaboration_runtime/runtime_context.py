"""Persisted proxy-mode logging context."""

from contextlib import nullcontext

from ...runtime_logging import new_runtime_logging


def new_runtime_logging_for_snapshot(snapshot):
    """Return the logging context matching a persisted Collet mode snapshot."""
    if type(snapshot) is dict and snapshot.get("platform_auto"):
        return new_runtime_logging()
    return nullcontext()
