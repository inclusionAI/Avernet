"""Self-tests for tests/e2e Code-First harness, registry, recorder, and CLI."""

from __future__ import annotations

import json
import subprocess
import textwrap
from datetime import date
from pathlib import Path

import pytest

from avernet_e2e import cli
from avernet_e2e.gates import (
    check_base_ground_truth,
    check_openapi_coverage,
    lint_e2e_cases,
    normalize_route,
)
from avernet_e2e.marker import e2e_case
from avernet_e2e.recorder import E2ERecorder, ResourceRegistry, redact_value


def test_e2e_case_marker_validation() -> None:
    @e2e_case(
        id="DEMO-CAP-001",
        layer="service-api",
        suite="demo",
        covers=["GET /openapi/v1/health"],
        state="ready",
        summary="health contract",
    )
    def _sample() -> None:
        pass

    meta = getattr(_sample, "__e2e_case__")
    assert meta.id == "DEMO-CAP-001"
    assert meta.layer == "service-api"
    assert meta.state == "ready"
    assert meta.covers == ("GET /openapi/v1/health",)

    with pytest.raises(ValueError):
        e2e_case(id="BAD-1", layer="unknown", suite="s", covers=["GET /a"])
    with pytest.raises(ValueError):
        e2e_case(id="BAD-2", layer="simulator", suite="s", covers=[])


def test_resource_registry_lifo_and_failure_isolation() -> None:
    events: list[str] = []
    reg = ResourceRegistry()
    assert reg.cleanup_all()["status"] == "NOT_NEEDED"

    reg.register("group", "g1", lambda: events.append("g1"))
    reg.register("session", "s1", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    reg.register("msg", "m1", lambda: events.append("m1"))

    report = reg.cleanup_all()
    assert report["status"] == "FAIL"
    assert events == ["m1", "g1"]
    assert [item["status"] for item in report["items"]] == ["PASS", "FAIL", "PASS"]


def test_recorder_redaction_and_residual_warning(tmp_path: Path) -> None:
    redacted = redact_value({"cookie": "secret", "nested": {"IAM_TOKEN": "abc", "ok": 1}})
    assert redacted == {"cookie": "<REDACTED>", "nested": {"IAM_TOKEN": "<REDACTED>", "ok": 1}}

    rec = E2ERecorder(
        case_id="BACKEND-BOT-001",
        layer="simulator",
        suite="bot",
        covers=("POST /openapi/v1/bots/with-manifest",),
        profile="sim-01",
        source_revision={"avernet": "222222222222"},
    )
    rec.expect("status_ok", 202, 202)
    out = rec.write_result(tmp_path, cleanup_report={"status": "FAIL", "items": []})
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["status"] == "PASS"
    assert payload["cleanup"]["status"] == "FAIL"
    assert payload["residual_warning"] is True

    with pytest.raises(AssertionError) as exc_info:
        rec.expect(
            "secret_payload",
            {"token": "secret-xyz", "ok": False},
            {"token": "secret-xyz", "ok": True},
        )
    assert "secret-xyz" not in str(exc_info.value)
    assert "<REDACTED>" in str(exc_info.value)

    tuple_redacted = redact_value(({"token": "tuple-xyz"}, [{"secret": "top-secret"}]))
    assert isinstance(tuple_redacted, tuple)
    assert tuple_redacted == ({"token": "<REDACTED>"}, [{"secret": "<REDACTED>"}])

    with pytest.raises(AssertionError) as tuple_exc_info:
        rec.expect(
            "secret_tuple_payload",
            ({"token": "tuple-xyz"}, 1),
            ({"token": "tuple-xyz"}, 2),
        )
    assert "tuple-xyz" not in str(tuple_exc_info.value)
    assert "<REDACTED>" in str(tuple_exc_info.value)
    assert "tuple-xyz" not in json.dumps(rec.build_result())


def test_cli_sync_check_and_render_evidence(tmp_path: Path) -> None:
    test_file = tmp_path / "apps" / "backend" / "tests" / "e2e" / "test_demo.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text(
        textwrap.dedent(
            """
            from avernet_e2e.marker import e2e_case

            @e2e_case(
                id="BACKEND-DEMO-001",
                layer="service-api",
                suite="demo",
                covers=["GET /openapi/v1/bots/{bot_id}"],
                state="ready",
                summary="demo case",
            )
            def test_demo():
                pass
            """
        ).strip()
        + "\n",
        encoding="utf-8",
    )

    assert cli.cmd_sync_map(tmp_path) == 0
    assert cli.cmd_check_map(tmp_path) == 0
    submap = tmp_path / "apps" / "backend" / "tests" / "e2e" / "FEATURE-MAP.md"
    assert "BACKEND-DEMO-001" in submap.read_text(encoding="utf-8")

    submap.write_text("# stale\n", encoding="utf-8")
    assert cli.cmd_check_map(tmp_path) == 1

    assert cli.cmd_sync_map(tmp_path) == 0
    md = cli.render_pr_evidence(
        [
            {
                "case_id": "BACKEND-DEMO-001",
                "layer": "service-api",
                "status": "PASS",
                "duration_seconds": 0.42,
                "source_revision": {"avernet": "bbbb2222"},
                "profile": "local",
                "assertions": [{"id": "a1", "passed": True}],
                "cleanup": {"status": "PASS"},
                "residual_warning": False,
            }
        ]
    )
    assert "teamclaw-verification-stamp:v2" in md
    assert "BACKEND-DEMO-001" in md
    assert "`avernet@bbbb2222`" in md


def _write_openapi_spec(path: Path, routes: list[tuple[str, str]]) -> Path:
    paths: dict[str, dict[str, dict]] = {}
    for method, route_path in routes:
        paths.setdefault(route_path, {})[method.lower()] = {"responses": {"200": {"description": "ok"}}}
    path.write_text(json.dumps({"openapi": "3.1.0", "paths": paths}), encoding="utf-8")
    return path


def _write_e2e_file(root: Path, rel: str, code: str) -> Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(textwrap.dedent(code).lstrip(), encoding="utf-8")
    return target


def test_gate1_lint_rules(tmp_path: Path) -> None:
    spec = _write_openapi_spec(
        tmp_path / "openapi.json",
        [
            ("POST", "/openapi/v1/bots/with-manifest"),
            ("GET", "/openapi/v1/bots/{bot_id}"),
        ],
    )

    _write_e2e_file(
        tmp_path,
        "apps/backend/tests/e2e/test_valid.py",
        """
        from avernet_e2e.marker import e2e_case

        @e2e_case(
            id="BACKEND-VALID-001",
            layer="simulator",
            suite="bots",
            covers=["POST /openapi/v1/bots/with-manifest", "GET /openapi/v1/bots/{bot_id}"],
            state="ready",
            summary="valid case",
        )
        def test_valid(sim_api, e2e_recorder):
            e2e_recorder.expect("create_status", 202, 202)
            e2e_recorder.expect("bot_name", "demo", "demo")
        """,
    )
    assert lint_e2e_cases(tmp_path, openapi_spec=spec) == []
    assert normalize_route("get /openapi/v1/bots/{bot_id}") == "GET /openapi/v1/bots/{}"

    # 1) Black-box violations
    bad_blackbox = _write_e2e_file(
        tmp_path,
        "apps/backend/tests/e2e/test_bad_bb.py",
        """
        from unittest.mock import MagicMock
        from avernet_e2e.marker import e2e_case

        @e2e_case(
            id="BACKEND-BB-001",
            layer="service-api",
            suite="bots",
            covers=["GET /openapi/v1/bots/{bot_id}"],
            state="draft",
            summary="uses mock and sql",
        )
        def test_bad(monkeypatch):
            sql = "INSERT INTO ac_bots VALUES (1)"
            ep = "/local/sql/execute"
            assert sql != ep
        """,
    )
    errs = lint_e2e_cases(tmp_path, openapi_spec=spec)
    assert any("MagicMock" in e for e in errs)
    assert any("monkeypatch" in e for e in errs)
    assert any("INSERT INTO" in e for e in errs)
    assert any("/local/sql/execute" in e for e in errs)
    bad_blackbox.unlink()

    # 2) Status-only assertion + missing cleanup + unknown OpenAPI route + duplicate ID
    _write_e2e_file(
        tmp_path,
        "apps/backend/tests/e2e/test_bad_quality.py",
        """
        from avernet_e2e.marker import e2e_case

        @e2e_case(
            id="BACKEND-VALID-001",
            layer="service-api",
            suite="bots",
            covers=["POST /openapi/v1/bots/with-manifest", "GET /openapi/v1/does-not-exist"],
            state="draft",
            summary="bad quality",
        )
        def test_shallow(client):
            r = client.post("/openapi/v1/bots/with-manifest")
            assert r.status_code == 200
        """,
    )
    errs = lint_e2e_cases(tmp_path, openapi_spec=spec)
    assert any("duplicate @e2e_case id" in e for e in errs)
    assert any("unknown OpenAPI route" in e for e in errs)
    assert any("only asserts HTTP status code" in e for e in errs)
    assert any("covers POST/PUT/PATCH without" in e for e in errs)


def test_gate1_cli_unions_specs_and_checks_baas_http_routes(tmp_path, capsys):
    backend = _write_openapi_spec(tmp_path / "backend.json", [
        ("GET", "/openapi/v1/bots/{bot_id}"),
    ])
    baas = _write_openapi_spec(tmp_path / "baas.json", [
        ("GET", "/openapi/v1/runs/{run_id}"),
        ("GET", "/api/v1/tenants/{tenant}"),
    ])
    _write_e2e_file(
        tmp_path, "apps/backend/tests/e2e/test_read.py",
        """
        @e2e_case(id="BACKEND-READ-001", layer="service-api", suite="read",
                  covers=["GET /openapi/v1/bots/{id}"], state="ready", summary="read")
        def test_read():
            assert {"bot": "demo"}["bot"] == "demo"
        """,
    )
    bounds = _write_e2e_file(
        tmp_path, "apps/baas/tests/e2e/contracts/test_read.py",
        """
        @e2e_case(id="BAAS-READ-001", layer="service-api", suite="read",
                  covers=["GET /api/v1/tenants/{name}", "GET /openapi/v1/runs/{id}"],
                  state="ready", summary="read")
        def test_read():
            assert {"tenant": "demo"}["tenant"] == "demo"
        """,
    )
    lint = ["lint", "--root", str(tmp_path)]
    backend_flag = ["--openapi-spec", str(backend)]
    baas_flag = ["--openapi-spec", str(baas)]
    assert cli.main(lint + backend_flag) == 1
    output = capsys.readouterr().err
    assert "GET /api/v1/tenants/{name}" in output
    assert "GET /openapi/v1/runs/{id}" in output
    assert cli.main(lint + baas_flag + backend_flag) == 0
    bounds.write_text(bounds.read_text().replace("/tenants/", "/tenant/"))
    assert cli.main(lint + backend_flag + baas_flag) == 1
    assert "GET /api/v1/tenant/{name}" in capsys.readouterr().err


def test_gate1_baas_contract_boundary_ignores_legacy_files(tmp_path, capsys):
    for path in ("conftest.py", "asgi/test_legacy.py"):
        _write_e2e_file(tmp_path, f"apps/baas/tests/e2e/{path}", "from unittest.mock import MagicMock")
    assert cli.cmd_lint(tmp_path) == 0
    _write_e2e_file(
        tmp_path, "apps/baas/tests/e2e/contracts/helpers/test_unmarked.py",
        "from unittest.mock import MagicMock",
    )
    assert cli.cmd_lint(tmp_path) == 1
    assert "contracts/helpers/test_unmarked.py" in capsys.readouterr().err


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True, text=True)


def test_gate2_check_base_ground_truth(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-b", "dev")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.com")

    test_rel = "apps/backend/tests/e2e/test_core.py"
    base_code = """
        from avernet_e2e.marker import e2e_case

        @e2e_case(
            id="BACKEND-CORE-001",
            layer="service-api",
            suite="core",
            covers=["GET /openapi/v1/bots/{bot_id}", "DELETE /openapi/v1/bots/{bot_id}"],
            state="ready",
            summary="core ready case",
        )
        def test_core(e2e_recorder):
            e2e_recorder.expect("status", 200, 200)
            e2e_recorder.expect("bot_id", "b1", "b1")
    """
    _write_e2e_file(tmp_path, test_rel, base_code)
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "base")

    # Unchanged passes
    assert check_base_ground_truth(tmp_path, base_ref="dev") == []

    # Strengthened (extra assertion + new draft case) passes
    _write_e2e_file(
        tmp_path,
        test_rel,
        base_code
        + """

        @e2e_case(
            id="BACKEND-CORE-002",
            layer="service-api",
            suite="core",
            covers=["GET /openapi/v1/bots/{bot_id}"],
            state="draft",
            summary="new draft",
        )
        def test_extra(e2e_recorder):
            e2e_recorder.expect("owner", "u1", "u1")
        """,
    )
    assert check_base_ground_truth(tmp_path, base_ref="dev") == []

    # Downgrade + skip + drop cover + weaken assertions all fail
    _write_e2e_file(
        tmp_path,
        test_rel,
        """
        import pytest
        from avernet_e2e.marker import e2e_case

        @pytest.mark.skip(reason="flaky")
        @e2e_case(
            id="BACKEND-CORE-001",
            layer="service-api",
            suite="core",
            covers=["GET /openapi/v1/bots/{bot_id}"],
            state="draft",
            summary="core ready case",
        )
        def test_core(e2e_recorder):
            e2e_recorder.expect("status", 200, 200)
        """,
    )
    errs = check_base_ground_truth(tmp_path, base_ref="dev")
    assert any("state changed from 'ready' to 'draft'" in e for e in errs)
    assert any("added skip marker" in e for e in errs)
    assert any("removed covered route" in e for e in errs)
    assert any("weakened assertions" in e for e in errs)

    # Contract-change bypass allows explicit update
    assert check_base_ground_truth(tmp_path, base_ref="dev", allow_contract_change=True) == []

    # Deletion fails
    (tmp_path / test_rel).unlink()
    errs = check_base_ground_truth(tmp_path, base_ref="dev")
    assert any("was deleted" in e for e in errs)

    # Module-level pytestmark (single and list) and class-level @pytest.mark.skip also fail
    for disabled_code in (
        """
        import pytest
        from avernet_e2e.marker import e2e_case

        pytestmark = pytest.mark.skip(reason="module skip")

        @e2e_case(
            id="BACKEND-CORE-001",
            layer="service-api",
            suite="core",
            covers=["GET /openapi/v1/bots/{bot_id}", "DELETE /openapi/v1/bots/{bot_id}"],
            state="ready",
            summary="core ready case",
        )
        def test_core(e2e_recorder):
            e2e_recorder.expect("status", 200, 200)
            e2e_recorder.expect("bot_id", "b1", "b1")
        """,
        """
        import pytest
        from avernet_e2e.marker import e2e_case

        pytestmark = [pytest.mark.e2e, pytest.mark.skip(reason="module list skip")]

        @e2e_case(
            id="BACKEND-CORE-001",
            layer="service-api",
            suite="core",
            covers=["GET /openapi/v1/bots/{bot_id}", "DELETE /openapi/v1/bots/{bot_id}"],
            state="ready",
            summary="core ready case",
        )
        def test_core(e2e_recorder):
            e2e_recorder.expect("status", 200, 200)
            e2e_recorder.expect("bot_id", "b1", "b1")
        """,
        """
        import pytest
        from avernet_e2e.marker import e2e_case

        @pytest.mark.skip(reason="class skip")
        class TestCore:
            @e2e_case(
                id="BACKEND-CORE-001",
                layer="service-api",
                suite="core",
                covers=["GET /openapi/v1/bots/{bot_id}", "DELETE /openapi/v1/bots/{bot_id}"],
                state="ready",
                summary="core ready case",
            )
            def test_core(self, e2e_recorder):
                e2e_recorder.expect("status", 200, 200)
                e2e_recorder.expect("bot_id", "b1", "b1")
        """,
    ):
        _write_e2e_file(tmp_path, test_rel, disabled_code)
        errs = check_base_ground_truth(tmp_path, base_ref="dev")
        assert any("added skip marker" in e for e in errs)


def test_gate3_check_openapi_coverage(tmp_path: Path) -> None:
    base_spec = _write_openapi_spec(tmp_path / "base.json", [("GET", "/openapi/v1/bots/{bot_id}")])
    head_spec = _write_openapi_spec(
        tmp_path / "head.json",
        [
            ("GET", "/openapi/v1/bots/{bot_id}"),
            ("POST", "/openapi/v1/bots/with-manifest"),
            ("GET", "/openapi/v1/experts"),
        ],
    )
    exempt = tmp_path / "exempt.json"
    exempt.write_text(json.dumps({"exemptions": []}), encoding="utf-8")

    # Uncovered added routes fail
    errs = check_openapi_coverage(tmp_path, base_spec, head_spec, exempt, today=date(2026, 12, 4))
    assert any("POST /openapi/v1/bots/with-manifest" in e for e in errs)
    assert any("GET /openapi/v1/experts" in e for e in errs)

    # Cover one via @e2e_case(draft) and exempt the other with valid future expiry
    _write_e2e_file(
        tmp_path,
        "apps/backend/tests/e2e/test_cov.py",
        """
        from avernet_e2e.marker import e2e_case

        @e2e_case(
            id="BACKEND-COV-001",
            layer="simulator",
            suite="bots",
            covers=["POST /openapi/v1/bots/with-manifest"],
            state="draft",
            summary="cover new route",
        )
        def test_cov(sim_api, e2e_recorder):
            e2e_recorder.expect("bot_id", "b1", "b1")
        """,
    )
    exempt.write_text(
        json.dumps(
            {
                "exemptions": [
                    {
                        "route": "GET /openapi/v1/experts",
                        "reason": "Covered in follow-up PR",
                        "expires_at": "2026-12-31",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert check_openapi_coverage(tmp_path, base_spec, head_spec, exempt, today=date(2026, 12, 4)) == []

    # Expired and stale exemptions fail
    exempt.write_text(
        json.dumps(
            {
                "exemptions": [
                    {
                        "route": "GET /openapi/v1/experts",
                        "reason": "Expired",
                        "expires_at": "2026-11-01",
                    },
                    {
                        "route": "GET /openapi/v1/removed-route",
                        "reason": "Stale",
                        "expires_at": "2027-01-01",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    errs = check_openapi_coverage(tmp_path, base_spec, head_spec, exempt, today=date(2026, 12, 4))
    assert any("expired on 2026-11-01" in e for e in errs)
    assert any("stale exemption" in e for e in errs)


@pytest.mark.parametrize("sha,profile", [("other", "local"), ("head", "simulator")])
def test_stamp_rejects_mixed_targets(tmp_path, capsys, sha, profile):
    for i, (revision, target) in enumerate([("head", "local"), (sha, profile)]):
        directory = tmp_path / str(i)
        directory.mkdir()
        (directory / "result.json").write_text(json.dumps({
            "source_revision": {"avernet": revision}, "profile": target,
        }))
    assert cli.cmd_render_pr_evidence(tmp_path) == 1
    output = capsys.readouterr()
    assert output.out.startswith("<!-- e2e-verdict: BLOCKED_FOR_MERGE -->")
    assert "multiple revisions or profiles" in output.out
    assert "multiple revisions or profiles" in output.err


def test_stamp_reports_cleanup_failure_on_business_failure():
    stamp = cli.render_pr_evidence([{
        "status": "FAIL", "cleanup": {"status": "FAIL"}, "residual_warning": False,
    }])
    assert "`1` cleanup failures" in stamp
    assert "Cleanup clean" not in stamp


def test_backend_lint_includes_unmarked_modules(tmp_path, capsys):
    for file in ("test_unmarked.py", "nested/helpers.py"):
        _write_e2e_file(tmp_path, "apps/backend/tests/e2e/" + file, "from unittest.mock import MagicMock")
    assert cli.cmd_lint(tmp_path) == 1
    errors = capsys.readouterr().err
    assert "test_unmarked.py" in errors
    assert "nested/helpers.py" in errors


@pytest.mark.parametrize("artifact_enabled", [False, True])
def test_pytest_reports_cleanup_failure(tmp_path, artifact_enabled):
    import os
    import sys

    _write_e2e_file(tmp_path, "test_cleanup.py", """
        def test_case(e2e_recorder, resource_registry):
            def remove():
                raise RuntimeError("resource still exists")
            resource_registry.register("bot", "sample", remove)
            e2e_recorder.expect("business", "done", "done")
    """)
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).parent.resolve()))
    env.pop("E2E_ARTIFACT_DIR", None)
    if artifact_enabled:
        env["E2E_ARTIFACT_DIR"] = str(tmp_path / "evidence")
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "avernet_e2e.plugin"],
        cwd=tmp_path, env=env, text=True, capture_output=True,
    )
    assert run.returncode == 1, run.stdout + run.stderr
    assert "E2E cleanup failed for: bot sample" in run.stdout
    if artifact_enabled:
        result = json.loads(next(tmp_path.rglob("result.json")).read_text())
        assert (result["status"], result["cleanup"]["status"]) == ("PASS", "FAIL")


@pytest.mark.parametrize("field", ["iframe_url", "redirect_url", "state"])
def test_simulator_interactive_consent_stops_without_poll_timeout(monkeypatch, field):
    from avernet_e2e.sim_client import BotAuthorizationRequired, SimApiClient

    client = SimApiClient(gateway_url="http://example.test")
    calls = []

    def request(method, path, **kwargs):
        calls.append(method)
        if method == "POST":
            data = {"bot_id": "sample"}
            if field != "state":
                data[field] = "https://example.test/consent"
            return 202, {"data": data}
        return 200, {"data": {"state": "AWAITING_AUTHORIZATION", "iframe_url": "https://example.test/consent"}}

    monkeypatch.setattr(client, "request", request)
    with pytest.raises(BotAuthorizationRequired, match="interactive Passport consent"):
        _, _, bot_id = client.create_bot_with_manifest()
        client.wait_bot_terminal(bot_id)
    assert calls == (["POST", "GET"] if field == "state" else ["POST"])



def test_simulator_waits_past_pending_state_without_consent_handle(monkeypatch):
    from avernet_e2e.sim_client import SimApiClient

    client = SimApiClient(gateway_url="http://example.test")
    answers = iter([
        (200, {"data": {"state": "AWAITING_AUTHORIZATION", "iframe_url": "", "redirect_url": ""}}),
        (200, {"data": {"state": "READY"}}),
    ])
    monkeypatch.setattr(client, "request", lambda *args, **kwargs: next(answers))
    monkeypatch.setattr("avernet_e2e.sim_client.time.sleep", lambda _: None)
    assert client.wait_bot_terminal("sample") == "READY"


def test_traffic_gap_matches_only_spec_paths_and_query_keys():
    from avernet_e2e.traffic_gap import OUTSIDE_OPENAPI, UNMATCHED_OPENAPI, RouteMatcher

    matcher = RouteMatcher(
        {"paths": {
            "/openapi/v1/items/{item_id}/recent": {"get": {}},
            "/openapi/v1/items/owned/{view}": {"get": {}},
            "/openapi/v1/items/{item_id}": {
                "parameters": [{"in": "query", "name": "page"}],
                "get": {"parameters": [{"in": "query", "name": "limit"}]},
            },
            "/openapi/v1/items/owned": {"get": {}},
        }}
    )
    assert matcher.normalize("GET", "/openapi/v1/items/owned") == ("/openapi/v1/items/owned", [])
    assert matcher.normalize("GET", "/openapi/v1/items/owned/recent") == (
        "/openapi/v1/items/owned/{view}", []
    )
    target = "https://example.test/openapi/v1/items/private-id?page=hidden&limit=&secret=private"
    assert matcher.normalize("GET", target) == (
        "/openapi/v1/items/{item_id}", ["limit", "page"]
    )
    assert matcher.normalize("DELETE", target) == (UNMATCHED_OPENAPI, [])
    assert matcher.normalize("GET", "/other/private-id") == (OUTSIDE_OPENAPI, [])


def test_traffic_gap_mines_session_paths_and_checks_case_evidence():
    from avernet_e2e.traffic_gap import Observation, RouteMatcher, UNMATCHED_OPENAPI, analyze

    first = "/openapi/v1/items"
    second = "/openapi/v1/items/{item_id}"
    spec = RouteMatcher({"paths": {first: {"get": {}}, second: {"get": {}}}})
    case = cli.DiscoveredCase(
        "backend", "BACKEND-ITEM-001", "service-api", "inventory",
        (f"GET {first}",), "ready", "", "", "",
    )
    rows = [
        Observation(1, "GET", first, [], 200, 10, "a"),
        Observation(2, "GET", first, [], 200, 25, "a"),
        Observation(3, "GET", second, [], 404, 100, "a"),
        Observation(4, "GET", UNMATCHED_OPENAPI, [], 200, 50, "a"),
        Observation(6, "GET", second, [], 503, 120, "a"),
        Observation(20, "GET", first, [], 200, 15, "a"),
        Observation(21, "GET", second, [], 200, 30, "b"),
    ]
    report = analyze(rows, spec, [case], {case.id}, idle_seconds=5)
    assert (report["parsed_requests"], report["backend_requests"], report["verified_backend_requests"]) == (7, 6, 3)
    assert report["backend_routes"][0]["p95_ms"] == 25
    detail = report["backend_routes"][1]
    assert (detail["coverage"], detail["errors_4xx"], detail["errors_5xx"]) == ("uncovered", 1, 1)
    assert report["golden_paths"] == [
        {"steps": [f"GET {first}", f"GET {second}"], "sessions": 1,
         "candidate_cases": [], "verified_candidates": []}
    ]



def test_traffic_gap_does_not_order_different_routes_in_the_same_second():
    from avernet_e2e.traffic_gap import Observation, RouteMatcher, count_paths

    first = "/openapi/v1/items"
    second = "/openapi/v1/teams"
    spec = RouteMatcher({"paths": {first: {"get": {}}, second: {"get": {}}}})
    rows = [
        Observation(1, "GET", first, [], 200, 25, "a"),
        Observation(2, "GET", first, [], 200, 25, "a"),
        Observation(2, "GET", second, [], 200, 25, "a"),
        Observation(3, "GET", second, [], 200, 25, "a"),
    ]
    assert not count_paths(rows, spec, 300)


def test_gate1_and_gate2_reject_non_discoverable_cases(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-b", "dev")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.com")

    test_rel = "apps/backend/tests/e2e/test_core.py"
    _write_e2e_file(
        tmp_path,
        test_rel,
        """
        from avernet_e2e.marker import e2e_case

        @e2e_case(
            id="BACKEND-DISC-001",
            layer="service-api",
            suite="core",
            covers=["GET /openapi/v1/bots/{bot_id}"],
            state="ready",
            summary="discoverable case",
        )
        def test_core(e2e_recorder):
            e2e_recorder.expect("bot_id", "b1", "b1")
        """,
    )
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "base")

    for bad_code in (
        """
        from avernet_e2e.marker import e2e_case

        @e2e_case(
            id="BACKEND-DISC-001",
            layer="service-api",
            suite="core",
            covers=["GET /openapi/v1/bots/{bot_id}"],
            state="ready",
            summary="discoverable case",
        )
        def disabled_core(e2e_recorder):
            e2e_recorder.expect("bot_id", "b1", "b1")
        """,
        """
        from avernet_e2e.marker import e2e_case

        class DisabledSuite:
            @e2e_case(
                id="BACKEND-DISC-001",
                layer="service-api",
                suite="core",
                covers=["GET /openapi/v1/bots/{bot_id}"],
                state="ready",
                summary="discoverable case",
            )
            def test_core(self, e2e_recorder):
                e2e_recorder.expect("bot_id", "b1", "b1")
        """,
        """
        from avernet_e2e.marker import e2e_case

        class TestWithInit:
            def __init__(self):
                pass

            @e2e_case(
                id="BACKEND-DISC-001",
                layer="service-api",
                suite="core",
                covers=["GET /openapi/v1/bots/{bot_id}"],
                state="ready",
                summary="discoverable case",
            )
            def test_core(self, e2e_recorder):
                e2e_recorder.expect("bot_id", "b1", "b1")
        """,
    ):
        _write_e2e_file(tmp_path, test_rel, bad_code)
        assert any("[discoverable]" in e for e in lint_e2e_cases(tmp_path))
        assert any(
            "no longer discoverable by pytest" in e
            for e in check_base_ground_truth(tmp_path, base_ref="dev")
        )


def test_gate3_multi_spec_catches_baas_openapi_addition(tmp_path: Path) -> None:
    base_backend = _write_openapi_spec(tmp_path / "base_backend.json", [("GET", "/openapi/v1/bots/{bot_id}")])
    head_backend = _write_openapi_spec(
        tmp_path / "head_backend.json",
        [("GET", "/openapi/v1/bots/{bot_id}"), ("GET", "/openapi/v1/experts")],
    )
    base_baas = _write_openapi_spec(tmp_path / "base_baas.json", [("POST", "/openapi/v1/messages")])
    head_baas = _write_openapi_spec(
        tmp_path / "head_baas.json",
        [("POST", "/openapi/v1/messages"), ("POST", "/openapi/v1/chat/new")],
    )
    exempt = tmp_path / "exempt.json"
    exempt.write_text(
        json.dumps(
            {
                "exemptions": [
                    {
                        "route": "GET /openapi/v1/experts",
                        "reason": "Covered in follow-up",
                        "expires_at": "2026-12-31",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    errs = check_openapi_coverage(
        tmp_path,
        base_openapi=[base_backend, base_baas],
        head_openapi=[head_backend, head_baas],
        exempt_file=exempt,
        today=date(2026, 12, 4),
    )
    assert any("POST /openapi/v1/chat/new" in e for e in errs)
    assert not any("stale exemption" in e for e in errs)


@pytest.fixture
def selection_repo(tmp_path):
    for app, domain, case_id, layer, state in (
        ("backend", "bots", "BOT-001", "simulator", "ready"),
        ("backend", "spaces", "SPACE-001", "simulator", "ready"),
        ("backend", "bots", "BOT-002", "simulator", "draft"),
        ("backend", "bots", "BOT-003", "service-api", "ready"),
        ("baas", "runs", "RUN-001", "simulator", "ready"),
    ):
        _write_e2e_file(tmp_path, f"apps/{app}/tests/e2e/test_{case_id}.py", f"""
            class TestJourney:
                @e2e_case(id="{case_id}", layer="{layer}", suite="{app}-{domain}",
                          covers=["GET /openapi/v1/{domain}/{{id}}"], state="{state}")
                def test_journey(self):
                    pass
        """)
    return tmp_path


@pytest.mark.parametrize("changed,required,ids", [
    (["docs/runbook.py", "apps/baas/tests/unit/test_runtime.py", "README.md"], False, []),
    (["apps/backend/src/openapi/bots/router.py", "apps/backend/src/openapi/bots/routes.py"],
     True, ["BOT-001"]),
    (["apps/backend/tests/e2e/test_BOT-003.py"], False, []),
    (["apps/backend/tests/e2e/test_SPACE-001.py"], True, ["SPACE-001"]),
    (["apps/backend/src/unknown.py"], True, ["BOT-001", "SPACE-001"]),
    (["apps/gateway/src/app.py"], True, ["BOT-001", "RUN-001", "SPACE-001"]),
    (["apps/proxy/src/app.py"], True, ["BOT-001", "RUN-001", "SPACE-001"]),
    (["apps/baas/src/service.py"], True, ["BOT-001", "RUN-001", "SPACE-001"]),
    (["apps/backend/src/adapters/http/auth.py"], True, ["BOT-001", "RUN-001", "SPACE-001"]),
    (["submodules/avernet"], True, ["BOT-001", "RUN-001", "SPACE-001"]),
])
def test_select_cases_from_paths(selection_repo, capsys, changed, required, ids):
    assert cli.main(["select-cases", "--root", str(selection_repo), "--paths", *changed]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["simulator_required"] is required
    assert output["selected_cases"] == ids
    assert sorted(output["reason_by_case"]) == ids
    assert all(changed[0] in output["reason_by_case"][case][0] for case in ids)
    assert output["decision_reason"]
    assert output["service_api_policy"] == "full"
    assert output["ready_service_api_cases"] == ["BOT-003"]
    assert len(output["pytest_args"]) == len(ids)


@pytest.mark.parametrize("output_format,expected", [
    ("md", "**Simulator**: required"),
    ("pytest", "apps/backend/tests/e2e/test_BOT-001.py::TestJourney::test_journey"),
])
def test_select_cases_output_format(selection_repo, capsys, output_format, expected):
    output_path = selection_repo / "selection"
    assert cli.main([
        "select-cases", "--root", str(selection_repo),
        "--paths", "apps/backend/src/bots/router.py", "--format", output_format, "--out", str(output_path),
    ]) == 0
    assert expected in output_path.read_text()
    assert capsys.readouterr().out == ""


def test_select_cases_from_git_diff(selection_repo, capsys):
    root = selection_repo
    _git(root, "init", "-b", "dev")
    _git(root, "config", "user.name", "Test")
    _git(root, "config", "user.email", "test@example.com")
    path = "apps/backend/src/bots/router.py"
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


@pytest.mark.parametrize("image_env,image_ids", [
    ("backend@sha256:aaa, baas@sha256:bbb", ["backend@sha256:aaa", "baas@sha256:bbb"]),
    ('{"backend":"sha256:aaa"}', {"backend": "sha256:aaa"}),
    ('["backend@sha256:aaa"]', ["backend@sha256:aaa"]),
    ("", None),
])
def test_recorder_writes_two_repository_revisions(monkeypatch, tmp_path, image_env, image_ids):
    for name, value in [
        ("AVERNET_SHA", "a" * 40), ("OCB_SHA", "b" * 40), ("GITLINK_SHA", "c" * 40), ("IMAGE_IDS", image_env),
    ]:
        monkeypatch.setenv(f"E2E_{name}", value)
    recorder = E2ERecorder(case_id="DEMO-CAP-001", layer="simulator")
    result = json.loads(recorder.write_result(tmp_path).read_text())
    assert result["schema_version"] == 1
    assert result["source_revision"] == {"avernet": "a" * 12}
    assert result["meta"] == {
        "revision": {"avernet_sha": "a" * 40, "ocb_sha": "b" * 40, "gitlink_sha": "c" * 40},
        "image_ids": image_ids,
    }


@pytest.mark.parametrize("status,cleanup,required,expected,blocker", [
    ("PASS", "PASS", False, "a", ""),
    ("PASS", "PASS", False, "b", ""),
    ("PASS", "PASS", True, "a", "Missing mandatory Simulator cases: BOT-001"),
    ("PASS", "PASS", False, "c", "Expected HEAD"),
    ("FAIL", "PASS", False, "a", "reported `FAIL`"),
    ("NOT_RUN", "PASS", False, "a", "reported `NOT_RUN`"),
    ("BLOCKED", "PASS", False, "a", "reported `BLOCKED`"),
    ("PASS", "FAIL", False, "a", "cleanup failed"),
])
def test_stamp_v2_verdict_and_strict(tmp_path, capsys, status, cleanup, required, expected, blocker):
    (tmp_path / "result.json").write_text(json.dumps({
        "status": status, "case_id": "API-001", "layer": "service-api", "profile": "local",
        "meta": {"revision": {"avernet_sha": "a" * 40, "ocb_sha": "b" * 40, "gitlink_sha": "a" * 40}},
        "cleanup": {"status": cleanup},
    }))
    selection_path = tmp_path / "selection.json"
    selection_path.write_text(json.dumps({
        "simulator_required": required, "decision_reason": "Fixture decision",
        "selected_cases": ["BOT-001"] if required else [],
    }))
    args = ["render-pr-evidence", "--results-dir", str(tmp_path),
            "--selection-file", str(selection_path), "--expected-head", expected * 40]
    assert cli.main(args) == 0
    capsys.readouterr()
    assert cli.main([*args, "--strict"]) == bool(blocker)
    stamp = capsys.readouterr().out
    verdict = "BLOCKED_FOR_MERGE" if blocker else "PASS"
    assert stamp.startswith(f"<!-- e2e-verdict: {verdict} -->")
    if blocker:
        assert blocker in stamp
    if not required:
        assert "Simulator**: 免跑（原因：Fixture decision）" in stamp


def test_stamp_combines_matching_layers_and_checks_gitlink():
    sha = "abc1234" * 5 + "abcde"
    revision = {"avernet_sha": sha, "ocb_sha": "b" * 40, "gitlink_sha": sha}
    first = {"case_id": "API-001", "layer": "service-api", "status": "PASS", "profile": "target",
             "meta": {"revision": revision, "image_ids": ["backend@sha256:aaa"]}}
    second = {**first, "case_id": "BOT-001", "layer": "simulator"}
    selection = {"simulator_required": True, "selected_cases": ["BOT-001"], "decision_reason": "Gateway"}
    stamp = cli.render_pr_evidence([first, second], selection=selection, expected_head=sha)
    assert stamp.startswith("<!-- e2e-verdict: PASS -->")
    assert "backend@sha256:aaa" in stamp
    selection["ready_service_api_cases"] = ["API-001", "API-002"]
    assert "Missing mandatory service-api cases: API-002" in cli.render_pr_evidence(
        [first, second], selection=selection
    )
    second["meta"] = {"revision": {**revision, "gitlink_sha": "c" * 40}}
    assert "Conflicting fields: gitlink_sha" in cli.render_pr_evidence([first, second])
    legacy = {"source_revision": {"avernet": sha[:12]}, "status": "PASS"}
    assert cli.render_pr_evidence([legacy], expected_head=sha).startswith("<!-- e2e-verdict: PASS -->")



def test_stamp_blocks_when_required_simulator_has_no_ready_cases(tmp_path, capsys):
    selection = tmp_path / "selection.json"
    selection.write_text(json.dumps({
        "simulator_required": True, "selected_cases": [], "decision_reason": "Changed Git submodule",
    }))
    assert cli.main([
        "render-pr-evidence", "--results-dir", str(tmp_path), "--selection-file", str(selection), "--strict",
    ]) == 1
    stamp = capsys.readouterr().out
    assert "no ready Simulator cases were selected" in stamp
    assert "no result.json artifacts collected" in stamp


def test_traffic_gap_mines_baas_paths_across_configured_prefixes():
    from avernet_e2e.traffic_gap import (
        OUTSIDE_OPENAPI,
        UNMATCHED_OPENAPI,
        Observation,
        RouteMatcher,
        analyze,
    )

    create = "/api/v1/bots"
    read = "/openapi/v1/sessions/{session_id}"
    downlink = "/bcn/downlink"
    spec = RouteMatcher(
        {"paths": {
            create: {"post": {}},
            read: {"get": {}},
            downlink: {"post": {}},
            "/health": {"get": {}},
        }},
        prefixes=("/api/v1/", "/openapi/v1/", "/bcn/"),
    )
    assert spec.normalize("POST", create) == (create, [])
    assert spec.normalize("GET", "/openapi/v1/sessions/synthetic?token=ignored") == (read, [])
    assert spec.normalize("POST", downlink) == (downlink, [])
    assert spec.normalize("GET", "/bcn/unknown") == (UNMATCHED_OPENAPI, [])
    assert spec.normalize("GET", "/health") == (OUTSIDE_OPENAPI, [])

    case = cli.DiscoveredCase(
        "baas", "BAAS-ITEM-001", "service-api", "inventory",
        (f"POST {create}", f"GET {read}"), "ready", "", "", "",
    )
    rows = [
        Observation(1, "POST", create, [], 200, 10, "synthetic"),
        Observation(2, "GET", read, [], 200, 10, "synthetic"),
        Observation(3, "POST", downlink, [], 200, 10, "synthetic"),
        Observation(4, "GET", "/api/v1/unknown", ["ignored"], 404, 10, "synthetic"),
    ]
    report = analyze(rows, spec, [case], {case.id}, app="baas")
    assert report["baas_requests"] == 3
    assert report["verified_baas_requests"] == 2
    assert report["gateway_routes"][0]["route"] == f"GET {UNMATCHED_OPENAPI}"
    assert report["golden_paths"][0]["steps"] == [f"POST {create}", f"GET {read}", f"POST {downlink}"]
    assert any(path["verified_candidates"] == [case.id] for path in report["golden_paths"])
