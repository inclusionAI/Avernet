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
    assert "teamclaw-verification-stamp:v1" in md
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
