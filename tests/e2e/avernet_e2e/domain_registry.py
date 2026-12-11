"""Explicit source/route ownership and reviewed Simulator representatives.

Prefixes are complete paths, never bag-of-words matches. More specific owners
win; suite names may be registered before their draft cases are implemented.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from avernet_e2e.discovery import DiscoveredCase

COMMUNITY = "apps/backend/src/agentclaw/community/"
DOMAINS: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    "identity": (
        (
            "adapters/http/identity/",
            "core/services/identity.py",
            "adapters/http/openapi_v1/identity/",
        ),
        ("/api/identity", "/openapi/v1/bots/identity", "/openapi/v1/bots/{}/identity"),
        ("backend-workspace-identity", "backend-legacy-identity"),
    ),
    "publication": (
        (
            "adapters/http/service_bot/",
            "core/service_bot/",
            "adapters/http/openapi_v1/service_bot/",
            "adapters/http/openapi_v1/service_eval/",
            "adapters/http/openapi_v1/lifecycle/",
        ),
        (
            "/api/service-bot",
            "/openapi/v1/bots/{}/lifecycle",
            "/openapi/v1/bots/{}/evaluation",
        ),
        (
            "backend-publication",
            "backend-service-editors",
            "backend-community-evaluation",
            "backend-evaluation-discovery",
            "backend-legacy-publication",
            "backend-legacy-evaluation",
        ),
    ),
    "forum": (
        ("core/task/forum/", "adapters/http/forum/", "adapters/http/openapi_v1/forum/"),
        ("/api/forum", "/openapi/v1/forum"),
        (
            "backend-forum-topics",
            "backend-forum-interactions",
            "backend-forum-bot-subscription",
        ),
    ),
    "todos": (
        (
            "core/task/todos/",
            "adapters/http/todos/",
            "adapters/http/openapi_v1/todos/",
            "adapters/http/openapi_v1/task/todos/",
        ),
        ("/api/todos",),
        (
            "backend-todo-command-admission",
            "backend-todo-execution-history",
            "backend-todo-product-interactions",
            "backend-todo-auto-import-rules",
            "backend-todo-template-versions",
        ),
    ),
    "collaboration": (
        ("core/task/context_collab/", "adapters/http/openapi_v1/task/"),
        ("/api/v1/collaboration", "/openapi/v1/collaboration"),
        (
            "backend-task-discovery",
            "backend-task-intake",
            "backend-task-feedback",
            "backend-task-grants",
            "backend-task-configuration",
            "backend-risk-admission",
            "backend-collaboration-context",
            "backend-task-grant-reconciliation",
        ),
    ),
    "skills": (
        (
            "core/skill_center/",
            "core/skillsets/",
            "adapters/http/skills/",
            "adapters/http/skillsets/",
        ),
        ("/api/skills", "/api/skillsets"),
        (
            "backend-space-skill-authoring",
            "backend-space-skill-grants",
            "backend-skill-publication",
            "backend-skill-git-source",
            "backend-skill-lifecycle-guards",
            "backend-skill-sets",
            "backend-skill-set-membership",
            "backend-skill-set-mcp",
            "backend-local-skill-distribution",
            "backend-repository-skill-catalog",
            "backend-external-skill-market",
            "backend-skill-center-reference-admission",
        ),
    ),
    "bots": (
        ("core/bot/", "adapters/http/openapi_v1/bots/"),
        ("/api/bots", "/openapi/v1/bots"),
        (
            "backend-bot-lifecycle",
            "backend-bot-metadata",
            "backend-bot-copy",
            "backend-data-init",
            "backend-managed-bots",
        ),
    ),
    "sessions": (
        ("core/session/", "adapters/http/openapi_v1/sessions/"),
        ("/api/sessions",),
        ("backend-sessions", "backend-trace-discovery"),
    ),
    "resources": (
        ("adapters/http/resources/", "core/services/resources.py"),
        ("/api/resources",),
        ("backend-files", "backend-workspace-files"),
    ),
    "spaces": (
        ("core/spaces/", "adapters/http/spaces/"),
        ("/api/spaces",),
        ("backend-spaces", "backend-space-requests"),
    ),
    "mcp": (
        ("core/mcp/", "adapters/http/mcp/"),
        ("/api/mcp",),
        ("backend-mcp-catalog", "backend-mcp-activation", "backend-mcp-user-settings"),
    ),
}

# Each dimension names a stable, ready Simulator journey, not the first N cases.
REPRESENTATIVES = {
    "bot": "BACKEND-BOT-001",
    "identity": "BACKEND-IDENTITY-001",
    "files": "BACKEND-FILES-002",
    "session": "BACKEND-SESSION-001",
    "publication": "BACKEND-PUBLISH-006",
    "collaboration": "BACKEND-COLLAB-008",
    "baas": "BAAS-RUNTIME-001",
}


def _matches(path: str, prefix: str) -> bool:
    return (
        path.startswith(prefix)
        if prefix.endswith("/")
        else path == prefix or path.startswith(prefix + "/")
    )


def source_domain(path: str) -> str:
    candidates = [
        (len(prefix), domain)
        for domain, (sources, _, _) in DOMAINS.items()
        for prefix in sources
        if _matches(path, COMMUNITY + prefix)
    ]
    return max(candidates)[1] if candidates else ""


def legacy_domain(path: str) -> str:
    path = re.sub(r"\{[^}]+\}", "{}", path)
    candidates = [
        (len(prefix), domain)
        for domain, (_, routes, _) in DOMAINS.items()
        for prefix in routes
        if _matches(path, prefix)
    ]
    return (
        max(candidates)[1]
        if candidates
        else path.removeprefix("/api/").split("/", 1)[0]
    )


def representative_cases(
    cases: list[DiscoveredCase], app: str | None = None
) -> list[DiscoveredCase]:
    by_id = {case.id: case for case in cases}
    for dimension, case_id in REPRESENTATIVES.items():
        case = by_id.get(case_id)
        if case is None or case.layer != "simulator" or case.state != "ready":
            raise ValueError(
                f"Representative {dimension}: {case_id} must exist as a ready Simulator case"
            )
    return [
        by_id[case_id]
        for case_id in REPRESENTATIVES.values()
        if app is None or by_id[case_id].app == app
    ]
