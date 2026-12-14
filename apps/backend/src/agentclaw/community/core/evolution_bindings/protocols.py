from abc import abstractmethod
from typing import Any, Protocol, runtime_checkable


class BindingPreconditionFailed(Exception):
    """Binding was edited by another caller or does not exist at this revision."""


@runtime_checkable
class EvolutionBindingServiceProtocol(Protocol):
    @abstractmethod
    def read_binding_draft(
        self, tenant: str, entity: str, bot: str
    ) -> dict[str, Any]: ...

    @abstractmethod
    def replace_binding_draft(
        self,
        tenant: str,
        entity: str,
        bot: str,
        actor: str,
        etag: str,
        entries: list[dict[str, Any]],
        *,
        allow_native: bool = False,
    ) -> dict[str, Any]: ...
