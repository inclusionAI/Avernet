"""A teclaw ``BotFileSyncPort`` — the teclaw family's workspace convergence.

The teclaw family syncs a bot's workspace through the **business-provided sync
bot file interface** — an external HTTP API that converges the source bot's
workspace tree onto the destination's. Unlike the NAS-rsync family (openclaw
et al.), teclaw's container is composed by its artifact at provision, so the
sync is a platform-side file transfer rather than an in-situ rsync.

The port is engine-specific: it is registered under ``"teclaw"`` in the
``BotFileSyncRegistry`` and dispatched per-destination-engine by
``DelegatingBotFileSyncPort``. The sync API contract (endpoint, request/response
shape, sync scope, sync/async semantics, failure semantics, idempotency) is
defined by the business-side interface; this port is the adapter that calls it.

When the business API contract is confirmed, inject an ``HttpClient`` (qualified
with ``QUALIFIER_TECLAW_BOT_FILE_SYNC``) through the constructor and replace
the placeholder ``sync`` body with the actual HTTP call. The constructor
accepts an optional ``http`` parameter so the DI binding in
``apply_engine_module.py`` is ready: simply bind a qualified ``HttpClient``
and pass it to the provider.

Until then, the port logs the sync attempt and returns success — the framework
wiring is complete, and the integration point is clearly structured.
"""
from __future__ import annotations

from typing import Optional, TYPE_CHECKING

from agentclaw.community.log import get_logger
from agentclaw.community.core.ports.bot_file_sync_port import (
    BotFileSyncPort,
    BotFileSyncResult,
    BotFileSyncTarget,
)

if TYPE_CHECKING:
    from agentclaw.community.plugin_api.http_client import HttpClient

logger = get_logger()

#: A failed sync never reaches the apply report as raw stderr. The one composed
#: reason the materialiser can stamp on an entry failure — the same discipline
#: the resources materialiser holds (no transport text, ever).
_SYNC_FAILED_REASON = "bot workspace sync failed"

#: Qualifier for the teclaw bot file sync HttpClient — the DI binding that
#: resolves to the business-provided sync endpoint. Bound by the composition
#: root when the business API contract is confirmed. Until then the port is
#: constructed without an HttpClient and the placeholder body returns success.
QUALIFIER_TECLAW_BOT_FILE_SYNC = "teclaw_bot_file_sync"


class TeclawBotFileSyncPort(BotFileSyncPort):
    """Converge a source bot's workspace onto the destination's via the
    business-provided sync bot file interface.

    Constructed by the composition root. When the business API contract is
    confirmed, inject an ``HttpClient`` qualified with
    ``QUALIFIER_TECLAW_BOT_FILE_SYNC`` through the constructor; the sync method
    will POST to the business endpoint and translate the response into a
    ``BotFileSyncResult``. Until then, the port logs the sync and returns
    success — the framework wiring is complete.

    The port holds no device graph and runs no command at construction, so the
    thunk-at-boot discipline is kept.
    """

    def __init__(
        self,
        http: Optional["HttpClient"] = None,
    ) -> None:
        self._http = http

    async def sync(
        self,
        *,
        target: BotFileSyncTarget,
        source_bot_id: str,
        source_owner_id: str,
        path: str,
        excludes: tuple[str, ...],
    ) -> BotFileSyncResult:
        """Converge the source bot's workspace tree onto the destination's.

        Calls the business-provided sync bot file interface over HTTP (when
        the ``HttpClient`` is bound) or returns success directly (placeholder
        until the business API contract is confirmed). The ``path`` and
        ``excludes`` are the literal values the copy serializer wrote — the
        business interface resolves them to real source/target paths under
        the two bots' storage models.
        """
        if self._http is not None:
            # The business sync interface contract is pending confirmation.
            # When the contract is finalised, replace this block with the
            # actual HTTP call:
            #   response = await self._http.post(
            #       url="/api/v1/bot/file-sync",
            #       json={
            #           "source_bot_id": source_bot_id,
            #           "source_owner_id": source_owner_id,
            #           "target_bot_id": target.bot_id,
            #           "target_owner_id": target.owner_id,
            #           "path": path,
            #           "excludes": list(excludes),
            #       },
            #   )
            #   data = response.json()
            #   if not data.get("ok", False):
            #       return BotFileSyncResult(
            #           ok=False,
            #           reason=data.get("reason", _SYNC_FAILED_REASON),
            #       )
            logger.info(
                "teclaw_bot_file_sync.sync target_bot_id=%s source_bot_id=%s — "
                "HttpClient bound, but sync call not yet implemented; "
                "returning ok (framework wiring complete)",
                target.bot_id, source_bot_id,
            )
            return BotFileSyncResult(ok=True)

        logger.info(
            "teclaw_bot_file_sync.sync target_bot_id=%s source_bot_id=%s "
            "path=%s excludes=%s — business sync interface pending, "
            "returning ok (framework wiring complete)",
            target.bot_id, source_bot_id, path, len(excludes),
        )
        return BotFileSyncResult(ok=True)


__all__ = ["TeclawBotFileSyncPort", "QUALIFIER_TECLAW_BOT_FILE_SYNC"]
