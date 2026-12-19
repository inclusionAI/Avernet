from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class A2aGatewayRequest:
    """One inbound A2A task after transport envelope decoding.

    For new tasks, ``task_id`` is assigned by the server transport, or empty
    when the dispatcher should generate it. Never take it from caller metadata.
    """

    tenant: str
    task_id: str
    context_id: str
    message: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class A2aGatewayChunk:
    """One incremental projection of a running A2A task produced by BaaS.

    ``text`` carries a downstream text delta.  ``metadata`` carries transport
    annotations that the run executor merges into the terminal projection.
    """

    text: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class A2aTarget:
    """Resolved downstream A2A target for one bot."""

    bot_id: str
    base_url: str
    metadata: dict[str, Any] | None = None


@dataclass(slots=True)
class A2aTaskResult:
    """Terminal result of a BaaS-backed A2A task.

    ``task_id`` is the BaaS run ID.
    """

    task_id: str
    status: str

    text: str = ""
    error: str | None = None


@dataclass(frozen=True)
class A2aGatewayConfig:
    """Deployment-visible A2A gateway configuration."""

    public_base_url: str | None = None


@dataclass(slots=True)
class A2aRunReceipt:
    """Queue receipt returned after an A2A task is accepted by BaaS.

    ``run_id`` and ``task_id`` carry the same server-assigned ID.
    """

    run_id: str
    task_id: str
    context_id: str
    bot_id: str
