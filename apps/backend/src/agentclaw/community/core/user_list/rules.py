"""Subject and Bot scope validation shared by writes and eligibility checks."""
from __future__ import annotations

import json


class MembershipConflictError(ValueError):
    """The existing unique-key collation equates distinct department paths."""


SUBJECT_TYPES = frozenset({"user", "department", "bot"})
RULE_BOT_TYPES = frozenset({"service", "personal", "all"})
ACTUAL_BOT_TYPES = frozenset({"service", "personal"})
BUSINESS_EXT_MAX_LENGTH = 2048


def normalize_department_path(raw_path: str) -> str:
    path = raw_path.strip().rstrip("/")
    if (
        not path
        or len(path) > 1024
        or "*" in path
        or any(not segment.strip() for segment in path.split("/"))
    ):
        raise ValueError("Invalid department path")
    return path


def department_path_candidates(raw_path: str) -> tuple[str, ...]:
    parts = normalize_department_path(raw_path).split("/")
    return tuple("/".join(parts[:index]) for index in range(1, len(parts) + 1))


def department_name_candidates(raw_name: str) -> tuple[str, ...]:
    """Return complete root-to-department name prefixes, never suffixes."""
    name = raw_name.strip()
    parts = name.split("-")
    if not name or len(name) > 1024 or "*" in name or any(not part.strip() for part in parts):
        raise ValueError("Invalid department name")
    return tuple("-".join(parts[:index]) for index in range(1, len(parts) + 1))


def validate_bot_subject_entity_id(raw_id: str) -> str:
    """Validate a bot-scoped allowlist key in ``{bot_id}:{entity_id}`` format."""
    if not isinstance(raw_id, str):
        raise ValueError("Invalid bot subject entity_id")
    value = raw_id.strip()
    if not value or len(value) > 1024 or value != raw_id:
        raise ValueError("Invalid bot subject entity_id")
    bot_part, sep, entity_part = value.partition(":")
    if (
        not sep
        or not bot_part.strip()
        or not entity_part.strip()
        or bot_part != bot_part.strip()
        or entity_part != entity_part.strip()
    ):
        raise ValueError("Invalid bot subject entity_id")
    return value


def format_bot_subject_entity_id(bot_id: str, entity_id: str) -> str:
    """Build and validate a bot-scoped allowlist key from authoritative Bot fields."""
    if not isinstance(bot_id, str) or not isinstance(entity_id, str):
        raise ValueError("Invalid bot subject entity_id")
    if not bot_id or not entity_id or ":" in bot_id:
        raise ValueError("Invalid bot subject entity_id")
    return validate_bot_subject_entity_id(f"{bot_id}:{entity_id}")


def validate_business_ext(raw_ext: str | None) -> str | None:
    """Validate optional JSON-object string stored in ``business_ext``."""
    if raw_ext is None:
        return None
    if not isinstance(raw_ext, str):
        raise ValueError("Invalid business_ext")
    value = raw_ext.strip()
    if not value or len(value) > BUSINESS_EXT_MAX_LENGTH:
        raise ValueError("Invalid business_ext")
    try:
        parsed = json.loads(value)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError("Invalid business_ext JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError("business_ext must be a JSON object")
    return value


def validate_membership(entity_id: str, subject_type: str, bot_type: str) -> str:
    if subject_type not in SUBJECT_TYPES or bot_type not in RULE_BOT_TYPES:
        raise ValueError("Invalid membership subject or Bot type")
    if not entity_id or len(entity_id) > 1024:
        raise ValueError("Invalid membership entity")
    if subject_type == "department":
        return normalize_department_path(entity_id)
    if subject_type == "bot":
        return validate_bot_subject_entity_id(entity_id)
    return entity_id
