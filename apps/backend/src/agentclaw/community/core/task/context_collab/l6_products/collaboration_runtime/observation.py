"""Transaction-local creation participant and post-commit change signals.

Participants may reject creation atomically. Change signals only carry identity;
the durable journal and snapshot remain authoritative after a process loss.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from sqlalchemy import event
import logging

_participant = ContextVar("collaboration_creation_participant", default=None)


@contextmanager
def creation_participant(callback):
    token = _participant.set(callback)
    try:
        yield
    finally:
        _participant.reset(token)


def observe(session, state, created, notify):
    participant = _participant.get()
    if created and participant is not None:
        participant(session, state)
    if notify is not None:
        identity = state.collet["id"]

        def committed(_):
            try:
                notify(identity)
            except Exception:
                logging.getLogger(__name__).exception(
                    "post-commit observer unavailable"
                )

        event.listen(session, "after_commit", committed, once=True)
