"""Real source ownership regressions for ready Simulator suites."""

from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest

from avernet_e2e.discovery import scan_cases
from avernet_e2e.domain_registry import COMMUNITY, DOMAINS, source_domain
from avernet_e2e.selector import _shared_boundary, select_cases

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("pattern", "domain"),
    [
        ("bots/*genome*.py", "genome"),
        ("bots/*manifest*.py", "manifest"),
        ("bots/*cli_tools.py", "cli_tools"),
        ("bots/*acli_clis.py", "cli_tools"),
        ("bots/caller_token_expiry.py", "caller_identity"),
        ("bots/schemas_caller_instance.py", "caller_identity"),
        ("bots/engine_*.py", "engine_runtime"),
        ("bots/schemas_engine*.py", "engine_runtime"),
        ("bots/router_runtime.py", "engine_runtime"),
        ("bots/startup_script_support.py", "engine_runtime"),
        ("bots/collaboration_repair.py", "collaboration_repair"),
        ("evolution*.py", "evolution"),
        ("service_publications/*.py", "publication"),
    ],
)
def test_specialized_sources_override_generic_bots(pattern, domain):
    paths = sorted((ROOT / COMMUNITY / "adapters/http/openapi_v1").glob(pattern))
    assert paths, pattern
    cases = scan_cases(ROOT)
    expected = {
        case.id
        for case in cases
        if case.state == "ready"
        and case.layer == "simulator"
        and case.suite in DOMAINS[domain][2]
    }
    for path in paths:
        rel = path.relative_to(ROOT).as_posix()
        assert source_domain(rel) == domain
        selected = select_cases(ROOT, base_ref="origin/dev", paths=[rel])
        assert set(selected["selected_cases"]) == expected
        assert not selected["unknown_mapping_paths"]


def test_registered_suites_match_real_decorators():
    suites = {case.suite for case in scan_cases(ROOT)}
    assert {s for _, _, names in DOMAINS.values() for s in names} <= suites


def test_all_ready_backend_simulator_suites_have_reachable_source():
    cases = scan_cases(ROOT)
    ready = {
        case.suite
        for case in cases
        if case.app == "backend" and case.state == "ready" and case.layer == "simulator"
    }
    reachable = set()
    for domain, (prefixes, _, suites) in DOMAINS.items():
        candidates = []
        for prefix in prefixes:
            path = ROOT / COMMUNITY / prefix
            candidates.extend(sorted(path.rglob("*.py")) if path.is_dir() else [path])
        source = next(
            (
                p
                for p in candidates
                if p.is_file()
                and p.suffix == ".py"
                and not _shared_boundary(
                    PurePosixPath(p.relative_to(ROOT).as_posix()), "backend"
                )
                and source_domain(p.relative_to(ROOT).as_posix()) == domain
            ),
            None,
        )
        if source is None:
            continue
        selected = select_cases(
            ROOT, base_ref="origin/dev", paths=[source.relative_to(ROOT).as_posix()]
        )
        by_id = {case.id: case for case in cases}
        reachable.update(by_id[key].suite for key in selected["selected_cases"])
        assert set(suites) <= set(selected["selected_suites"])
        assert not selected["unknown_mapping_paths"]
    assert not ready - reachable, (
        f"Unreachable ready suites: {sorted(ready - reachable)}"
    )


@pytest.mark.parametrize(
    ("source", "domain"),
    [
        ("skill_category.py", "skill-categories"),
        ("skill_auth.py", "skill-permissions"),
        ("skill_scan.py", "skill-scan"),
        ("skillsets_delivery_routes.py", "skillsets"),
        ("sync.py", "skill-center"),
        ("skills_asset_routes.py", "skills"),
    ],
)
def test_legacy_skill_domain_ownership(source, domain):
    path = COMMUNITY + "adapters/http/skill_center/" + source
    assert source_domain(path) == domain
    selection = select_cases(ROOT, base_ref="origin/dev", paths=[path])
    assert set(DOMAINS[domain][2]) <= set(selection["selected_suites"])
    assert not selection["unknown_mapping_paths"]


@pytest.mark.parametrize(
    ("source", "domain"),
    [
        ("adapters/http/resources/router.py", "resources"),
        ("adapters/http/openapi_v1/resources/router.py", "resources"),
        (
            "core/repository/implementations/platform/session_resource.py",
            "session-resources",
        ),
        ("adapters/http/session_resources/router.py", "session-resources"),
        ("adapters/http/spaces_management/router.py", "spaces"),
        ("adapters/http/space_knowledge/router.py", "spaces"),
        ("adapters/http/mcp/router.py", "mcp"),
        ("adapters/http/system_config/router.py", "system-config"),
        ("adapters/http/common_config/router.py", "common-config"),
        ("adapters/http/bot_common_config/router.py", "bot-common-config"),
    ],
)
def test_p2bc_domain_ownership(source, domain):
    path = COMMUNITY + source
    assert source_domain(path) == domain
    selection = select_cases(ROOT, base_ref="origin/dev", paths=[path])
    assert set(DOMAINS[domain][2]) <= set(selection["selected_suites"])
    assert not selection["unknown_mapping_paths"]


@pytest.mark.parametrize(
    ("source", "domain"),
    [
        ("adapters/http/task/router.py", "collaboration"),
        ("core/task/task_center/task_service.py", "collaboration"),
        ("adapters/http/task/bbs/router.py", "forum"),
        ("adapters/http/task/bbs_routes.py", "forum"),
        ("adapters/http/task/todos/internal_router.py", "todos"),
        ("adapters/http/openapi_v1/task/todos/bot_team_router.py", "teams"),
    ],
)
def test_p3a_source_ownership(source, domain):
    path = COMMUNITY + source
    assert source_domain(path) == domain
    selection = select_cases(ROOT, base_ref="origin/dev", paths=[path])
    assert set(DOMAINS[domain][2]) <= set(selection["selected_suites"])
    assert not selection["unknown_mapping_paths"]


@pytest.mark.parametrize(
    ("route", "domain"),
    [
        ("/api/v1/collaboration/tasks/list", "collaboration"),
        ("/api/v1/collaboration/tasks/bbs/topics", "forum"),
        ("/api/v1/collaboration/tasks/bots/{bot_id}/bbs/feed", "forum"),
        ("/api/v1/collaboration/tasks/todos/{todo_id}", "todos"),
        ("/api/v1/collaboration/tasks/todo-templates", "todos"),
        ("/api/v1/collaboration/tasks/todo-template-capabilities", "todos"),
        ("/api/v1/collaboration/tasks/bot-teams/{bot_team_id}", "teams"),
    ],
)
def test_p3a_route_ownership(route, domain):
    from avernet_e2e.domain_registry import legacy_domain

    assert legacy_domain(route) == domain


@pytest.mark.parametrize(
    ("source", "domain"),
    [
        ("adapters/http/cron/router.py", "routines"),
        ("adapters/http/channel/router.py", "channels"),
        ("adapters/http/approvals/router.py", "approvals"),
        ("adapters/http/harness/router.py", "harness"),
        ("adapters/http/desktop/router.py", "desktop"),
        ("adapters/http/knowledge_management/assembly.py", "knowledge"),
        ("adapters/http/bot_knowledge/router.py", "bot_knowledge"),
        ("adapters/http/expert_chat/router.py", "expert_chats"),
        ("adapters/http/org/router.py", "org"),
        ("adapters/http/access/router.py", "access"),
        ("adapters/http/access/schemas.py", "user"),
        ("core/access/services/user_service.py", "user"),
        ("adapters/http/token_exchange/router.py", "token"),
    ],
)
def test_p3bc_source_ownership(source, domain):
    path = COMMUNITY + source
    assert source_domain(path) == domain
    selection = select_cases(ROOT, base_ref="origin/dev", paths=[path])
    assert set(DOMAINS[domain][2]) <= set(selection["selected_suites"])
    assert not selection["unknown_mapping_paths"]


@pytest.mark.parametrize(
    ("route", "domain"),
    [
        ("/api/cron/{task_id}", "routines"),
        ("/api/channels/{channel_id}", "channels"),
        ("/openapi/v1/bots/{bot_id}/channels/bcn-bindings/{binding_id}", "channels"),
        ("/api/approvals/mode/get", "approvals"),
        ("/api/harness/diagnose/{scan_id}", "harness"),
        ("/api/desktop/bots/{bot_id}", "desktop"),
        ("/api/knowledge/bots/{bot_id}/knowledge-bases", "knowledge"),
        ("/api/bot-knowledge/{bot_id}", "bot_knowledge"),
        ("/api/v1/expert-chats/{bot_id}/{owner_id}", "expert_chats"),
        ("/api/v1/org/user", "org"),
        ("/api/v1/user/{user_type}/{user_id}", "user"),
        ("/api/v1/token/iam", "token"),
    ],
)
def test_p3bc_route_ownership(route, domain):
    from avernet_e2e.domain_registry import legacy_domain

    assert legacy_domain(route) == domain


@pytest.mark.parametrize(
    ("source", "suite"),
    [
        (
            "adapters/http/skill_center/skills_asset_routes.py",
            "backend-capability-golden",
        ),
        ("adapters/http/skill_center/skillsets.py", "backend-capability-golden"),
        (
            "adapters/http/skill_center/skills_asset_routes.py",
            "backend-skill-ownership-golden",
        ),
        ("adapters/http/skill_center/skillsets.py", "backend-skill-ownership-golden"),
        ("adapters/http/openapi_v1/bots/cli_tools.py", "backend-capability-golden"),
        (
            "adapters/http/openapi_v1/engine_runtime/sessions/router.py",
            "backend-conversation-golden",
        ),
        (
            "adapters/http/openapi_v1/bots/engine_config.py",
            "backend-conversation-golden",
        ),
    ],
)
def test_golden_suites_selected_for_affected_domains(source, suite):
    assert (ROOT / COMMUNITY / source).is_file()
    selection = select_cases(ROOT, base_ref="origin/dev", paths=[COMMUNITY + source])
    assert suite in selection["selected_suites"]
    assert not selection["unknown_mapping_paths"]


def test_manifest_golden_selection_tracks_readiness(monkeypatch):
    target = "BACKEND-GOLDEN-MANIFEST-001"
    cases = scan_cases(ROOT)
    manifest = next(case for case in cases if case.id == target)
    assert manifest.state == "ready"
    paths = [COMMUNITY + "adapters/http/openapi_v1/bots/config_manifest.py"]
    selection = select_cases(ROOT, base_ref="origin/dev", paths=paths)
    assert "backend-manifest-golden" in selection["selected_suites"]
    assert target in selection["selected_cases"]
    assert manifest.pytest_arg in selection["pytest_args"]
    assert not selection["unknown_mapping_paths"]

    draft = [
        replace(case, state="draft") if case.id == target else case for case in cases
    ]
    monkeypatch.setattr("avernet_e2e.selector.scan_cases", lambda root: draft)
    selection = select_cases(ROOT, base_ref="origin/dev", paths=paths)
    # Domain ownership persists, but a draft must never be scheduled.
    assert "backend-manifest-golden" in selection["selected_suites"]
    assert manifest.pytest_arg not in selection["pytest_args"]
    assert target not in selection["selected_cases"]
    assert not selection["unknown_mapping_paths"]


def test_bcn_identity_check_runs_in_full_service_api_suite():
    path = COMMUNITY + "adapters/http/openapi_v1/channels/bcn_router.py"
    selection = select_cases(ROOT, base_ref="origin/dev", paths=[path])
    assert "backend-bcn-channel-bindings" in selection["selected_suites"]
    assert "BACKEND-BCN-001" in selection["ready_service_api_cases"]
    assert "BACKEND-BCN-001" not in selection["selected_cases"]


@pytest.mark.parametrize(
    "source",
    [
        "server/routes/session-recovery.ts",
        "server/services/repair/session-recovery/task-list.ts",
        "server/routes/monitoring.ts",
        "server/services/monitoring/records.ts",
        "server/repositories/monitoring-records-repository.ts",
        "web/pages/InsightCenter/monitoring/session-recovery/SessionRecoveryList.tsx",
    ],
)
def test_clawweb_recovery_source_selects_only_ready_cases(source):
    path = "apps/evolverun/clawweb/public/modules/clawinsight/" + source
    assert (ROOT / path).is_file()
    selection = select_cases(ROOT, base_ref="origin/dev", paths=[path])
    assert selection["simulator_required"]
    assert not selection["unknown_mapping_paths"]
    assert selection["selected_suites"] == ["clawweb-recovery"]
    assert selection["selected_cases"] == ["CLAWWEB-RECOVERY-001", "CLAWWEB-RECOVERY-002"]
