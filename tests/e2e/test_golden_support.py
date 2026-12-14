"""Guard generated fixture and source-only coverage accounting."""

import struct
from pathlib import Path

import pytest
from avernet_e2e.golden import marker_elf
from avernet_e2e.matrix import app_metrics


def test_marker_elf_loadable_segment_and_rip_relative_payload():
    data = marker_elf("opaque-receipt")
    header = struct.unpack("<16sHHIQQQIHHHHHH", data[:64])
    assert header[0] == b"\x7fELF\x02\x01\x01" + bytes(9)
    assert header[1:4] == (2, 62, 1)
    segment = struct.unpack("<IIQQQQQQ", data[64:120])
    assert segment == (1, 5, 0, 0x400000, 0x400000, len(data), len(data), 4096)
    entry_offset = header[4] - segment[3]
    assert entry_offset == 120
    instruction_pointer = entry_offset + 17
    displacement = struct.unpack("<i", data[entry_offset + 13 : entry_offset + 17])[0]
    assert data[instruction_pointer + displacement :] == b"opaque-receipt\n"
    assert struct.unpack("<I", data[entry_offset + 18 : entry_offset + 22])[0] == len(
        b"opaque-receipt\n"
    )


def test_matrix_deduplicates_cells_and_keeps_live_unknown():
    previous = {"current_head_live_acceptance": {"numerator": 0, "status": "unknown"}}
    rows = [
        {
            "cells": [
                {
                    "cell_id": "R1C1",
                    "applicability": "P0",
                    "depth": "D2",
                    "case_ids": ["a", "b"],
                },
                {"cell_id": "R1C2", "applicability": "P0", "depth": "D1"},
                {"cell_id": "R1C3", "applicability": "P1", "depth": "D3"},
            ]
        }
    ]
    result = app_metrics(rows, previous)
    assert result["p0_true_coverage"] == {
        "numerator": 1,
        "denominator": 2,
        "percentage": 50.0,
        "covered_cells": ["R1C1"],
        "denominator_cells": ["R1C1", "R1C2"],
    }
    assert (
        result["current_head_live_acceptance"]
        == previous["current_head_live_acceptance"]
    )
    assert result["depth_distribution"] == {
        "D0": 0,
        "D1": 1,
        "D2": 1,
        "D3": 1,
        "N/A": 0,
    }


def test_marker_elf_executes_on_linux_x86_64(tmp_path):
    import platform
    import subprocess

    if platform.system() != "Linux" or platform.machine() != "x86_64":
        pytest.skip("requires Linux x86-64 kernel; structural ELF test runs everywhere")
    executable = Path(tmp_path) / "receipt"
    executable.write_bytes(marker_elf("runtime-receipt"))
    executable.chmod(0o700)
    result = subprocess.run(
        [str(executable)], capture_output=True, check=True, timeout=5
    )
    assert result.stdout == b"runtime-receipt\n"
    assert result.stderr == b""


@pytest.mark.parametrize("state", ["draft", "ready"])
def test_after_matrix_keeps_taxonomy_and_runtime_unknown(monkeypatch, state):
    import copy
    from dataclasses import replace

    from avernet_e2e import matrix
    from avernet_e2e.matrix import JOURNEYS, RUNTIME_STATUS, build_after

    baseline = {
        "backend": [],
        "baas": [],
        "case_reviews": [],
        "golden_journeys": [{"id": f"G{i}"} for i in range(1, 6)],
        "seams": [{"id": "S3", "case_ids": []}],
        "skill_reference_ownership_slices": [],
        "inventory_counts": {},
        "metrics": {},
        "limitations": [],
    }
    for app, prefix, count in (("backend", "R", 9), ("baas", "B", 7)):
        baseline["backend" if prefix == "R" else "baas"] = [
            {
                "cells": [
                    {
                        "cell_id": f"{prefix}{row}C{phase}",
                        "depth": "D0",
                        "applicability": "P0",
                        "case_ids": {"ready": [], "draft": []},
                        "all_case_ids": [],
                        "evidence": [],
                        "reason": "baseline",
                        "draft_depth": None,
                    }
                    for phase in range(1, 6)
                ]
            }
            for row in range(1, count + 1)
        ]
        baseline["metrics"][app] = {
            "current_head_live_acceptance": {"numerator": 0, "status": "unknown"}
        }
    baseline["metrics"]["seams"] = {
        "current_head_accepted": 0,
        "current_head_status": "unknown",
    }
    original = copy.deepcopy(baseline)
    repo_root = Path(__file__).resolve().parents[2]
    # Keep the input lifecycle explicit: real cases can be promoted independently
    # of this accounting contract. Exercise both lifecycle states without changing
    # the source assertions inspected by build_after.
    cases = [replace(case, state=state) for case in matrix.scan_cases(repo_root)]
    monkeypatch.setattr(matrix, "scan_cases", lambda root: cases)
    result = build_after(baseline, repo_root)
    assert baseline == original
    assert result["before_metrics"] == baseline["metrics"]
    assert result["after_metrics"] == result["metrics"]
    assert {case["case_id"] for case in result["new_cases"]} == {
        item[1] for item in JOURNEYS
    }
    assert all(case["runtime_status"] == RUNTIME_STATUS for case in result["new_cases"])
    assert result["metrics"]["backend"]["p0_true_coverage"]["numerator"] == (
        5 if state == "ready" else 0
    )
    assert result["metrics"]["baas"]["p0_true_coverage"]["numerator"] == (
        10 if state == "ready" else 0
    )
    assert result["metrics"]["backend"]["including_draft_sensitivity"]["numerator"] == 5
    assert result["metrics"]["baas"]["including_draft_sensitivity"]["numerator"] == 10
    for app in ("backend", "baas"):
        for row in result[app]:
            for cell in row["cells"]:
                assert not cell["case_ids"]["draft" if state == "ready" else "ready"]
    assert result["metrics"]["seams"]["current_head_accepted"] == 0
    for app in ("backend", "baas"):
        assert (
            result["metrics"][app]["current_head_live_acceptance"]
            == baseline["metrics"][app]["current_head_live_acceptance"]
        )
        assert len([cell for row in result[app] for cell in row["cells"]]) == (
            45 if app == "backend" else 35
        )


def test_message_cleanup_failure_still_revokes_key(monkeypatch):
    from types import SimpleNamespace
    from avernet_e2e.golden import message_runtime
    from avernet_e2e.recorder import E2ERecorder, ResourceRegistry
    from avernet_e2e import golden

    revoked = []
    clients = []

    class Client:
        def __init__(self, **kwargs):
            self.closed = False
            clients.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.closed = True

        def request(self, method, path, **kwargs):
            assert not self.closed
            if path == "/api/v1/api-keys/app":
                data = {"api_key_prefix": "prefix", "api_key": "ephemeral"}
            elif path.endswith("/allowed-bots/grant"):
                data = {}
            elif path == "/openapi/v1/messages":
                data = {"message_id": "pending"}
            elif path == "/openapi/v1/messages/pending":
                raise RuntimeError("transient message cleanup outage")
            elif method == "PATCH":
                revoked.append(path)
                data = {}
            else:
                data = {"status": "REVOKED"}
            return SimpleNamespace(
                status_code=200, json=lambda: {"code": 0, "data": data}
            )

    monkeypatch.setenv("SIM_BAAS_URL", "http://example.test")
    monkeypatch.setattr(golden.httpx, "Client", Client)

    def wait(check, **kwargs):
        return check()[1]

    backend = SimpleNamespace(staff_id="owner", wait_until=wait)
    registry = ResourceRegistry()
    recorder = E2ERecorder(case_id="offline", layer="simulator")
    with pytest.raises(RuntimeError, match="transient"):
        with message_runtime(
            backend, "/bots/disposable", registry, recorder
        ) as runtime:
            runtime[0]("execute")
    report = registry.cleanup_all()
    assert [item["status"] for item in report["items"]] == ["FAIL", "PASS"]
    assert revoked == ["/api/v1/api-keys/prefix/status"]
    assert all(client.closed for client in clients)


@pytest.mark.parametrize(
    "initial,write_sticks,expected,patches",
    [("ACTIVE", True, "PASS", 1), ("REVOKED", True, "PASS", 0), ("ACTIVE", False, "FAIL", 1)],
)
def test_runtime_key_cleanup_honors_revocation_state(monkeypatch, initial, write_sticks, expected, patches):
    import httpx
    from avernet_e2e.recorder import ResourceRegistry
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from apps.baas.tests.e2e.contracts.test_openapi_runtime import runtime_key

    state = initial
    calls = []

    def service(method, path, **kwargs):
        nonlocal state
        calls.append(method)
        status = 200
        if method == "POST":
            data = {"api_key_prefix": "dummy-prefix", "api_key": "dummy"}
        elif method == "PATCH":
            # Repeating this state transition is rejected by the real API.
            status = 400 if state == "REVOKED" else 200
            if write_sticks:
                state = "REVOKED"
            data = {"status": "REVOKED"}
        else:
            data = {"status": state}
        return httpx.Response(
            status, json={"code": 0, "data": data},
            request=httpx.Request(method, "https://example.test" + path),
        )

    registry = ResourceRegistry()
    _, issue = runtime_key.__wrapped__(service, registry)
    issue("app", "dummy-app")
    report = registry.cleanup_all()
    assert report["status"] == expected
    assert calls.count("PATCH") == patches
    if expected == "PASS":
        assert calls[-1] == "GET", "cleanup must confirm the final administrative state"
