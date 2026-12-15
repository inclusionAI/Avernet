from __future__ import annotations

from typing import Any, Protocol

from secbaas.community.api.a2a import A2aTarget


class A2aTargetResolver(Protocol):
    """Resolve a bot_id into a concrete downstream A2A endpoint."""

    async def resolve(
        self,
        bot_id: str,
        *,
        session_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> A2aTarget: ...
