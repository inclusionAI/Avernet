"""Bot identity carried in offline evaluation assignments."""

from dataclasses import dataclass


@dataclass(frozen=True)
class BotRef:
    """The bot a registry call is about, with the facts every check needs.

    ``entity_id`` + ``bot_id`` identifies the bot (within an env and tenant)
    and is the key every genome table is scoped by. ``owner_id`` is not part
    of that identity: it is the bot's owner as the bot record says
    (``ac_bots.owner_id``), carried here because the platform services
    capture and the spec checks read through (identity files, skills,
    resources, MCP permissions) scope by the owner's user id, and because the
    contract's ``revision.bot`` names the owner. Persisted Bot MCP overrides
    are read by the stable entity id. The caller resolves both
    from the bot record; the registry never derives one from the other.
    """

    entity_id: str  #: with ``bot_id``, the bot's identity and the genome tables' key
    bot_id: str  #: the bot's id
    owner_id: str  #: the owner's user id from the bot record; what the platform services scope by
    engine_type: str  #: the engine the bot runs on (``openclaw``, …): a capability axis of the checks
    bot_type: str  #: ``personal`` / ``arca`` / ``desktop`` / ``service`` …: the other capability axis
    entity_type: str = "staff"  #: ``staff`` or ``user``: the identity service's third coordinate for the bot's files
