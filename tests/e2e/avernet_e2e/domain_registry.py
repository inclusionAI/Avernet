"""Explicit source/route ownership and reviewed Simulator representatives.

Prefixes are complete paths, never bag-of-words matches. More specific owners
win; suite names must match discovered cases exactly.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from avernet_e2e.discovery import DiscoveredCase

# Route metadata, not a credential value; keep its ownership tuple explicit.
TOKEN_DOMAIN = (
    ("adapters/http/token_exchange/",),
    ("/api/v1/token",),
    ("backend-legacy-token",),
)

COMMUNITY = "apps/backend/src/agentclaw/community/"
SOURCE_ROOTS = {
    "clawweb-recovery": "apps/evolverun/clawweb/public/modules/clawinsight/"
}
DOMAINS: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    "identity": (
        (
            "adapters/http/identity/",
            "core/services/identity.py",
            "adapters/http/openapi_v1/identity/",
        ),
        ("/api/identity", "/openapi/v1/bots/identity", "/openapi/v1/bots/{}/identity"),
        (
            "backend-workspace-identity",
            "backend-legacy-identity",
            "backend-legacy-identity-golden",
            "backend-auth-golden",
            "backend-auth-admission-golden",
        ),
    ),
    "publication": (
        (
            "adapters/http/service_bot/",
            "core/service_bot/",
            "adapters/http/openapi_v1/service_bot/",
            "adapters/http/openapi_v1/service_eval/",
            "adapters/http/openapi_v1/lifecycle/",
            "adapters/http/openapi_v1/service_publications/",
            "adapters/http/openapi_v1/containers/",
        ),
        (
            "/api/service-bot",
            "/openapi/v1/bots/{}/lifecycle",
            "/openapi/v1/bots/{}/evaluation",
            "/openapi/v1/bots/{}/eval",
        ),
        (
            "backend-publication",
            "backend-service-editors",
            "backend-community-evaluation",
            "backend-evaluation-discovery",
            "backend-legacy-publication",
            "backend-legacy-publication-golden",
            "backend-legacy-evaluation",
            "backend-release-admission-golden",
            "backend-release-acceptance-golden",
        ),
    ),
    "forum": (
        (
            "core/task/forum/",
            "adapters/http/forum/",
            "adapters/http/openapi_v1/forum/",
            "adapters/http/openapi_v1/task/bbs/",
            "adapters/http/task/bbs/",
            "adapters/http/task/bbs_routes.py",
        ),
        (
            "/api/forum",
            "/openapi/v1/forum",
            "/api/v1/collaboration/tasks/bbs",
            "/api/v1/collaboration/tasks/bots/{}/bbs",
        ),
        (
            "backend-forum-topics",
            "backend-forum-interactions",
            "backend-forum-bot-subscription",
            "backend-legacy-forum",
        ),
    ),
    "todos": (
        (
            "core/task/todos/",
            "adapters/http/todos/",
            "adapters/http/openapi_v1/todos/",
            "adapters/http/openapi_v1/task/todos/",
            "adapters/http/task/todos/",
        ),
        (
            "/api/todos",
            "/api/v1/collaboration/tasks/todos",
            "/api/v1/collaboration/tasks/todo-templates",
            "/api/v1/collaboration/tasks/todo-template-capabilities",
        ),
        (
            "backend-todo-command-admission",
            "backend-todo-execution-history",
            "backend-todo-product-interactions",
            "backend-todo-auto-import-rules",
            "backend-todo-template-versions",
            "backend-legacy-todos",
            "backend-legacy-teams",
            "backend-collab-acceptance-golden",
            "backend-collab-recovery-golden",
        ),
    ),
    "collaboration": (
        (
            "core/task/context_collab/",
            "adapters/http/openapi_v1/task/",
            "adapters/http/task/",
            "core/task/",
        ),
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
            "backend-legacy-collaboration",
            "backend-legacy-forum",
            "backend-collab-acceptance-golden",
        ),
    ),
    "skills": (
        (
            "core/skill_center/",
            "adapters/http/skill_center/",
            "adapters/http/openapi_v1/skills/",
            "core/repository/implementations/skill_center/",
            "adapters/http/openapi_v1/spaces/skill_routes.py",
        ),
        ("/api/skills",),
        (
            "backend-legacy-skills",
            "backend-legacy-skills-golden",
            "backend-legacy-skillsets",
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
            "backend-capability-golden",
            "backend-skill-center-golden",
            "backend-skill-ownership-golden",
            "backend-c2-readback-golden",
        ),
    ),
    "skillsets": (
        (
            "adapters/http/openapi_v1/skill_sets/",
            "adapters/http/skill_center/skillsets.py",
            "adapters/http/skill_center/skillsets_collection_routes.py",
            "adapters/http/skill_center/skillsets_member_routes.py",
            "adapters/http/skill_center/skillsets_mcp_routes.py",
            "adapters/http/skill_center/skillsets_default_routes.py",
            "adapters/http/skill_center/skillsets_delivery_routes.py",
        ),
        ("/api/skillsets",),
        (
            "backend-legacy-skillsets",
            "backend-skill-sets",
            "backend-skill-set-membership",
            "backend-skill-set-mcp",
            "backend-local-skill-distribution",
            "backend-skill-center-reference-admission",
            "backend-capability-golden",
            "backend-skill-center-golden",
            "backend-skill-ownership-golden",
            "backend-c2-readback-golden",
        ),
    ),
    "skill-permissions": (
        (
            "adapters/http/skill_center/skill_auth.py",
            "core/skill_center/services/skill_auth_service.py",
        ),
        ("/api/skill",),
        ("backend-legacy-skills",),
    ),
    "skill-categories": (
        ("adapters/http/skill_center/skill_category.py",),
        ("/api/skill-categories",),
        ("backend-legacy-skills",),
    ),
    "skill-scan": (
        (
            "adapters/http/skill_center/skill_scan.py",
            "core/skill_center/services/skill_scan.py",
        ),
        ("/api/skill-scan",),
        ("backend-legacy-skills",),
    ),
    "skill-center": (
        (
            "adapters/http/skill_center/sync.py",
            "adapters/http/skill_center/batch_sync.py",
            "adapters/http/skill_center/verify.py",
            "core/skill_center/services/skill_center_sync_service.py",
        ),
        ("/api/v1/skill-center",),
        (
            "backend-legacy-skills",
            "backend-legacy-skills-golden",
            "backend-legacy-skillsets",
            "backend-skill-center-reference-admission",
            "backend-skill-center-golden",
            "backend-c2-readback-golden",
        ),
    ),
    "bots": (
        (
            "core/bot/",
            "core/bot_management/",
            "adapters/http/bot_management/",
            "adapters/http/openapi_v1/bots/",
            "adapters/http/openapi_v1/managed_bots/",
        ),
        ("/api/bots", "/openapi/v1/bots"),
        (
            "backend-bot-lifecycle",
            "backend-bot-metadata",
            "backend-bot-copy",
            "backend-data-init",
            "backend-managed-bots",
            "backend-legacy-bots",
            "backend-legacy-bot-lifecycle-golden",
            "backend-legacy-bot-recovery-golden",
        ),
    ),
    "sessions": (
        (
            "core/session/",
            "adapters/http/openapi_v1/sessions/",
            "adapters/http/openapi_v1/engine_runtime/sessions/",
        ),
        ("/api/sessions",),
        (
            "backend-sessions",
            "backend-trace-discovery",
            "backend-conversation-golden",
            "backend-legacy-chat-golden",
        ),
    ),
    "resources": (
        (
            "adapters/http/resources/",
            "adapters/http/openapi_v1/resources/",
            "core/resources/",
            "core/services/resources.py",
        ),
        ("/api/resources",),
        (
            "backend-files",
            "backend-workspace-files",
            "backend-legacy-resources",
            "backend-c2-readback-golden",
        ),
    ),
    "spaces": (
        (
            "core/spaces/",
            "adapters/http/spaces/",
            "adapters/http/openapi_v1/spaces/",
            "adapters/http/spaces_management/",
            "adapters/http/space_knowledge/router.py",
            "core/space_knowledge/",
        ),
        ("/api/spaces",),
        (
            "backend-spaces",
            "backend-space-requests",
            "backend-legacy-spaces",
            "backend-legacy-space-golden",
            "backend-auth-golden",
            "backend-auth-admission-golden",
        ),
    ),
    "mcp": (
        ("core/mcp/", "adapters/http/mcp/", "adapters/http/openapi_v1/mcp/"),
        ("/api/mcp",),
        (
            "backend-mcp-catalog",
            "backend-mcp-activation",
            "backend-mcp-user-settings",
            "backend-legacy-mcp",
        ),
    ),
    "session-resources": (
        (
            "adapters/http/session_resources/",
            "core/session_resources/",
            "core/repository/implementations/platform/session_resource.py",
        ),
        ("/api/session-resources",),
        ("backend-legacy-resources",),
    ),
    "system-config": (
        ("adapters/http/system_config/", "core/system_config/"),
        ("/api/v1/config",),
        ("backend-legacy-config", "backend-legacy-config-golden"),
    ),
    "common-config": (
        ("adapters/http/common_config/", "core/common_config/"),
        ("/api/v1/common-config",),
        ("backend-legacy-config", "backend-legacy-config-golden"),
    ),
    "bot-common-config": (
        ("adapters/http/bot_common_config/",),
        ("/api/v1/bot-common-config",),
        ("backend-legacy-config", "backend-legacy-config-golden"),
    ),
    "genome": (
        (
            "adapters/http/openapi_v1/bots/genome.py",
            "adapters/http/openapi_v1/bots/schemas_genome.py",
            "adapters/http/openapi_v1/admission_genome_routes.py",
            "adapters/http/openapi_v1/authorization_rules_genome.py",
            "adapters/http/openapi_v1/errors_genome.py",
            "core/bot_genome/",
        ),
        (),
        ("backend-genome", "backend-apply-acceptance-golden"),
    ),
    "evolution": (
        (
            "adapters/http/openapi_v1/evolution.py",
            "adapters/http/openapi_v1/evolution_offline.py",
            "adapters/http/openapi_v1/authorization_rules_evolution.py",
            "core/evolution_bindings/",
            "core/evolution_catalog/",
            "core/evolution_runs/",
        ),
        (),
        ("backend-evolution",),
    ),
    "manifest": (
        (
            "adapters/http/openapi_v1/bots/config_manifest.py",
            "adapters/http/openapi_v1/bots/config_manifest_apply.py",
            "adapters/http/openapi_v1/bots/config_manifest_export.py",
            "adapters/http/openapi_v1/bots/config_manifest_support.py",
            "adapters/http/openapi_v1/bots/create_with_manifest.py",
            "adapters/http/openapi_v1/bots/schemas_config_manifest_apply.py",
            "adapters/http/openapi_v1/bots/schemas_create_with_manifest.py",
            "adapters/http/openapi_v1/bots/schemas_manifest_discovery.py",
            "core/bot_config_manifest/",
            "core/apply_engine/",
        ),
        (),
        (
            "backend-manifest",
            "backend-auth-golden",
            "backend-manifest-golden",
            "backend-apply-acceptance-golden",
        ),
    ),
    "cli_tools": (
        (
            "adapters/http/openapi_v1/bots/cli_tools.py",
            "adapters/http/openapi_v1/bots/schemas_cli_tools.py",
            "adapters/http/openapi_v1/bots/acli_clis.py",
            "adapters/http/openapi_v1/bots/schemas_acli_clis.py",
            "core/acli_clis/",
            "adapters/http/openapi_v1/market/",
        ),
        (),
        (
            "backend-cli-tool-delivery",
            "backend-market-cli",
            "backend-capability-golden",
        ),
    ),
    "caller_identity": (
        (
            "adapters/http/openapi_v1/bots/caller_token_expiry.py",
            "adapters/http/openapi_v1/bots/schemas_caller_instance.py",
            "core/caller_identity/",
            "adapters/http/openapi_v1/caller_identity/",
        ),
        (),
        ("backend-caller-identity",),
    ),
    "engine_runtime": (
        (
            "adapters/http/openapi_v1/bots/engine_config.py",
            "adapters/http/openapi_v1/bots/engine_version.py",
            "adapters/http/openapi_v1/bots/schemas_engine_version.py",
            "adapters/http/openapi_v1/bots/router_runtime.py",
            "adapters/http/openapi_v1/bots/startup_script_support.py",
            "core/engine_runtime/",
            "adapters/http/openapi_v1/engine_runtime/",
        ),
        (),
        (
            "backend-engine",
            "backend-conversation-golden",
        ),
    ),
    "collaboration_repair": (
        (
            "adapters/http/openapi_v1/bots/collaboration_repair.py",
            "adapters/http/openapi_v1/errors_collaboration_repair.py",
            "adapters/http/openapi_v1/schemas_collaboration_repair.py",
        ),
        (),
        ("backend-task-grant-reconciliation",),
    ),
    "app_grants": (
        (
            "adapters/http/openapi_v1/authorized_apps/",
            "core/bot_app_grant/",
        ),
        (),
        ("backend-app-grants",),
    ),
    "teams": (
        (
            "adapters/http/openapi_v1/task/todos/bot_team_router.py",
            "adapters/http/openapi_v1/task/todos/bot_team_schemas.py",
        ),
        ("/api/v1/collaboration/tasks/bot-teams",),
        ("backend-bot-team-revisions", "backend-legacy-teams"),
    ),
    "channels": (
        (
            "adapters/http/openapi_v1/channels/",
            "adapters/http/channel/",
            "core/channel/",
        ),
        ("/api/channels", "/openapi/v1/bots/{}/channels/bcn-bindings"),
        (
            "backend-channel-configuration",
            "backend-legacy-channels",
            "backend-bcn-channel-bindings",
        ),
    ),
    "coding": (
        ("adapters/http/openapi_v1/aicoding/",),
        (),
        ("backend-coding-work-items",),
    ),
    "dormant": (
        ("adapters/http/openapi_v1/local/",),
        (),
        ("backend-dormant", "backend-platform-governance-golden"),
    ),
    "access": (
        ("adapters/http/access/", "core/access/"),
        ("/api/v1/access",),
        ("backend-legacy-access", "backend-legacy-user"),
    ),
    "editors": (
        (
            "adapters/http/openapi_v1/editors/",
            "adapters/http/bot_collaborator/",
            "core/bot_collaborator/",
            "core/work_orders/",
            "adapters/http/openapi_v1/work_orders/",
        ),
        ("/api/bot/collaborator",),
        (
            "backend-editors",
            "backend-legacy-collaborators",
            "backend-editor-requests",
            "backend-work-order-inbox",
        ),
    ),
    "experts": (
        ("adapters/http/openapi_v1/experts/",),
        (),
        ("backend-expert-catalog",),
    ),
    "harness": (
        (
            "adapters/http/openapi_v1/harness/",
            "adapters/http/harness/",
            "core/harness/",
            "core/repository/implementations/harness/",
        ),
        ("/api/harness",),
        (
            "backend-harness",
            "backend-legacy-harness",
            "backend-platform-governance-golden",
        ),
    ),
    "hosting": (
        ("adapters/http/openapi_v1/dws_hosting/",),
        (),
        ("backend-hosting-eligibility",),
    ),
    "public_catalog": (
        ("adapters/http/openapi_v1/bot_public/",),
        (),
        ("backend-public-bot-catalog",),
    ),
    "routines": (
        (
            "adapters/http/openapi_v1/routines/",
            "core/task/routines/",
            "adapters/http/cron/",
            "core/cron/",
        ),
        ("/api/cron",),
        (
            "backend-legacy-routines",
            "backend-routines",
            "backend-routine-execution",
            "backend-collab-acceptance-golden",
            "backend-collab-recovery-golden",
        ),
    ),
    "approvals": (
        ("adapters/http/approvals/",),
        ("/api/approvals",),
        ("backend-legacy-approvals",),
    ),
    "desktop": (
        ("adapters/http/desktop/", "core/desktop_bot/"),
        ("/api/desktop",),
        ("backend-legacy-desktop",),
    ),
    "knowledge": (
        (
            "adapters/http/knowledge_management/",
            "core/knowledge_management/",
            "di/modules/knowledge_management_module.py",
        ),
        ("/api/knowledge",),
        ("backend-legacy-knowledge", "backend-legacy-bot-knowledge"),
    ),
    "bot_knowledge": (
        (
            "adapters/http/bot_knowledge/",
            "core/bot_knowledge/",
            "di/modules/bot_knowledge_module.py",
        ),
        ("/api/bot-knowledge",),
        ("backend-legacy-bot-knowledge", "backend-legacy-knowledge"),
    ),
    "expert_chats": (
        ("adapters/http/expert_chat/", "core/expert_chat/"),
        ("/api/v1/expert-chats",),
        ("backend-legacy-expert-chats",),
    ),
    "org": (
        ("adapters/http/org/",),
        ("/api/v1/org",),
        ("backend-legacy-org", "backend-legacy-expert-chats"),
    ),
    "user": (
        ("adapters/http/access/schemas.py", "core/access/services/user_service.py"),
        ("/api/v1/user",),
        ("backend-legacy-user",),
    ),
    "token": TOKEN_DOMAIN,
    "clawweb-recovery": (
        (
            "server/routes/session-recovery.ts",
            "server/services/repair/session-recovery/task-list.ts",
            "server/routes/monitoring.ts",
            "server/services/monitoring/records.ts",
            "server/repositories/monitoring-records-repository.ts",
            "web/pages/InsightCenter/monitoring/session-recovery/SessionRecoveryList.tsx",
        ),
        (),
        ("clawweb-recovery",),
    ),
}

# Each dimension names a stable, ready Simulator journey, not the first N cases.
REPRESENTATIVES = {
    "bot": "BACKEND-BOT-001",
    "identity": "BACKEND-IDENTITY-001",
    "legacy_identity": "BACKEND-LEGACY-IDENTITY-004",
    "files": "BACKEND-FILES-002",
    "session": "BACKEND-SESSION-001",
    "publication": "BACKEND-PUBLISH-006",
    "collaboration": "BACKEND-COLLAB-008",
    "baas": "BAAS-RUNTIME-001",
    "bcsfuse": "BCSFUSE-HEALTH-001",
    "clawweb": "CLAWWEB-HEALTH-001",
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
        if _matches(path, SOURCE_ROOTS.get(domain, COMMUNITY) + prefix)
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
