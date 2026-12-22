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
    """Ten-minute backend loop that persists incremental Product progress."""

    enabled: bool = True
    interval: int = 600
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
class TodoProductCancellationSchedulerConfig:
    """Distributed backend loop that enforces cancelled Product runtimes."""

    enabled: bool = True
    interval: int = 2
    interval_jitter: int = 1
    batch_size: int = 20
    lock_ttl: int = 420


@dataclass(frozen=True)
class TodoGateFailureSchedulerConfig:
    """Distributed backend loop that delivers automated gate replans."""

    enabled: bool = True
    interval: int = 2
    interval_jitter: int = 1
    batch_size: int = 20
    lock_ttl: int = 420


@dataclass(frozen=True)
class TodoBotTeamReviewNotifySchedulerConfig:
    """Distributed loop that notifies configured Bot-team review Bots."""

    enabled: bool = True
    interval: int = 60
    interval_jitter: int = 5
    batch_size: int = 50
    lock_ttl: int = 360


@dataclass(frozen=True)
class TodoProductInteractionRetryConfig:
    """Distributed backend watchdog that expires orphaned interactions."""

    enabled: bool = True
    interval: int = 2
    interval_jitter: int = 1
    batch_size: int = 50
    lock_ttl: int = 120


__all__ = [
    "TodoDimaSourceConfig",
    "TodoSchedulerConfig",
    "TodoAutoImportSchedulerConfig",
    "TodoProgressProjectionConfig",
    "TodoProductInteractionRetryConfig",
    "TodoProductCancellationSchedulerConfig",
    "TodoGateFailureSchedulerConfig",
    "TodoBotTeamReviewNotifySchedulerConfig",
    "TodoStateSyncConfig",
]
