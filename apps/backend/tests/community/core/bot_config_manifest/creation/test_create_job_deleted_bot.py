"""A bot deleted while its creation job is still running.

Deletion is a soft update, and the live lookup the job routes on filters
deleted rows — so a bot that was created and then deleted reads exactly like
one that was never created. Creating it again cannot work: the deleted row
still holds the bot table's unique key, so every attempt raises a duplicate
entry, and a raising handler is retried until the queue's deadline.

The fakes model that key: completion raises once a row — live or deleted —
exists for the id, which is what the real insert does.
"""
from __future__ import annotations

import pytest

from agentclaw.community.core.apply_engine.delivery import CreationSequence
from agentclaw.community.core.apply_engine.outcomes import ApplyStatus
from agentclaw.community.core.bot_config_manifest.create_job import (
    BOT_COULD_NOT_BE_PROVISIONED,
    BOT_DELETED_DURING_CREATION,
    BotCreateWithManifestHandler,
)
from agentclaw.community.core.bot_config_manifest.creation import (
    CREATE_PRE_CONTAINER_TRIGGER,
)
from agentclaw.community.core.bot_management.creation_source import (
    validate_creation_source,
)
from agentclaw.community.core.task_queue.types import Complete, Fail, Reschedule

from .test_create_job import (
    _Applies,
    _Bots,
    _GrantSweep,
    _Passport,
    _PAYLOAD,
    _RecordingBotService,
    _RecordingSeam,
    _Relationships,
    _Report,
    _TECLAW_PAYLOAD,
)


class _DuplicateEntry(RuntimeError):
    """The insert's answer when the id already has a row, deleted or not."""


def _creation(*, discard_succeeds=True, first_write_raises=None):
    applies = _Applies()
    seam = _RecordingSeam(applies, discard_succeeds=discard_succeeds)
    bots = _Bots()
    sweep = _GrantSweep()
    writes: list[dict] = []
    pending_failure = [first_write_raises]

    def complete(payload, **kwargs):
        writes.append(kwargs)
        if pending_failure[0] is not None:
            failure, pending_failure[0] = pending_failure[0], None
            raise failure
        if bots.record is not None:
            raise _DuplicateEntry("duplicate entry for the bot table's unique key")
        bots.record = {
            "bot_id": "b_1", "entity_id": "u_owner", "owner_id": "u_owner",
            "status": "PENDING", "binding_id": None,
            "ext": {"passport": {"agent_code": "agent-b1", "status": "ISSUED"}},
        }

    service = _RecordingBotService(bots)
    handler = BotCreateWithManifestHandler(
        validate_creation_spec=validate_creation_source,
        manifest_seam_provider=lambda: seam,
        apply_service_provider=lambda: applies,
        bot_repository_provider=lambda: bots,
        complete_authorization=complete,
        passport_plugin_provider=lambda: _Passport("ISSUED"),
        bot_service_provider=lambda: service,
        auth_relationship_provider=lambda: _Relationships(),
        creation_sequence=lambda engine: (
            CreationSequence.RECORD_APPLY_PROVISION
            if engine == "teclaw"
            else CreationSequence.CREATE_BETWEEN_PHASES
        ),
        grant_sweep_provider=lambda: sweep,
    )
    return handler, applies, seam, bots, writes, service, sweep


def _create_between_phases(handler, applies, payload):
    """Drive a creation to the point where the bot record exists."""
    assert isinstance(handler.handle(payload), Reschedule)  # the phase starts
    applies.latest = _Report(CREATE_PRE_CONTAINER_TRIGGER, ApplyStatus.SUCCEEDED)
    assert isinstance(handler.handle(payload), Reschedule)  # the bot is written


def test_a_bot_deleted_mid_creation_ends_the_job_without_creating_it_again():
    handler, applies, seam, bots, writes, _service, sweep = _creation()
    payload = dict(_PAYLOAD)
    _create_between_phases(handler, applies, payload)
    assert len(writes) == 1 and bots.record is not None

    bots.soft_delete()
    outcome = handler.handle(payload)

    assert isinstance(outcome, Fail)
    assert outcome.error == (
        f"{BOT_COULD_NOT_BE_PROVISIONED}: {BOT_DELETED_DURING_CREATION}"
    ), "outside the prefix the poll would report a declined authorization"
    assert len(writes) == 1, "the deleted row holds the unique key; never re-create"
    assert seam.pre_container_calls == 1, "nor restart the phase for a deleted bot"
    assert seam.discard_kwargs == [
        {"entity_id": "u_owner", "bot_id": "b_1", "owner_id": None}
    ]
    assert sweep.swept == [("b_1", "u_owner")]


def test_a_reclaimed_job_gives_the_same_answer_for_a_deleted_bot():
    """At-least-once: the invocation after the terminal one must not create either."""
    handler, applies, _seam, bots, writes, _service, _sweep = _creation()
    payload = dict(_PAYLOAD)
    _create_between_phases(handler, applies, payload)
    bots.soft_delete()

    assert isinstance(handler.handle(payload), Fail)
    assert isinstance(handler.handle(payload), Fail)
    assert len(writes) == 1


def test_a_deleted_bot_whose_cleanup_did_not_land_is_retried_but_never_recreated():
    handler, applies, seam, bots, writes, _service, _sweep = _creation(
        discard_succeeds=False
    )
    payload = dict(_PAYLOAD)
    _create_between_phases(handler, applies, payload)
    bots.soft_delete()

    assert isinstance(handler.handle(payload), Reschedule)
    seam.discard_succeeds = True
    assert isinstance(handler.handle(payload), Fail)
    assert seam.discards == 2 and len(writes) == 1


def test_a_record_deleted_before_provisioning_is_not_provisioned_or_rewritten():
    """``RECORD_APPLY_PROVISION``: the record is written first, then deleted."""
    handler, _applies, seam, bots, writes, service, _sweep = _creation()
    payload = dict(_TECLAW_PAYLOAD)
    assert isinstance(handler.handle(payload), Reschedule)  # the record is written
    assert writes == [{"provision": False}]

    bots.soft_delete()
    outcome = handler.handle(payload)

    assert isinstance(outcome, Fail)
    assert outcome.error.startswith(BOT_COULD_NOT_BE_PROVISIONED)
    assert writes == [{"provision": False}] and service.calls == []
    assert seam.discard_kwargs == [
        {"entity_id": "u_owner", "bot_id": "b_1", "owner_id": "u_owner"}
    ]


def test_a_bot_not_created_yet_is_still_created_after_a_failed_first_write():
    """The other reading of "no live bot": nothing was ever written.

    A write that raises is the worker's implicit retry, and the retry must
    still create — a job that mistook "not yet" for "deleted" would give up
    on every creation whose first write hit a transient refusal.
    """
    busy = RuntimeError("a concurrent creation holds the lock")
    handler, applies, seam, bots, writes, _service, sweep = _creation(
        first_write_raises=busy
    )
    payload = dict(_PAYLOAD)
    assert isinstance(handler.handle(payload), Reschedule)
    applies.latest = _Report(CREATE_PRE_CONTAINER_TRIGGER, ApplyStatus.SUCCEEDED)
    with pytest.raises(RuntimeError, match="holds the lock"):
        handler.handle(payload)
    assert bots.record is None

    assert isinstance(handler.handle(payload), Reschedule)
    assert len(writes) == 2 and bots.record is not None
    assert seam.discards == 0 and sweep.swept == []

    bots.record = {**bots.record, "status": "ACTIVE"}
    assert isinstance(handler.handle(payload), Complete)
