"""R9C4: live semantic diagnosis follows a reversible SOUL defect.

The shipped scanner checks configuration semantics, not runtime liveness. A
healthy runtime alone does not imply every configuration area scores 100. The
controlled health baseline below is the SOUL area; unrelated findings remain
visible. A functioning diagnostic LLM is required, including on the Simulator.
Scan records have no public deletion operation: settle each scan, delete the
owning disposable Bot, then verify the Bot-scoped records are inaccessible.
"""

from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-GOLDEN-DIAG-001",
    suite="backend-diag-golden",
    layer="simulator",
    state="draft",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/diagnostics/health-check",
        "GET /openapi/v1/bots/{bot_id}/diagnostics/health",
        "GET /openapi/v1/bots/{bot_id}/status",
        "GET /openapi/v1/bots/{bot_id}/identity/{file_type}",
        "PUT /openapi/v1/bots/{bot_id}/identity/{file_type}",
        "DELETE /openapi/v1/bots/{bot_id}",
    ],
    summary="Diagnose a live Bot's healthy persona, detect a real degraded persona and verify recovery with settled scans and Bot cleanup",
)
def test_diagnostic_defect_recovery(
    request, api, sim_api, resource_registry, e2e_recorder
):
    scans = []
    bot_path = ""

    def verify_deleted_scan_boundary():
        if bot_path:
            for scan_id in scans:
                api("GET", bot_path + "/diagnostics/health", 404, scan_id=scan_id)

    # This guard must run after the Bot's own independently registered delete.
    resource_registry.register(
        "Golden deleted diagnostic scope", "own scans", verify_deleted_scan_boundary
    )
    bot_path = request.getfixturevalue("golden_bot_path")
    identity = bot_path + "/identity/SOUL"
    base = bot_path + "/diagnostics"
    original = api("GET", identity)["content"]

    def restore_original():
        api("PUT", identity, body={"content": original})
        assert api("GET", identity)["content"] == original

    resource_registry.register("Golden diagnostic persona", identity, restore_original)
    bot_id = bot_path.rsplit("/", 1)[1]
    healthy = (
        f"# SOUL: {bot_id}\n"
        "You are this disposable Bot's deterministic engineering verification assistant. "
        "Your responsibility is to verify public API journeys, correlate exact receipts "
        "and restore the resources owned by the current test. Be curious, careful, "
        "calm and candid. Communicate concisely with facts, concrete results and limits. "
        "Inspect current contracts before acting; distinguish admission from completion. "
        "Use tools to verify claims, report uncertainty and never invent evidence. "
        "Protect credentials, respect authorization and touch only disposable test data. "
        "Ask before irreversible actions, stop on scope ambiguity and report failures. "
        "Success means the requested assertions and independent cleanup both pass."
    )
    expected_checks = {
        "Safety Rules 诊断",
        "失败优先原则诊断",
        "行为边界诊断",
        "工具调用原则诊断",
        "各项 MCP 调用规范诊断",
        "SOUL.md 人格描述诊断",
    }

    def scan(label):
        accepted = api("POST", base + "/health-check", 202)
        scan_id = accepted["scan_id"]
        scans.append(scan_id)

        def finished():
            row = api("GET", base + "/health", scan_id=scan_id)
            return row["status"] in ("completed", "failed"), row

        def settle():
            row = sim_api.wait_until(finished, timeout=240, desc="diagnostic cleanup")
            assert row["status"] == "completed", "diagnostic did not complete"

        resource_registry.register("Golden diagnostic scan", str(scan_id), settle)
        row = sim_api.wait_until(finished, timeout=240, desc=label + " diagnosis")
        e2e_recorder.expect(
            label + " completed own scan",
            (row["found"], row["bot_id"], row["scan_id"], row["status"]),
            (True, bot_id, scan_id, "completed"),
        )
        e2e_recorder.expect(
            label + " six real diagnostic items",
            {item["name"] for item in row["check_items"]} == expected_checks,
            True,
        )
        e2e_recorder.expect(
            label + " all checks finished",
            all(item["status"] == "completed" for item in row["check_items"]),
            True,
        )
        findings = [f for group in row["findings"] for f in group["findings"]]
        e2e_recorder.expect(
            label + " no skipped or failed diagnostic",
            any(
                f["rule_id"] in {"LLM01", "SYS01", "SYS02"} or f["score"] == 0
                for f in findings
            ),
            False,
        )
        e2e_recorder.expect(
            label + " three configuration areas", sum(row["summary"].values()), 3
        )
        e2e_recorder.expect(
            label + " runtime remains healthy",
            api("GET", bot_path + "/status")["is_ready"],
            True,
        )
        return [f for f in findings if f["rule_id"] == "D-SOUL-001"]

    def write(content):
        api("PUT", identity, body={"content": content})
        e2e_recorder.expect(
            "actual persona bytes", api("GET", identity)["content"], content
        )

    def soul_pass(findings):
        # No finding means pass; an advisory finding with score >=80 also passes.
        return all(f["score"] >= 80 and f["result"] == "pass" for f in findings)

    write(healthy)
    e2e_recorder.expect("healthy SOUL baseline", soul_pass(scan("baseline")), True)
    # Empty files are explicitly skipped by SoulPersonaDiagnostic. A nonempty
    # greeting exercises its real 'too short / no behavioral guidance' rubric.
    write("Hi.")
    defect = scan("degraded persona")
    e2e_recorder.expect("short persona accurately detected", len(defect), 1)
    e2e_recorder.expect(
        "SOUL finding names the defect", bool(defect[0]["message"]), True
    )
    e2e_recorder.expect(
        "SOUL diagnostic rejects degraded content",
        0 < defect[0]["score"] < 80 and defect[0]["result"] in {"warning", "fail"},
        True,
    )
    write(healthy)
    e2e_recorder.expect(
        "SOUL health recovered", soul_pass(scan("restored persona")), True
    )
    e2e_recorder.expect("three distinct persisted scans", len(set(scans)), 3)
