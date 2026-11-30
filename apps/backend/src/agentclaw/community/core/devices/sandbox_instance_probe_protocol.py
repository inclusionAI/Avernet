"""Read-only engine observation for a single, already identified sandbox."""

from dataclasses import dataclass
from typing import Literal, Protocol


@dataclass(frozen=True)
class SandboxEngineObservation:
    state: Literal["ready", "alive", "starting", "not_ready", "unknown", "unsupported"]
    reason: str
    engine: (
        Literal["aicoding", "openclaw", "hermes", "claude_code", "deepseek_harness"]
        | None
    ) = None
    source: (
        Literal[
            "aicoding_relay",
            "adapter_readiness",
            "adapter_engine_status",
            "claude_code_gateway",
            "deepseek_runtime_health",
        ]
        | None
    ) = None
    upstream_http_status: int | None = None
    trace_id: str | None = None
    probe_id: str | None = None


class SandboxInstanceProbe(Protocol):
    """Synchronous, in-process probe for trusted Backend callers.

    Callers supply IDs from the current Backend environment. HTTP or other
    external entry points own their own caller authorization.
    """

    def probe(self, *, sandbox_id: str) -> SandboxEngineObservation:
        """Probe only this exact provider ID, including any routing suffix."""
        ...
