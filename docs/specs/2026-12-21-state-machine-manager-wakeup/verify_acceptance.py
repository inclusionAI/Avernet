"""Offline consistency checks for the sanitized #2610 campaign, Python 3.11+.

Source records stay private. This verifies the exported relationships, draws
and timings. It cannot authenticate the underlying service logs.
"""

import hashlib
import json
import random
import statistics
from datetime import datetime
from pathlib import Path

HEAD = "3899f554e8df162d89860eed42ac8f6f2ebd147a"
PLAN_SHA256 = "b7de04683c31f14285e9ba6c3fbaa519ea983fd80ac017dd441fa3f0469bf1ec"
EVIDENCE_SHA256 = "56449b24944600ae946d9cf785351baa68f00bb934bfd717d92ad9c5c145bb22"
FILE = Path(__file__).with_name("acceptance-3899f554e8.json")


def check_sample(case, draw, seats, number):
    kind = "speech" if number % 2 else "vote"
    prefix = "speak" if kind == "speech" else "vote"
    alias = random.Random(draw["seed"]).choice(["P1", "P2", "P3", "P4", "P5"])
    assert case["seed"] == draw["seed"] and case["player"] == draw["player"] == alias
    assert case["node"] == f"{prefix}_{seats.index(alias) + 1}"
    assert case["node"] in case["candidates"] and case["selection_skips"] == 0
    assert case["action"] == kind and case["phase"] == "regular" and case["round"] == 1
    assert case["node_attempt"] == 0 and case["game_attempt"] == [1, 2]
    assert case["budget_used"] == ([0, 1] if kind == "speech" else [1, 2])
    assert case["signal"] == "SIGKILL" and case["identity_checks"] == 2
    assert case["checks_before_kill_ms"][0] >= case["checks_before_kill_ms"][1] >= 0
    assert case["old_run"] != case["new_run"] and case["new_pid_same_identity"]
    assert case["request"] == f"smnode-{case['old_run']}-{case['node']}-0"
    assert case["failure_reason"] == "node_failed" and case["route"] == "managed"
    assert case["result_checkpoint"] == ["delivered"] and case["policy_version"] == 1
    assert case["terminal_events"] == ["state_machine.run.failed"]
    assert case["send_status"] == "completed" and case["audience"] == "directed"
    assert case["recipient"] == "referee" and case["send_attempts"] == case["result_send_count"] == 1
    recipients = {a: 0 for a in seats if a != "H"}
    recipients["referee"] = 1
    assert case["receipt_counts"] == recipients
    assert case["verified_status_calls"] == case["stage_retry_calls"] == case["successor_match_count"] == 1
    assert case["retry_command"] == ("open-round --retry" if kind == "speech" else "open-vote --retry")
    assert case["successor_status"] == "completed" and case["node"] in case["new_output_nodes"]
    assert case["public_data_keys"] == ["attempt", "completed_at", "node_id", "reason", "status"]
    assert case["private_body_keys"] == [
        "attempt", "completed_nodes", "node_id", "reason", "run_id", "status", "workflow"
    ]
    assert all(case[k] == 0 for k in (
        "public_message_events", "human_interventions", "late_output_commits", "word_hits", "artifact_hits"
    ))
    assert case["verdict"] == "pass"
    obs = case["observed_ns"]
    assert obs["T0"] == case["T0_monotonic_ns"] <= case["kill_return_ns"] <= obs["T1"]
    assert all(obs[f"T{i}"] <= obs[f"T{i+1}"] for i in range(4))
    assert obs["T4"] <= obs["bound"] <= obs["completed"]
    for name, ns in obs.items():
        assert case["elapsed_ms"][name] == round((ns - obs["T0"]) / 1e6, 3)
    assert 0 < obs["T4"] - obs["T0"] <= 60_000_000_000
    utc = datetime.fromisoformat
    assert utc(case["receipt_utc"]) <= utc(case["T0_utc"])
    ref = case["referee"]
    assert utc(ref["received"]["utc"]) <= utc(ref["verification"]["utc"]) <= utc(ref["retry"]["utc"])
    assert utc(ref["retry"]["utc"]) <= utc(case["source_utc"]["T4"])
    assert utc(case["source_utc"]["T4"]) <= utc(case["source_utc"]["completed"])


def verify(report):
    plan = report["plan"]
    raw = json.dumps(plan, indent=2, sort_keys=True).encode()
    assert hashlib.sha256(raw).hexdigest() == report["plan_sha256"] == PLAN_SHA256
    assert plan["head"] == HEAD and report["model"] == "qwen4-max"
    assert plan["population"] == ["P1", "P2", "P3", "P4", "P5"]
    assert all(report["artifacts_sha256"][k] == v for k, v in plan["binaries"].items())
    assert report["commit"] == HEAD and report["issue"] == 2610
    env = report["environment"]
    assert env["pause_dispatch"] is False and env["policy_version"] == 1
    assert env["group_send"] == env["system"] == "enforce"
    assert len(report["games"]) == 5 and len(report["samples"]) == len(plan["draws"]) == 10
    assert len({g["session"] for g in report["games"]}) == 5
    assert len({s[k] for s in report["samples"] for k in ("old_run", "new_run")}) == 20
    last = 0
    for n, game in enumerate(report["games"], 1):
        assert game["game"] == n and game["chat_status"] == "completed"
        start = datetime.fromisoformat(game["started_utc"])
        assert plan["created_ms"] < start.timestamp() * 1000
        assert start < datetime.fromisoformat(game["finished_utc"])
        assert game["phase"] == "FINISHED" and game["reveal"] and game["chat_starts"] == 1
        assert game["retries_used"] == 2 and sorted(game["seat_order"]) == ["H"] + plan["population"]
        assert set(game["model_outputs"]) == {"referee", *plan["population"]}
        assert min(game["model_outputs"].values()) > 0
        pair = report["samples"][2 * n - 2:2 * n]
        assert [r["id"] for r in game["runs"] if r["status"] == "failed"] == [c["old_run"] for c in pair]
        for j, case in enumerate(pair):
            k = f"g{n:02}-" + ("speech" if j == 0 else "vote")
            assert case["id"] == k and case["session"] == game["session"]
            check_sample(case, plan["draws"][k], game["seat_order"], 2 * n - 1 + j)
            assert case["observed_ns"]["T0"] > last
            last = case["observed_ns"]["completed"]
            old, new = [r for r in game["runs"] if r["kind"] == case["action"] and r["stage"] == "regular"]
            assert old["id"] == case["old_run"] and old["status"] == "failed"
            assert new["id"] == case["new_run"] and new["status"] == "completed"
    times = [c["elapsed_ms"]["T4"] for c in report["samples"]]
    summary = report["summary"]
    samples = report["samples"]
    assert summary["passed"] == summary["kills"] == summary["same_stage_completed"] == len(samples)
    assert summary["stuck"] == summary["late_output_commits"] == summary["human_interventions"] == 0
    assert summary["ignored_late_events"] == sum(c["ignored_late_events"] for c in samples)
    assert summary["distinct_players"] == len({c["player"] for c in samples})
    assert summary["private_sends"] == len(samples) and summary["revealed_games"] == 5
    assert summary["min_ms"] == min(times) and summary["max_ms"] == max(times)
    assert report["summary"]["median_ms"] == round(statistics.median(times), 3)
    print(f"PASS 10/10, maximum {max(times)/1000:.3f}s, median {statistics.median(times)/1000:.3f}s")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O or PYTHONOPTIMIZE to enable assertions.")
    data = FILE.read_bytes()
    if hashlib.sha256(data).hexdigest() != EVIDENCE_SHA256:
        raise SystemExit("The evidence file differs from the recorded SHA-256 digest.")
    verify(json.loads(data))
