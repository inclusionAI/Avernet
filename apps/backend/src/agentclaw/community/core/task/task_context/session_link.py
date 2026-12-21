"""Workbench links from actual task delivery facts, shared by product presentations."""

from urllib.parse import urlencode


def _handoff_target_fact(delivered, planned):
    """Prefer delivery-time facts; before dispatch only planned facts exist."""
    return delivered if delivered is not None else planned


def _target_session_id(delivered, planned) -> str | None:
    for node in (delivered, planned):
        props = getattr(getattr(node, "run_info", None), "extend_props", None) or {}
        value = str(props.get("session_id") or "").strip()
        if value:
            return value
    return None


def _handoff_bot_identity(delivered, planned) -> str | None:
    """Return the complete Bot address usable by the Workbench chat route."""
    for node in (delivered, planned):
        run_info = getattr(node, "run_info", None)
        if run_info is None:
            continue
        mode = getattr(run_info, "run_mode", None)
        props = getattr(run_info, "extend_props", None) or {}
        if mode == "coop_group":
            formation = props.get("pending_group_formation")
            if not isinstance(formation, dict):
                continue
            manager = str(
                formation.get("extend_props", {}).get("manager_bot_id") or ""
            ).strip()
            if manager:
                return manager
            bot_ids = formation.get("bot_ids")
            if isinstance(bot_ids, list) and bot_ids:
                return str(bot_ids[0]).strip()
        elif mode == "single_bot":
            assignee = str(getattr(run_info, "assignee", "") or "").strip()
            owner_id = str(props.get("assignee_owner_id") or "").strip()
            if assignee and owner_id:
                product_bot_id = assignee.partition(":")[0]
                return f"{product_bot_id}:{owner_id}"
    return None


def _handoff_owner_user_id(graph) -> str | None:
    props = getattr(graph, "extend_props", None) or {}
    value = str(props.get("owner_user_id") or "").strip()
    return value or None


def _handoff_current_identity(graph) -> str | None:
    owner = _handoff_owner_user_id(graph)
    if not owner:
        return None
    return owner if owner.startswith("human_") else f"human_{owner}"


def handoff_entry_url(delivered, planned, graph, frontend_url: str) -> str | None:
    session_id = _target_session_id(delivered, planned)
    base = str(frontend_url or "").strip().rstrip("/")
    if not session_id or not base:
        return None
    target = _handoff_target_fact(delivered, planned)
    mode = getattr(getattr(target, "run_info", None), "run_mode", None)
    if mode == "coop_group":
        props = getattr(getattr(target, "run_info", None), "extend_props", None) or {}
        group_id = str(props.get("group_id") or "").strip()
        current_identity = _handoff_current_identity(graph)
        if not group_id or not current_identity:
            return None
        query = urlencode(
            {
                "current": current_identity,
                "group": group_id,
                "session": session_id,
                "membership": "direct",
            }
        )
        return f"{base}/workspace/collaboration?{query}"
    bot_identity = _handoff_bot_identity(delivered, planned)
    if not bot_identity:
        return None
    query = urlencode(
        {
            "section": "managed",
            "bot": bot_identity,
            "origin": "mine",
            "session": session_id,
        }
    )
    return f"{base}/workspace/chat?{query}"
