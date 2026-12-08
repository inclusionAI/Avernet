"""Shared row conversion for the Skill and Skill Set repositories."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional


from agentclaw.community.utils.env_utils import get_current_env


def _format_datetime(value):
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _normalize_user_id(user_id: Optional[str]) -> Optional[str]:
    """Normalize user_id for string-backed persistence (dev rename of
    the old ``_parse_user_id``). The underlying column is now
    VARCHAR(128) on prod — see
    core/skill_center/sql/user_id_int_to_varchar.sql. No more
    "anonymous"→0 coercion; user_id is stored verbatim as a string.
    """
    if user_id is None:
        return None
    return str(user_id)


def _format_user_id(user_id) -> Optional[str]:
    """Return user_id from storage as a string (NULL preserved). The
    0→"anonymous" mapping is gone — callers now pass and receive
    "anonymous" as the literal user_id string."""
    if user_id is None:
        return None
    return str(user_id)


def _skill_to_dict(s) -> dict:
    """Reproduces the prod Skill repository's _row_to_dict from a Skill ORM row."""
    git_path = s.git_path
    if git_path and git_path.startswith("git://"):
        link_name = git_path[6:].replace("/", "_")
    else:
        link_name = None
    risk_tags = s.risk_tags
    mcp_deps = s.mcp_dependencies
    return {
        "id": str(s.id),
        "name": s.name,
        "description": s.description,
        "git_path": git_path,
        "link_name": link_name,
        "category": s.category,
        "tags": s.tags,
        "input_schema": s.input_schema,
        "output_schema": s.output_schema,
        "is_public": bool(s.is_public),
        "is_builtin": bool(s.is_builtin),
        "user_id": _format_user_id(s.user_id),
        "gmt_created": _format_datetime(s.gmt_created),
        "gmt_modified": _format_datetime(s.gmt_modified),
        "risk_tags": json.loads(risk_tags) if risk_tags else [],
        "mcp_dependencies": json.loads(mcp_deps) if mcp_deps else [],
        "bolt_id": s.bolt_id if s.bolt_id else "default",
        "env": s.env if s.env else get_current_env(),
        "status": s.status if s.status else "DEVELOPING",
        "version": s.version if s.version is not None else 1,
        "skill_uuid": s.skill_uuid,
        "source_type": s.source_type,
        "category_path": getattr(s, "category_path", None),
        "package_url": getattr(s, "package_url", None),
        "zip_url": getattr(s, "zip_url", None),
    }


def _skill_set_to_dict(ss) -> dict:
    """Reproduces the prod SkillSet repository's _row_to_dict from a SkillSet row."""
    return {
        "id": str(ss.id),
        "name": ss.name,
        "description": ss.description,
        "is_default": bool(ss.is_default),
        "is_builtin": bool(ss.is_builtin),
        "user_id": _format_user_id(ss.user_id),
        "gmt_created": _format_datetime(ss.gmt_created),
        "gmt_modified": _format_datetime(ss.gmt_modified),
        "bolt_id": ss.bolt_id if ss.bolt_id else "default",
        "env": ss.env if ss.env else get_current_env(),
        "is_active": bool(ss.is_active) if ss.is_active is not None else False,
        "engine_type": ss.engine_type,
    }


def _mcp_assoc_to_dict(m) -> dict:
    return {
        "id": str(m.id),
        "skill_set_id": str(m.skill_set_id),
        "server_code": m.server_code,
        "name": m.name,
        "description": m.description,
        "icon": m.icon,
        "user_id": m.user_id,
        "gmt_created": _format_datetime(m.gmt_created),
        "gmt_modified": _format_datetime(m.gmt_modified),
        "env": m.env,
    }
