from abc import abstractmethod
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

from avernet_evolution.control_contract import EvaluatorCatalog, StrategyCatalog

ReleaseKind = Literal["strategy", "evaluator"]


@dataclass(frozen=True)
class PinnedRelease:
    ref: str
    image: str


@dataclass(frozen=True)
class PluginSelection:
    strategy: PinnedRelease
    evaluator: PinnedRelease


class ReleaseNotFound(Exception):
    """At least one exact version is absent in this tenant and environment."""


class ReleaseConflict(Exception):
    """A different descriptor already owns this immutable ref."""


class ReleaseOutsideScope(Exception):
    """The publisher does not own the release's namespace or image source."""


@runtime_checkable
class EvolutionCatalogServiceProtocol(Protocol):
    @abstractmethod
    def register(
        self,
        tenant: str,
        namespace: str | tuple[str, ...],
        image_prefix: str,
        kind: ReleaseKind,
        payload: dict[str, Any],
    ) -> bool: ...

    @abstractmethod
    def list_strategy_releases(self, tenant: str) -> StrategyCatalog: ...

    @abstractmethod
    def list_evaluator_releases(self, tenant: str) -> EvaluatorCatalog: ...

    @abstractmethod
    def resolve_pair(
        self, tenant: str, strategy: str, evaluator: str
    ) -> PluginSelection:
        """Resolve registered versions, not permission to run them."""
        ...
