"""Adversarial dual-prefix, app isolation and monotonic-debt gate tests."""

import json
import subprocess
from pathlib import Path

import pytest

from avernet_e2e.gates import (
    check_base_ground_truth,
    check_openapi_coverage,
    lint_e2e_cases,
)
from avernet_e2e.legacy_baseline import BASELINE_PATH


def spec(path, routes, app="backend"):
    paths = {}
    for method, route in routes:
        paths.setdefault(route, {})[method.lower()] = {}
    path.write_text(json.dumps({"x-e2e-app": app, "paths": paths}))
    return path


def case(
    root,
    covers,
    *,
    app="backend",
    state="draft",
    layer="service-api",
    name="test_journey",
    skip=False,
):
    path = root / f"apps/{app}/tests/e2e/test_journey.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        ("@pytest.mark.skip\n" if skip else "")
        + f'@e2e_case(id="LEGACY-001", suite="legacy", layer="{layer}", state="{state}", covers={covers!r})\n'
        f'def {name}(resource_registry):\n    assert {{"content": "ok"}}["content"] == "ok"\n'
    )
    return path


def ledger(root, debt=(), enforced=(), exclusions=()):
    path = root / BASELINE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "enforced_domains": list(enforced),
                "scope_exclusions": list(exclusions),
                "unindexed_legacy_routes": list(debt),
            }
        )
    )
    return path


def coverage(root, base, head):
    exempt = root / "exempt.json"
    exempt.write_text('{"exemptions": []}')
    return check_openapi_coverage(root, base, head, exempt)


def test_gate1_legacy_typo_and_cross_app_isolation(tmp_path):
    route = "GET /api/identity/staff/{id}/SOUL.md"
    backend = spec(
        tmp_path / "backend.json", [("GET", "/api/identity/staff/{id}/SOUL.md")]
    )
    baas = spec(
        tmp_path / "baas.json", [("GET", "/api/identity/staff/{id}/SOUL.md")], "baas"
    )
    path = case(tmp_path, [route])
    assert lint_e2e_cases(tmp_path, [backend, baas]) == []
    assert any("unknown OpenAPI route" in e for e in lint_e2e_cases(tmp_path, [baas]))
    path.write_text(path.read_text().replace("/identity/", "/identitty/"))
    assert any(
        "unknown OpenAPI route" in e for e in lint_e2e_cases(tmp_path, [backend, baas])
    )


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "DELETE"])
def test_new_legacy_operation_cannot_hide_in_debt(tmp_path, method):
    path = "/api/service-bot/publish/{publish_id}/lossless"
    base = spec(tmp_path / "base.json", [])
    head = spec(tmp_path / "head.json", [(method, path)])
    route = method + " " + path
    ledger(tmp_path, [route])
    errors = coverage(tmp_path, base, head)
    assert any("newly added" in e and "lossless" in e for e in errors)
    assert any("not a base route" in e for e in errors)


@pytest.mark.parametrize(
    "state,name,skip,covered",
    [
        ("draft", "test_journey", False, True),
        ("ready", "test_journey", False, True),
        ("retired", "test_journey", False, False),
        ("draft", "not_collected", False, False),
        ("ready", "test_journey", True, False),
    ],
)
def test_active_discoverable_cases_only(tmp_path, state, name, skip, covered):
    base = spec(tmp_path / "base.json", [])
    head = spec(tmp_path / "head.json", [("POST", "/api/new")])
    case(tmp_path, ["POST /api/new"], state=state, name=name, skip=skip)
    assert (coverage(tmp_path, base, head) == []) is covered


def test_app_collision_does_not_cover_added_backend_operation(tmp_path):
    base = spec(tmp_path / "base.json", [])
    head = spec(tmp_path / "head.json", [("GET", "/api/new")])
    case(tmp_path, ["GET /api/new"], app="baas")
    assert any("newly added" in e for e in coverage(tmp_path, base, head))


def test_parameter_rename_and_prefix_boundary(tmp_path):
    base = spec(tmp_path / "base.json", [("GET", "/api/bots/{old}")])
    head = spec(
        tmp_path / "head.json", [("GET", "/api/bots/{new}"), ("GET", "/apiary/new")]
    )
    ledger(tmp_path, ["GET /api/bots/{old}"])
    assert coverage(tmp_path, base, head) == []


def test_enforced_identity_cannot_use_debt_or_exclusions(tmp_path):
    route = "GET /api/identity/{entity_type}/{entity_id}"
    base = spec(tmp_path / "base.json", [("GET", route.split(" ", 1)[1])])
    head = spec(tmp_path / "head.json", [("GET", route.split(" ", 1)[1])])
    ledger(tmp_path, [route], ["identity"])
    errors = coverage(tmp_path, base, head)
    assert any("enforced domain has uncovered" in e for e in errors)
    assert any("enforced domain cannot carry debt" in e for e in errors)
    case(tmp_path, [route])
    ledger(tmp_path, [], ["identity"])
    assert coverage(tmp_path, base, head) == []
    ledger(
        tmp_path,
        [],
        ["identity"],
        [{"route": route, "reason": "escape", "replacement_test": "exempt.json"}],
    )
    assert any("cannot be scope-excluded" in e for e in coverage(tmp_path, base, head))


def git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


@pytest.mark.parametrize(
    "mutation", ["layer", "suite", "deleted", "state", "debt", "enforced", "excluded"]
)
def test_gate2_protects_legacy_cases_and_ledger(tmp_path, mutation):
    git(tmp_path, "init", "-b", "dev")
    git(tmp_path, "config", "user.name", "Test")
    git(tmp_path, "config", "user.email", "test@example.test")
    path = case(tmp_path, ["GET /api/identity/{type}/{id}"], state="ready")
    inventory = ledger(tmp_path, ["GET /api/old"], ["identity"])
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    if mutation == "deleted":
        path.unlink()
    elif mutation in {"layer", "suite", "state"}:
        old, new = {
            "layer": ("service-api", "simulator"),
            "suite": ("legacy", "other"),
            "state": ("ready", "draft"),
        }[mutation]
        path.write_text(path.read_text().replace(old, new))
    else:
        data = json.loads(inventory.read_text())
        if mutation == "debt":
            data["unindexed_legacy_routes"].append("GET /api/new")
        elif mutation == "enforced":
            data["enforced_domains"] = []
        else:
            data["scope_exclusions"].append({"route": "GET /api/ops/private"})
        inventory.write_text(json.dumps(data))
    assert check_base_ground_truth(tmp_path, "dev")
    approved = check_base_ground_truth(tmp_path, "dev", allow_contract_change=True)
    if mutation in {"debt", "enforced", "excluded"}:
        assert approved  # A contract-change label cannot reset the monotonic ledger.
    else:
        assert approved == []


def test_contract_export_preserves_default_and_includes_hidden_routes(monkeypatch):
    import importlib.util
    import sys
    from types import SimpleNamespace
    from fastapi import APIRouter, FastAPI

    source = (
        Path(__file__).resolve().parents[2] / "apps/backend/scripts/dump_openapi.py"
    )
    module_spec = importlib.util.spec_from_file_location(
        "backend_contract_dump", source
    )
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    app = FastAPI()
    router = APIRouter(prefix="/api/internal", include_in_schema=False)

    @router.post("/hook")
    def hook():
        return {"success": True}

    @app.get("/openapi/v1/bots")
    def bots():
        return {"items": []}

    @app.get("/api/identity")
    def identity():
        return {"files": []}

    @app.get("/apiary/outside")
    def outside():
        return {}

    app.include_router(router)
    monkeypatch.setitem(
        sys.modules, "agentclaw.community.adapters.http.app", SimpleNamespace(app=app)
    )
    public = module.build_public_openapi()
    assert set(public["paths"]) == {"/openapi/v1/bots"}
    contract = module.build_contract_openapi()
    assert set(contract["paths"]) == {
        "/openapi/v1/bots",
        "/api/identity",
        "/api/internal/hook",
    }
    assert (
        contract["paths"]["/api/internal/hook"]["post"]["x-e2e-schema-hidden"] is True
    )
    assert contract["x-e2e-app"] == "backend"
    assert "/api/internal/hook" not in app.openapi()["paths"]
    assert module.build_public_openapi() == public


def test_simulator_legacy_origin_and_complete_error_payload(monkeypatch):
    import io
    from avernet_e2e.sim_client import SimApiClient

    client = SimApiClient(
        gateway_url="http://gateway.test", legacy_base_url="http://frontend.test"
    )
    client._logged_in = True
    urls = []

    class Reply(io.BytesIO):
        status = 200

    class Opener:
        def open(self, request, timeout):
            urls.append(request.full_url)
            return Reply(
                b'{"success":false,"error_code":"denied","content":"keep","files":[]}'
            )

    monkeypatch.setattr(client, "_opener", Opener())
    for route in ("/api/identity/staff/actor", "/openapi/v1/bots", "/apiary/other"):
        status, payload = client.request("GET", route)
        assert status == 200
        assert payload == {
            "success": False,
            "error_code": "denied",
            "content": "keep",
            "files": [],
        }
    assert urls == [
        "http://frontend.test/api/identity/staff/actor",
        "http://gateway.test/openapi/v1/bots",
        "http://gateway.test/apiary/other",
    ]
    monkeypatch.setenv("SIM_GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("SIM_LEGACY_BASE_URL", "http://frontend.test")
    assert SimApiClient.from_env().legacy_base_url == "http://frontend.test"
    monkeypatch.delenv("SIM_LEGACY_BASE_URL")
    assert SimApiClient.from_env().legacy_base_url == "http://gateway.test"


def test_legacy_exemptions_require_correct_app_expiry_and_unique_operation(tmp_path):
    from datetime import date

    base = spec(tmp_path / "base.json", [])
    head = spec(tmp_path / "head.json", [("GET", "/api/new")])
    exempt = tmp_path / "exempt.json"
    entry = {"route": "GET /api/new", "reason": "temporary", "expires_at": "2027-01-01"}

    def check(entries):
        exempt.write_text(json.dumps({"exemptions": entries}))
        return check_openapi_coverage(
            tmp_path, base, head, exempt, today=date(2026, 12, 11)
        )

    assert check([entry]) == []
    assert any(
        "expired" in error for error in check([{**entry, "expires_at": "2026-12-10"}])
    )
    assert any("stale" in error for error in check([{**entry, "app": "baas"}]))
    assert any("duplicate" in error for error in check([entry, entry]))


def test_missing_or_invalid_baseline_fails_closed(tmp_path):
    base = spec(tmp_path / "base.json", [("GET", "/api/old")])
    head = spec(tmp_path / "head.json", [("GET", "/api/old")])
    assert any(
        "baseline is required" in error for error in coverage(tmp_path, base, head)
    )
    path = ledger(tmp_path, ["GET /api/old"])
    assert coverage(tmp_path, base, head) == []
    path.write_text("[]")
    assert any("schema_version" in error for error in coverage(tmp_path, base, head))
