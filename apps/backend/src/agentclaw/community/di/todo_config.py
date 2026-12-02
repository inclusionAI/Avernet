"""Typed configuration for the Todo automatic scheduler."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TodoDimaSourceConfig:
    """Deployment-owned headers for the Dima MCP gateway."""

    gateway_referer: str = ""


@dataclass(frozen=True)
class TodoSchedulerConfig:
    enabled: bool = True
    interval: int = 60
    batch_size: int = 50
    jitter: int = 5
    lock_ttl: int = 240
    heartbeat: int = 45


@dataclass(frozen=True)
class TodoAutoImportSchedulerConfig:
    """Five-minute backend loop that only dispatches due scans to Bots."""

    enabled: bool = True
    interval: int = 300
    interval_jitter: int = 3
    batch_size: int = 50
    lock_ttl: int = 240


@dataclass(frozen=True)
class TodoProgressProjectionConfig:
    """Five-minute backend loop that persists incremental Product progress."""

    enabled: bool = True
    interval: int = 300
    interval_jitter: int = 3
    batch_size: int = 50
    lock_ttl: int = 240
    message_limit: int = 200


@dataclass(frozen=True)
class TodoStateSyncConfig:
    """Distributed backend loop that persists Product runtime product state."""

    enabled: bool = True
    interval: int = 60
    interval_jitter: int = 5
    batch_size: int = 50
    lock_ttl: int = 240


@dataclass(frozen=True)
class TodoProductInteractionConfig:
    """Bounded background delivery and timeout recovery for Human interactions."""

    enabled: bool = True
    delivery_timeout_secs: int = 120
    sweep_interval: int = 30
    sweep_batch_size: int = 50
    sweep_lock_ttl: int = 120


__all__ = [
    "TodoDimaSourceConfig",
    "TodoSchedulerConfig",
    "TodoAutoImportSchedulerConfig",
    "TodoProgressProjectionConfig",
    "TodoStateSyncConfig",
    "TodoProductInteractionConfig",
]
