"""Deployment admission only; this is NOT the per-KB auto-authorization switch."""

from dataclasses import dataclass


@dataclass(frozen=True)
class BotKnowledgeLifecycleConfig:
    capture_enabled: bool = False
