"""Project-owned Arca sandbox error types.

These replace direct use of arca.model.exceptions in the core layer.
The _arca_sdk.py plugin catches SDK exceptions and re-raises these.
"""


class ArcaSandboxError(RuntimeError):
    """Base exception for Arca sandbox operations."""

    arca_instance_http_status: int | None = None


class ArcaSandboxNotFoundError(ArcaSandboxError):
    """Raised when a sandbox is not found."""


class ArcaSandboxTimeoutError(ArcaSandboxError):
    """Raised when a sandbox operation times out."""


class ArcaSandboxConnectionError(ArcaSandboxError):
    """Authenticated physical evidence confirms this sandbox cannot be connected."""

    def __init__(self, sandbox_id: str) -> None:
        self.sandbox_id = sandbox_id
        super().__init__("ARCA sandbox connection failed")
