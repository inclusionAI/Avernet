"""Service API Protocol for caller container instance lifecycle."""
from __future__ import annotations

from typing import Any, Dict, Optional, Protocol, runtime_checkable


@runtime_checkable
class ExpertChatInstanceServiceProtocol(Protocol):
    """Service API for per-caller BaaS container instance management.

    IAM credentials, when supplied for the Caller, are installed after successful provisioning.
    """

    async def get_caller_instance_status(
        self, *, user_id: str, bot_id: str, owner_id: str,
    ) -> Dict[str, bool]:
        """Read an authorized subject's registered Caller and current health.

        The caller must already have authorized Bot chat access. Resolve the
        real Bot owner before ledger lookup. A nonempty registered bot_uuid
        means exists, including after release; alive requires a current healthy
        ACTIVE device. Never provision, revive, poll publication or write rows.
        Provider query failures propagate instead of returning false booleans.
        """
        ...

    async def get_application_caller_connection(
        self,
        *,
        user_id: str,
        bot_id: str,
        owner_id: str,
        force_upgrade: bool = False,
    ) -> Dict[str, Any]:
        """Allow authenticated BaaS to create or operate a caller instance.

        The HTTP caller must authenticate BaaS and establish the server default
        tenant before repository access. Require a Bot in that tenant. No grant or owner/public/member access is required:
        BaaS may target another user's instance even on a private Bot.
        The usual lifecycle includes first-time provisioning, reuse, upgrade
        and polling. Raise ChatPermissionError when the Bot does not exist;
        otherwise return the same instance/connection/need_poll dictionary as
        get_caller_connection. Existing lifecycle errors propagate unchanged.
        """
        ...

    async def get_authorized_caller_connection(
        self,
        *,
        operator_id: str,
        user_id: str,
        bot_id: str,
        owner_id: str,
        is_super_admin: bool,
        force_upgrade: bool = False,
        iam_token: str | None = None,
    ) -> Dict[str, Any]:
        """Authorize an actor before entering caller lifecycle operations."""
        ...

    def get_existing_caller_instance(
        self, user_id: str, bot_id: str, owner_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Read an existing exact-subject record or None without lifecycle side effects."""
        ...

    async def refresh_existing_caller_instance(
        self, user_id: str, bot_id: str, owner_id: str,
        iam_token: str | None = None,
    ) -> Dict[str, Any] | None:
        """Reconcile only the registered in-flight publication; never allocate or upgrade."""
        ...

    async def recover_existing_caller_instance(
        self, *, user_id: str, bot_id: str, owner_id: str, poll: bool,
        iam_token: str | None = None,
    ) -> bool:
        """Recover or reconcile an already-authorized existing Caller."""
        ...

    async def get_caller_connection(
        self,
        user_id: str,
        bot_id: str,
        owner_id: str,
        force_upgrade: bool = False,
        iam_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Return the caller's container connection info.

        Args:
            user_id: The caller's user ID.
            bot_id: The bot ID.
            owner_id: The bot owner's ID.
            force_upgrade: If True, skip version check and force create/upgrade.
            iam_token: IAM token for installing the Caller's runtime credential.

        Returns:
            Dict with keys:
                - instance: The instance record from the database.
                - connection: WebSocket connection info (when need_poll=False).
                - need_poll: Whether the caller should poll for container ready.

        Raises:
            BotNotPublishedError: No success publish order for the service bot.
            ConnectionError: BaaS lifecycle or device resolution failure.
        """
        ...