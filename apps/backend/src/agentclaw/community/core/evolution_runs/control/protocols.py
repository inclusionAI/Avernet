"""Authenticated mounted-run control plane. No request can choose its own actor."""

from dataclasses import dataclass
from enum import Enum, auto
from typing import Protocol, runtime_checkable

from .releases import Release


@dataclass(frozen=True)
class Actor:
    tenant: str
    owner: str


class Failure(Enum):
    INVALID = auto()
    DENIED = auto()
    MISSING = auto()
    CONFLICT = auto()
    STALE = auto()
    TOO_LARGE = auto()
    UNAVAILABLE = auto()


class Rejected(Exception):
    def __init__(self, failure: Failure, code: str):
        super().__init__(code)
        self.failure, self.code = failure, code


class ReleaseStore(Protocol):
    """Trusted, environment-scoped registry and immutable run objects."""

    @property
    def root(self) -> str: ...
    def read(self, key: str) -> bytes | None: ...
    def create(self, key: str, data: bytes) -> None: ...
    def replace(self, key: str, data: bytes) -> bool: ...
    def keys(self, prefix: str, limit: int) -> list[str]: ...
    def resolve(self, ref: str, digest: str | None = None) -> Release | None: ...
    def activate(self, ref: str, digest: str) -> Release: ...


class MountRuntime(Protocol):
    """Deployment-specific operations required by the control service."""

    @property
    def registry(self) -> ReleaseStore: ...
    def pin(self, value: str) -> str: ...
    def stage(
        self, body: dict, files: dict, protocol: str, base: Release | None
    ) -> tuple[Release, dict[str, bytes]]: ...
    def validate_prompt(
        self, scope: str, params: dict, bot_id: str, operator: str, allowlist: list[str]
    ) -> None: ...
    def payload(self, **kwargs) -> dict: ...


@runtime_checkable
class RuntimeDigest(Protocol):
    """Optional host SDK selection independent of the strategy template."""

    def runtime_digest(self, fallback: str) -> str: ...


@runtime_checkable
class RoundJournal(Protocol):
    """A successor must be scheduled atomically with its parent's completion."""

    def complete_and_enqueue(
        self, row: dict, payload: dict, child: dict, seconds: int
    ) -> dict: ...


@runtime_checkable
class DraftJournal(Protocol):
    """Fence a post-review receipt against the observed completed run."""

    def record_delivery(self, row: dict, receipt: dict | None) -> dict: ...


@runtime_checkable
class RsiControl(Protocol):
    def execute_mounted_request(
        self,
        actor: Actor,
        operation: str,
        ids: dict,
        query: dict,
        body: dict,
        files: dict[str, tuple[str, bytes]],
        key: str,
        etag: str,
    ) -> dict:
        """Process a single authenticated RSI request."""
        ...
