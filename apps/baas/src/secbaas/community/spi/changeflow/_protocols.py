from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol


class PublishCtx:
    """Context for the register hook (online publish creation).

    Carries raw BaaS publish-domain facts: the publish identity tuple, the bot
    identity, the frozen release plan (raw batch rows) and the declared
    initiator. ``batches`` is a list of ``{"batch_index": int (0-based),
    "stage": str (raw PublishStage key), "targets": [device_uuid]}`` entries.
    The observer maps these onto its own wire protocol and derives any
    protocol-specific identifiers (revision, candidate_version, …) itself.

    Observe-only — the observer MUST NOT block the publish even if it is
    unreachable.
    """

    __slots__ = (
        "publish_id",
        "tenant",
        "env",
        "publish_type",
        "bot_id",
        "bot_name",
        "instance_count",
        "operator",
        "last_publish_id",
        "batches",
    )

    def __init__(
        self,
        *,
        publish_id: int,
        tenant: str,
        env: str,
        publish_type: str,
        bot_id: int,
        bot_name: str | None,
        instance_count: int,
        operator: str,
        last_publish_id: int | None,
        batches: list[dict[str, Any]],
    ) -> None:
        self.publish_id = publish_id
        self.tenant = tenant
        self.env = env
        self.publish_type = publish_type
        self.bot_id = bot_id
        self.bot_name = bot_name
        self.instance_count = instance_count
        self.operator = operator
        self.last_publish_id = last_publish_id
        self.batches = batches


class BatchCtx:
    """Context for the pre-check and batch-result hooks (per batch).

    Carries raw BaaS values: ``stage`` is the batch's raw PublishStage key,
    ``batch_index`` is 0-based, ``outcome`` is a raw BatchStatus value, and
    ``device_states[].state`` is a raw PublishRecordResult value. ``change_id``
    is the observer correlation id persisted after register (None ⇒ the later
    hooks skip themselves). ``outcome`` and ``device_states`` are meaningful
    for the batch-result hook.
    """

    __slots__ = (
        "publish_id",
        "change_id",
        "stage",
        "batch_index",
        "targets",
        "bot_name",
        "outcome",
        "device_states",
        "error",
        "occurred_at",
    )

    def __init__(
        self,
        *,
        publish_id: int,
        change_id: str | None,
        stage: str,
        batch_index: int,
        targets: list[str],
        bot_name: str | None = None,
        outcome: str | None = None,
        device_states: list[dict[str, Any]] | None = None,
        error: str | None = None,
        occurred_at: datetime | None = None,
    ) -> None:
        self.publish_id = publish_id
        self.change_id = change_id
        self.stage = stage
        self.batch_index = batch_index
        self.targets = targets
        self.bot_name = bot_name
        self.outcome = outcome
        self.device_states = device_states
        self.error = error
        self.occurred_at = occurred_at


class TerminalCtx:
    """Context for the publish-terminal hook (publish reaches a terminal state).

    ``outcome`` is a raw PublishStatus value; the observer maps it onto its
    wire protocol. ``change_id`` is the observer correlation id persisted after
    register (None ⇒ the terminal hook skips itself).
    """

    __slots__ = ("publish_id", "change_id", "outcome", "reason", "occurred_at")

    def __init__(
        self,
        *,
        publish_id: int,
        change_id: str | None,
        outcome: str,
        reason: str | None = None,
        occurred_at: datetime | None = None,
    ) -> None:
        self.publish_id = publish_id
        self.change_id = change_id
        self.outcome = outcome
        self.reason = reason
        self.occurred_at = occurred_at


class ChangeFlowObserver(Protocol):
    """Observe-only integration hook for the BaaS publish lifecycle.

    The community publish service calls these hooks with raw BaaS-domain facts
    on the ctx. The observer owns any protocol-specific mapping. Observe-only —
    the observer MUST NOT block the publish even if it is unreachable.

    Implementations:
    - NoopChangeFlowObserver: community no-op (OSS purity, Rule 20/21).
    - ProdChangeFlowObserver: enterprise overlay, real HTTP via the new
      gateway with AK/SK signing + Mist-stored credentials.
    """

    async def on_register(self, ctx: PublishCtx) -> str | None:
        """Called when an online publish is created.

        Returns the ChangeFlow change_id on success (persisted by the caller
        into ``baas_publish.extra_config["cf"]["change_id"]``); returns None on
        failure — the caller then skips subsequent batch/terminal reports for
        this publish and alerts, without blocking the publish.
        """
        ...

    async def on_pre_check(self, ctx: BatchCtx) -> None:
        """Called before each batch goes live (advisory, fire-and-forget)."""
        ...

    async def on_batch_result(self, ctx: BatchCtx) -> None:
        """Called when a batch reaches a terminal status (succeeded/failed)."""
        ...

    async def on_publish_terminal(self, ctx: TerminalCtx) -> None:
        """Called when the publish reaches a terminal state."""
        ...
