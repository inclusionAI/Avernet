"""Read-time display-name enrichment for Todo interaction history.

Historical interaction rows may store a verified user's stable id (or work
number) where a display name belongs. These helpers resolve the staff-directory
nickname at read time, never overwrite a real snapshot, and never use the
requesting viewer's identity. They live outside ``router.py`` so the route
module stays within the repository's 1000-line architecture cap.
"""

from __future__ import annotations

from dataclasses import replace

from fastapi import Request

from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteractionPage,
)
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.staff_dept import StaffDeptPlugin
from agentclaw.community.utils.work_no import normalize_work_no_for_lookup

logger = get_logger()


def staff_dept_reader(request: Request) -> StaffDeptPlugin | None:
    """The staff-directory reader for this app, or ``None`` when not wired."""
    app = request.scope.get("app")
    injector = getattr(getattr(app, "state", None), "injector", None)
    if injector is None:
        return None
    try:
        return injector.get(StaffDeptPlugin)
    except Exception:  # noqa: BLE001 — any resolution failure means "not wired"
        logger.warning(
            "no %s bound; historical interaction names stay unresolved",
            StaffDeptPlugin.__name__,
        )
        return None


def resolve_nickname(reader: StaffDeptPlugin | None, user_id: str) -> str | None:
    """Resolve a display nickname for a stable actor id; failures degrade to None."""
    if reader is None or not user_id:
        return None
    try:
        profile = reader.get_profile_by_work_no(
            work_no=normalize_work_no_for_lookup(user_id)
        )
    except Exception:  # noqa: BLE001 — display enrichment only
        logger.warning(
            "staff profile lookup failed for historical interaction user_id=%s",
            user_id,
            exc_info=True,
        )
        return None
    nickname = (profile.nick_name or "").strip()
    return nickname or None


def is_identity_like_name(value: str | None, actor_id: str | None) -> bool:
    """Whether a stored actor name is really a stable identity, not a display name.

    Product interactions written by the previous sender-name change persisted
    ``caller_user_display_name`` while the gateway only supplied ``username``,
    so historical rows can carry a work number in ``actor_name``. Such a value
    must be treated as "no readable snapshot" so the directory nickname can
    replace it; a genuine stored display name never equals the stable actor id.
    """
    candidate = (value or "").strip()
    identifier = (actor_id or "").strip()
    if not candidate:
        return True
    if not identifier:
        return False
    if candidate == identifier:
        return True
    return normalize_work_no_for_lookup(candidate) == normalize_work_no_for_lookup(
        identifier
    )


def enrich_product_interaction_page(
    page: TodoProductInteractionPage,
    reader: StaffDeptPlugin | None,
) -> TodoProductInteractionPage:
    """Fill identity-like historical actor names without overwriting snapshots."""
    if reader is None:
        return page
    cache: dict[str, str | None] = {}

    def nickname(user_id: str | None) -> str | None:
        if not user_id:
            return None
        if user_id not in cache:
            cache[user_id] = resolve_nickname(reader, user_id)
        return cache[user_id]

    def enrich(record):
        if not is_identity_like_name(record.actor_name, record.actor_id):
            return record
        resolved = nickname(record.actor_id)
        return record if resolved is None else replace(record, actor_name=resolved)

    items = tuple(enrich(item) for item in page.items)
    sessions = tuple(enrich(session) for session in page.timeline.sessions)
    return replace(
        page,
        items=items,
        timeline=replace(page.timeline, sessions=sessions),
    )


def enrich_legacy_interaction_events(events, reader: StaffDeptPlugin | None):
    """Backfill ``payload.author_name`` for historical Human interactions.

    Applies the same identity-like rule as Product interactions so a historical
    work number is replaced by the directory nickname while a real snapshot is
    left untouched. The request body never supplies this value.
    """
    if reader is None:
        return tuple(events)
    cache: dict[str, str | None] = {}
    enriched = []
    for event in events:
        if event.actor_type == "human":
            payload = dict(event.payload)
            if is_identity_like_name(
                str(payload.get("author_name") or ""), event.actor_id
            ):
                actor_id = event.actor_id
                if actor_id not in cache:
                    cache[actor_id] = resolve_nickname(reader, actor_id)
                nickname = cache[actor_id]
                if nickname:
                    payload["author_name"] = nickname
                    enriched.append(replace(event, payload=payload))
                    continue
        enriched.append(event)
    return tuple(enriched)
