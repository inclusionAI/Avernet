import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

BCS_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BCS_ROOT))

from scripts.adapters_endpoint_coverage import build_template_matchers, match_hit, parse_hits, parse_router


def test_parse_hits_prefers_structured_access_log_when_debug_marker_interleaves(tmp_path):
    log = tmp_path / "bcs.log"
    log.write_text(
        "\x1b[2m[→BCS] 2026-09-20 09:46:14 INFO another_writer\n"
        "GET /providers/prv_example\x1b[0m\n"
        "2026-09-20 09:46:14 INFO bcs_http_access: http.request.started "
        "request_id=req-1 route=/providers/{provider_id} method=GET\n",
        encoding="utf-8",
    )

    assert parse_hits(str(log)) == [("GET", "/providers/{provider_id}")]


def test_parse_hits_falls_back_to_legacy_debug_markers(tmp_path):
    log = tmp_path / "bcs.log"
    log.write_text(
        "\x1b[2m[→BCS] GET /providers/prv_example?include=bots\x1b[0m\n",
        encoding="utf-8",
    )

    assert parse_hits(str(log)) == [("GET", "/providers/prv_example")]


def test_router_inventory_includes_all_mounted_draft_operations():
    endpoints = parse_router(str(BCS_ROOT / "crates/adapters/http/bcs-http/src/router.rs"))
    draft = [e for e in endpoints if e.path.startswith("/collaboration/drafts/")]
    base = "/collaboration/drafts/{id}"
    revision = base + "/revisions/{revision}"
    assert {e.key() for e in draft} == {
        ("PUT", base), ("GET", base), ("DELETE", base),
        ("POST", base + "/revisions"), ("GET", revision),
        ("POST", revision + "/validate"), ("GET", revision + "/reference"),
        ("DELETE", revision + "/share"),
    }
    assert len(draft) == 8
    matchers = build_template_matchers(endpoints)
    for endpoint in draft:
        concrete = endpoint.path.replace("{id}", "sample-id").replace("{revision}", "1")
        assert match_hit(endpoint.method, concrete, matchers) == endpoint.path


def test_router_inventory_ignores_unmounted_and_commented_modules(tmp_path):
    (tmp_path / "routes").mkdir()
    router = tmp_path / "router.rs"
    router.write_text('Router::new().merge(routes::mounted::router())\n'
                      '// .merge(routes::missing::router())\n')
    (tmp_path / "routes/mounted.rs").write_text('Router::new().route("/mounted", get(read))')
    (tmp_path / "routes/unused.rs").write_text('Router::new().route("/unused", get(read))')
    assert [e.key() for e in parse_router(str(router))] == [("GET", "/mounted")]


def test_default_inventory_includes_agentcard_backfill_once():
    from scripts.adapters_endpoint_coverage import DEFAULT_ROUTER_SOURCES

    expected = {
        ("POST", "/providers/{provider_id}/bots:backfill"),
        ("POST", "/api/v1/collaboration/a2a/providers/{provider_name}/bots"),
    }
    endpoints = [endpoint for source in DEFAULT_ROUTER_SOURCES for endpoint in parse_router(str(source))]
    actual = [endpoint.key() for endpoint in endpoints if endpoint.key() in expected]
    assert sorted(actual) == sorted(expected)
    assert all(endpoint.path != "/api/v1/collaboration/a2a/agents/agent-card:backfill" for endpoint in endpoints)
    assert match_hit("POST", "/providers/provider-a/bots:backfill", build_template_matchers(endpoints)) == "/providers/{provider_id}/bots:backfill"

def test_default_inventory_counts_the_five_versioned_delivery_routes_once():
    from scripts.adapters_endpoint_coverage import DEFAULT_ROUTER_SOURCES

    expected = {
        ("GET", "/openapi/v1/collaboration/messages/{message_id}/deliveries"),
        ("POST", "/openapi/v1/collaboration/sessions/{session_id}/message-deliveries/query"),
        ("POST", "/openapi/v1/collaboration/messages/{message_id}/deliveries/{delivery_id}/cancel"),
        ("POST", "/openapi/v1/collaboration/messages/{message_id}/deliveries/{delivery_id}/resolve"),
        ("POST", "/openapi/v1/collaboration/messages/{message_id}/deliveries/cancel"),
    }
    found = [(source, endpoint.key()) for source in DEFAULT_ROUTER_SOURCES
             for endpoint in parse_router(source) if endpoint.key() in expected]
    assert len(found) == len(expected)
    assert {key for _, key in found} == expected
    assert all("bcs-api-http" in source.parts for source, _ in found)


def test_overlapping_router_sources_count_method_path_once_in_gate_and_reports(tmp_path):
    router = tmp_path / "router.rs"
    router.write_text('Router::new().merge(routes::items::router())')
    (tmp_path / "routes").mkdir()
    items = tmp_path / "routes/items.rs"
    items.write_text('Router::new().route("/items", get(list).post(create))')
    log = tmp_path / "bcs.log"
    report = tmp_path / "coverage.xml"
    text = tmp_path / "coverage.txt"
    cmd = [sys.executable, BCS_ROOT / "scripts/adapters_endpoint_coverage.py",
           "--router", router, "--router", items, "--log", log, "--min", "100",
           "--out-txt", text, "--out-xml", report]

    for hits, covered, expected_exit in [("GET", 1, 1), ("GET POST", 2, 0)]:
        log.write_text("".join(f"[→BCS] {method} /items\n" for method in hits.split()))
        run = subprocess.run(cmd, capture_output=True, text=True)
        assert run.returncode == expected_exit, run.stderr
        percent = f"{covered / 2 * 100:.1f}"
        summary = f"Endpoint coverage: {covered} / 2  ({percent}%)"
        assert summary in run.stdout and summary in text.read_text()
        assert ET.parse(report).find("overall").attrib == {
            "covered": str(covered), "total": "2", "uncovered": str(2 - covered), "percent": percent,
        }


def test_default_inventory_includes_directed_edges_exactly_once():
    from scripts.adapters_endpoint_coverage import DEFAULT_ROUTER_SOURCES
    endpoints = [e for source in DEFAULT_ROUTER_SOURCES for e in parse_router(str(source))]
    actual = [e.key() for e in endpoints if "/edges/directed/" in e.path]
    path = "/api/v1/collaboration/edges/directed/{from_bot_id}/{to_bot_id}"
    assert len(actual) == 3
    assert set(actual) == {("GET", path), ("PUT", path), ("POST", path + "/revoke")}
