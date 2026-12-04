"""Self-tests for tests/e2e Code-First harness, registry, recorder, and CLI."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from avernet_e2e import cli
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
