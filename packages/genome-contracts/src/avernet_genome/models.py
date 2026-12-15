"""Bot identity carried in offline evaluation assignments."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class BotRef:
    """The bot a registry call is about, with the facts every check needs.

    ``entity_id`` scopes storage. ``owner_id`` preserves the caller's address
    in revision.bot. After a transfer the record's current owner can differ
    from both. Older offline assignments carry only the owner address.
    """

    entity_id: str  #: with ``bot_id``, the bot's identity and the genome tables' key
    bot_id: str  #: the bot's id
    owner_id: str  #: address used for revision.bot
    engine_type: str  #: the engine the bot runs on (``openclaw``, …): a capability axis of the checks
    bot_type: str  #: ``personal`` / ``arca`` / ``desktop`` / ``service`` …: the other capability axis
    entity_type: str = "staff"  #: ``staff`` or ``user``: the identity service's third coordinate for the bot's files
    current_owner_id: str | None = field(default=None, kw_only=True)

    @property
    def mcp_owner_id(self) -> str:
        """The principal for permission checks and personal configuration."""
        return self.current_owner_id or self.owner_id
