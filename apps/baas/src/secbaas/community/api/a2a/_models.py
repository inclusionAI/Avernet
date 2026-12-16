from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class A2aGatewayRequest:
    """One inbound A2A task after transport envelope decoding.

    ``task_id`` is protocol correlation data supplied by the transport.  BaaS
    does not use it as a persistence primary key; the run dispatcher always
    generates its own run/task ID and retains this value as metadata.
    """

    tenant: str
    task_id: str
    context_id: str
    message: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class A2aGatewayResult:
    """Projection of a completed A2A task produced by BaaS."""

    text: str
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

    ``task_id`` is the external protocol task ID; the corresponding BaaS run
    is addressed by ``run_id`` internally.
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

    ``run_id`` is BaaS-owned; ``task_id`` is the external protocol task ID.
    """

    run_id: str
    task_id: str
    context_id: str
    bot_id: str
