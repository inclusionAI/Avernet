"""ClaudeCodeSessionPort — native port for session operations.

Sessions are pooled (client + relay), so port methods take
``token: str | None = None`` for per-token routing. Returns raw
dicts / list[dict] / bool / None — the adapter builds the core
``Session`` / ``Message`` DTOs.

Relay RPC mapping (teamclaw-aicoding-relay v3 protocol):

==========================  ================================================
Port method                 Relay RPC (method name on the wire)
==========================  ================================================
``sessions_list``           ``sessions.list``
``session_create``          ``sessions.patch``
``session_delete``          ``sessions.delete``
``session_reset``           ``sessions.reset``
``session_get_history``     ``chat.history``
``session_clear``           ``sessions.reset`` (alias semantics)
==========================  ================================================

In-band error convention for ``session_reset`` / ``session_clear``:

  success  -> ``{"success": True,  "payload": <dict>}``
  failure  -> ``{"success": False, "error":   {"code": ..., "message": ...}}``
"""
from __future__ import annotations

from typing import Protocol


class ClaudeCodeSessionPort(Protocol):
    """Native session operations over the claude_code gateway (vendored Node relay)."""

    async def sessions_list(
        self,
        token: str | None = None,
        offset: int = 0,
        limit: int = 50,
        agent_id: str | None = None,
        session_key: str | None = None,
        source: str | None = None,
        user_id: str | None = None,
        q: str | None = None,
        match_mode: str = "substring",
    ) -> list[dict]:
        """Call ``sessions.list`` and return raw session dicts.

        ``agent_id`` filtering and exact, non-blank ``session_key`` filtering
        are applied locally before pagination. Raises ``RuntimeError`` on
        gateway errors or malformed payloads; transport/RPC failures propagate.

        Args:
            token: MCP token for per-token pool routing; None -> default client.
            offset: Pagination offset (0-based).
            limit: Page size (default 50).
            agent_id: Optional agent filter.
            session_key: Optional exact session-key filter; blank values are ignored.
            source: Optional gateway source filter.
            user_id: User id forwarded with a source filter.
            q: Optional fuzzy name pattern matched against title and session key.
            match_mode: One of ``substring`` / ``prefix`` / ``suffix``.

        Returns:
            List of raw session dicts after local filtering and pagination.
        """
        ...

    async def sessions_batch_delete(
        self,
        token: str | None = None,
        user_id: str = "",
        agent_id: str = "",
        query: str | None = None,
        match_mode: str = "substring",
        keys: list[str] | None = None,
        dry_run: bool = True,
        max_deletes: int = 100,
    ) -> dict:
        """Preview or execute fuzzy-name bulk cleanup via ``sessions.batchDelete``.

        ``user_id`` / ``agent_id`` are mandatory caller identity; the gateway
        refuses the call without them and only deletes sessions in that scope.

        Returns the gateway summary dict. ``dry_run`` defaults to True; a
        caller must pass ``dry_run=False`` to actually delete sessions.
        """
        ...

    async def session_create(
        self,
        key: str,
        label: str | None = None,
        model: str | None = None,
        cwd: str | None = None,
        token: str | None = None,
    ) -> dict:
        """Call ``sessions.patch`` to create a new session.

        Args:
            key: Pre-composed session key.
            label: Optional session label.
            model: Optional model id override.
            cwd: Optional working directory for the Claude subprocess.
            token: MCP token for per-token pool routing; None -> default client.

        Returns:
            Raw session dict as created by the relay.

        Raises:
            RuntimeError: On gateway error.
        """
        ...

    async def session_delete(
        self,
        key: str,
        token: str | None = None,
    ) -> bool:
        """Call ``sessions.delete``; return True on success, False on error.

        Args:
            key: The session key to delete.
            token: MCP token for per-token pool routing; None -> default client.
        """
        ...

    async def session_reset(
        self,
        key: str,
        token: str | None = None,
    ) -> dict:
        """Call ``sessions.reset`` to reset a session; return the in-band dict.

        Always returns a dict — never raises:

          ``{"success": True,  "payload": <dict>}``
          ``{"success": False, "error":   {"code": ..., "message": ...}}``

        Args:
            key: The session key to reset.
            token: MCP token for per-token pool routing; None -> default client.
        """
        ...

    async def session_get_history(
        self,
        key: str,
        limit: int = 100,
        token: str | None = None,
    ) -> list[dict]:
        """Call ``chat.history``; return raw message dicts.

        Returns ``[]`` on gateway error or unexpected payload shape.

        Args:
            key: The session key whose history to fetch.
            limit: Maximum number of messages (default 100).
            token: MCP token for per-token pool routing; None -> default client.
        """
        ...

    async def session_clear(
        self,
        key: str,
        token: str | None = None,
    ) -> dict:
        """Alias of reset/clear semantics via ``sessions.reset``.

        Uses the same in-band ``{success, error, payload}`` shape as
        ``session_reset`` but is a separate method so the adapter can keep
        distinct call sites for "clear" vs "reset" semantics if they diverge.

        Args:
            key: The session key to clear.
            token: MCP token for per-token pool routing; None -> default client.
        """
        ...


__all__ = ["ClaudeCodeSessionPort"]
