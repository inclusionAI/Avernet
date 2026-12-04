"""Auto-reply lifetime is measured from source messages, never local retries."""

from engine.community.kernel.dws_hosting import Turn

MESSAGE_MAX_AGE_MS = 5 * 60 * 1000


def message_is_fresh(created_at_ms: int, now_ms: int) -> bool:
    return 0 < created_at_ms <= now_ms < created_at_ms + MESSAGE_MAX_AGE_MS


def turn_is_fresh(turn: Turn, now_ms: int) -> bool:
    # Once frozen, a newer message must not extend an older message's lifetime.
    return bool(turn.messages) and all(
        message_is_fresh(message.created_at_ms, now_ms) for message in turn.messages
    )
