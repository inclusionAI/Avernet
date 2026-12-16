from __future__ import annotations

from typing import Any, Protocol


class AsyncCloseable(Protocol):
    """Resource protocol for an asynchronous close method."""

    async def aclose(self) -> None: ...


class AsyncCloseableLifecycle:
    """Lifecycle adapter for services that expose ``aclose()``."""

    def __init__(self, resource: AsyncCloseable | Any) -> None:
        self._resource = resource

    async def start(self) -> None:
        """No-op; closeable resources are initialized by their providers."""

    async def stop(self) -> None:
        aclose = getattr(self._resource, "aclose", None)
        if aclose is None:
            return
        await aclose()
