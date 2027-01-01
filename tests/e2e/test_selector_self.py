"""Selector compatibility and explicit-domain regression tests."""

import json
import subprocess
import textwrap
from pathlib import Path

import pytest

from avernet_e2e import cli


def _write_e2e_file(root, rel, code):
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(textwrap.dedent(code).lstrip())
    return target


def _git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def selection_repo(tmp_path, monkeypatch):
    from avernet_e2e import domain_registry

    monkeypatch.setattr(
        domain_registry,
        "REPRESENTATIVES",
        {
            "bot": "BOT-001",
            "space": "SPACE-001",
            "baas": "RUN-001",
        },
    )
    for app, domain, case_id, layer, state in (
        ("backend", "bot-lifecycle", "BOT-001", "simulator", "ready"),
        ("backend", "spaces", "SPACE-001", "simulator", "ready"),
        ("backend", "bots", "BOT-002", "simulator", "draft"),
        ("backend", "bots", "BOT-003", "service-api", "ready"),
        ("baas", "runs", "RUN-001", "simulator", "ready"),
    ):
        _write_e2e_file(
            tmp_path,
            f"apps/{app}/tests/e2e/test_{case_id}.py",
            f"""
            class TestJourney:
                @e2e_case(id="{case_id}", layer="{layer}", suite="{app}-{domain}",
                          covers=["GET /openapi/v1/{domain}/{{id}}"], state="{state}")
                def test_journey(self):
                    pass
        """,
        )
    return tmp_path


@pytest.mark.parametrize(
    "changed,required,ids",
    [
        (
            ["docs/runbook.py", "apps/baas/tests/unit/test_runtime.py", "README.md"],
            False,
            [],
        ),
        (
            [
                "apps/backend/src/agentclaw/community/adapters/http/openapi_v1/bots/router.py",
                "apps/backend/src/agentclaw/community/adapters/http/openapi_v1/bots/routes.py",
            ],
            True,
            ["BOT-001"],
        ),
        (["apps/backend/tests/e2e/test_BOT-003.py"], False, []),
        (["apps/backend/tests/e2e/test_SPACE-001.py"], True, ["SPACE-001"]),
        (["apps/backend/src/unknown.py"], True, ["BOT-001", "SPACE-001"]),
        (["apps/gateway/src/app.py"], True, ["BOT-001", "RUN-001", "SPACE-001"]),
        (["apps/proxy/src/app.py"], True, ["BOT-001", "RUN-001", "SPACE-001"]),
        (["apps/baas/src/service.py"], True, ["RUN-001"]),
        (
            ["apps/backend/src/agentclaw/community/boot.py"],
            True,
            ["BOT-001", "RUN-001", "SPACE-001"],
        ),
        (["submodules/avernet"], True, ["BOT-001", "RUN-001", "SPACE-001"]),
    ],
)
def test_select_cases_from_paths(selection_repo, capsys, changed, required, ids):
    assert (
        cli.main(["select-cases", "--root", str(selection_repo), "--paths", *changed])
        == 0
    )
    output = json.loads(capsys.readouterr().out)
    assert output["simulator_required"] is required
    assert output["selected_cases"] == ids
    assert sorted(output["reason_by_case"]) == ids
    assert all(changed[0] in output["reason_by_case"][case][0] for case in ids)
    assert output["decision_reason"]
    assert output["service_api_policy"] == "full"
    assert output["ready_service_api_cases"] == ["BOT-003"]
    assert len(output["pytest_args"]) == len(ids)


@pytest.mark.parametrize(
    "output_format,expected",
    [
        ("md", "**Simulator**: required"),
        ("pytest", "apps/backend/tests/e2e/test_BOT-001.py::TestJourney::test_journey"),
    ],
)
def test_select_cases_output_format(selection_repo, capsys, output_format, expected):
    output_path = selection_repo / "selection"
    assert (
        cli.main(
            [
                "select-cases",
                "--root",
                str(selection_repo),
                "--paths",
                "apps/backend/src/agentclaw/community/adapters/http/openapi_v1/bots/router.py",
                "--format",
                output_format,
                "--out",
                str(output_path),
            ]
        )
        == 0
    )
    assert expected in output_path.read_text()
    assert capsys.readouterr().out == ""


def test_select_cases_from_git_diff(selection_repo, capsys):
    root = selection_repo
    _git(root, "init", "-b", "dev")
    _git(root, "config", "user.name", "Test")
    _git(root, "config", "user.email", "test@example.com")
    path = (
        "apps/backend/src/agentclaw/community/adapters/http/openapi_v1/bots/router.py"
    )
    _write_e2e_file(root, path, "route = '/bots'")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "base")
    _git(root, "switch", "-c", "feature")
    _write_e2e_file(root, path, "# pure comment\nroute = '/bots'")
    _git(root, "commit", "-am", "comment only")
    args = ["select-cases", "--root", str(root), "--base-ref", "dev"]
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["simulator_required"] is False
    _write_e2e_file(root, path, "route = '/bots/{id}'")
    _git(root, "commit", "-am", "route change")
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["selected_cases"] == ["BOT-001"]


ROOT = Path(__file__).resolve().parents[2]
COMMUNITY = "apps/backend/src/agentclaw/community/"


@pytest.mark.parametrize(
    "path,suites,excluded",
    [
        (
            "adapters/http/identity/router.py",
            {"backend-workspace-identity", "backend-legacy-identity"},
            {"backend-publication"},
        ),
        (
            "core/services/identity.py",
            {"backend-workspace-identity", "backend-legacy-identity"},
            {"backend-publication"},
        ),
        (
            "adapters/http/service_bot/router_publish.py",
            {"backend-publication"},
            {"backend-skill-publication", "backend-todo-template-versions"},
        ),
        (
            "core/service_bot/publish.py",
            {"backend-publication"},
            {"backend-skill-publication"},
        ),
        (
            "core/task/forum/models.py",
            {"backend-forum-bot-subscription"},
            {"backend-collaboration-context"},
        ),
        (
            "core/task/todos/models.py",
            {"backend-todo-auto-import-rules", "backend-todo-template-versions"},
            {"backend-engine"},
        ),
    ],
)
def test_explicit_domains(path, suites, excluded):
    from avernet_e2e.discovery import scan_cases
    from avernet_e2e.selector import select_cases

    selected = select_cases(ROOT, base_ref="origin/dev", paths=[COMMUNITY + path])
    by_id = {case.id: case for case in scan_cases(ROOT)}
    actual = {by_id[key].suite for key in selected["selected_cases"]}
    assert suites <= actual
    assert suites <= set(selected["selected_suites"])
    assert not excluded & actual
    assert not selected["unknown_mapping_paths"]
    assert len(selected["selected_cases"]) < 30


@pytest.mark.parametrize("name", ["responses.py", "response_envelope.py", "errors.py"])
def test_response_boundary_uses_reviewed_representatives(name):
    from avernet_e2e.domain_registry import REPRESENTATIVES
    from avernet_e2e.selector import select_cases

    result = select_cases(
        ROOT,
        base_ref="origin/dev",
        paths=[COMMUNITY + "adapters/http/openapi_v1/" + name],
    )
    assert result["selected_cases"] == sorted(REPRESENTATIVES.values())
    assert result["service_api_policy"] == "full"
    assert 6 <= len(result["selected_cases"]) <= 10


def test_unknown_mapping_uses_app_smoke_and_diagnostics():
    from avernet_e2e.discovery import scan_cases
    from avernet_e2e.domain_registry import representative_cases
    from avernet_e2e.selector import select_cases

    path = COMMUNITY + "core/new_business/models.py"
    result = select_cases(ROOT, base_ref="origin/dev", paths=[path])
    assert result["selected_cases"] == sorted(
        c.id for c in representative_cases(scan_cases(ROOT), "backend")
    )
    assert result["unknown_mapping_paths"] == [path]


def test_representatives_fail_if_missing_or_not_ready():
    from dataclasses import replace
    from avernet_e2e.discovery import scan_cases
    from avernet_e2e.domain_registry import representative_cases, REPRESENTATIVES

    cases = scan_cases(ROOT)
    target = REPRESENTATIVES["identity"]
    for changed in (
        [c for c in cases if c.id != target],
        [replace(c, state="draft") if c.id == target else c for c in cases],
        [replace(c, layer="service-api") if c.id == target else c for c in cases],
    ):
        with pytest.raises(ValueError, match="must exist as a ready Simulator"):
            representative_cases(changed)


def test_route_prefix_ownership_and_specific_source_wins():
    from avernet_e2e.domain_registry import legacy_domain, source_domain

    assert legacy_domain("/api/identity/staff/person/SOUL.md") == "identity"
    assert legacy_domain("/openapi/v1/bots/{bot_id}/identity/SOUL") == "identity"
    assert legacy_domain("/openapi/v1/bots/{id}/lifecycle") == "publication"
    assert (
        source_domain(COMMUNITY + "adapters/http/openapi_v1/task/todos/models.py")
        == "todos"
    )
    assert (
        source_domain(COMMUNITY + "adapters/http/openapi_v1/identity/router.py")
        == "identity"
    )


def test_multiple_domains_union_without_word_collisions():
    from avernet_e2e.selector import select_cases

    paths = [
        COMMUNITY + value
        for value in ("core/services/identity.py", "core/service_bot/publish.py")
    ]
    singles = [
        select_cases(ROOT, base_ref="origin/dev", paths=[path]) for path in paths
    ]
    both = select_cases(ROOT, base_ref="origin/dev", paths=paths)
    assert set(both["selected_cases"]) == set().union(
        *(set(one["selected_cases"]) for one in singles)
    )
    assert not both["unknown_mapping_paths"]


@pytest.mark.parametrize(
    "path",
    [
        "apps/bcsfuse/src/app/tc/search.py",
        "apps/bcsfuse/packages/search-core/src/search_core/application/search.py",
        "apps/bcsfuse/src/app/tc/routes.py",
        "apps/bcsfuse/configs/application.yaml",
    ],
)
def test_bcsfuse_keeps_shared_smoke_and_runs_all_ready_simulator_cases(path):
    from avernet_e2e.discovery import scan_cases
    from avernet_e2e.domain_registry import representative_cases
    from avernet_e2e.selector import select_cases

    cases = scan_cases(ROOT)
    expected = {case.id for case in representative_cases(cases)}
    expected.update(
        case.id
        for case in cases
        if case.app == "bcsfuse" and case.layer == "simulator" and case.state == "ready"
    )
    result = select_cases(ROOT, base_ref="origin/dev", paths=[path])
    assert result["selected_cases"] == sorted(expected)
    assert "BCSFUSE-SEARCH-001" in result["selected_cases"]
