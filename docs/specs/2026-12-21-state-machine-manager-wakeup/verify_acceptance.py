"""Offline consistency checks for both sanitized #2610 campaigns, Python 3.11+.

Source records stay private. This verifies the exported relationships, draws
and timings. It cannot authenticate the underlying service logs.
"""

import hashlib
import json
import random
import statistics
from datetime import datetime
from pathlib import Path


def load_report(commit, evidence_sha256, plan_sha256, *, plan_newline):
    path = Path(__file__).with_name(f"acceptance-{commit[:10]}.json")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != evidence_sha256:
        raise SystemExit(f"{path.name} differs from the recorded SHA-256 digest.")
    report = json.loads(raw)
    plan = report["plan"]
    # Only the second campaign included the trailing newline in the draw digest.
    original = json.dumps(plan, indent=2, sort_keys=True) + ("\n" if plan_newline else "")
    assert hashlib.sha256(original.encode()).hexdigest() == report["plan_sha256"] == plan_sha256
    assert plan["head"] == report["commit"] == commit
    assert report["issue"] == 2610 and report["model"] == "qwen4-max"
    assert plan["population"] == ["P1", "P2", "P3", "P4", "P5"]
    assert all(report["artifacts_sha256"][k] == v for k, v in plan["binaries"].items())
    return report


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


def verify_historical(report):
    plan = report["plan"]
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
    print(f"3899f554e8 (historical) 10/10 reopened, 10/10 first successors completed. "
          f"Median {statistics.median(times)/1000:.3f}s, maximum {max(times)/1000:.3f}s.")


def verify_retest(report):
    plan = report["plan"]
    assert report["policy"] == {"group_send": "enforce", "system": "enforce", "paused": False}
    games = {g["game"]: g for g in report["games"]}
    assert len(report["games"]) == len(games) == len({g["session"] for g in games.values()}) == 6
    run_ids = [r["id"] for game in games.values() for r in game["runs"]]
    assert len(run_ids) == len(set(run_ids))
    cases = report["injections"]
    assert len(cases) == len(plan["draws"]) == 10
    expected_notices = {n: [] for n in games}
    previous = 0
    times = []
    for i, case in enumerate(cases, 1):
        kind = "speech" if i % 2 else "vote"
        key = f"g{(i + 1) // 2:02}-{kind}"
        draw = plan["draws"][key]
        assert case["index"] == i and case["plan_key"] == key
        assert case["player"] == draw["player"] == random.Random(draw["seed"]).choice(plan["population"])
        # Draw 10 kept its original target after game 5 used both retries on speech.
        assert case["game"] == (6 if i == 10 else (i + 1) // 2)
        game = games[case["game"]]
        seat = game["seat_order"].index(case["player"]) + 1
        assert case["node"] == ("speak_" if kind == "speech" else "vote_") + str(seat)
        assert case["stage"] == kind and case["round"] == 1
        assert case["signal"] == "SIGKILL" and case["identity_checks"] == 2 and case["same_player_reconnected"]
        assert case["terminal_events"] == case["private_sends"] == case["verified_status"] == case["retry_calls"] == 1
        assert case["recipient"] == "referee"
        assert all(case[k] == 0 for k in (
            "player_receipts", "manual_interventions", "word_hits", "artifact_hits", "late_output_commits"
        ))
        start = datetime.fromisoformat(game["started"])
        assert plan["created_ms"] < start.timestamp() * 1000 and start < datetime.fromisoformat(case["T0_utc"])
        obs = case["monotonic_ns"]
        assert previous < obs["T0"] and obs["T4"] <= obs["bound"]
        assert all(obs[f"T{k}"] <= obs[f"T{k + 1}"] for k in range(4))
        assert 0 < obs["T4"] - obs["T0"] <= 60_000_000_000
        assert case["elapsed_ms"] == {k: round((v - obs["T0"]) / 1e6, 3) for k, v in obs.items()}
        previous = obs["bound"]
        times.append(case["elapsed_ms"]["T4"])

        steps = [r for r in game["runs"] if r["kind"] == kind and r["stage"] == "regular"]
        assert steps[0]["id"] == case["original_run"] and steps[0]["status"] == "failed"
        assert steps[1]["id"] == case["first_successor"] and steps[1]["status"] == case["first_successor_status"]
        assert steps[-1]["id"] == case["final_run"] and steps[-1]["status"] == case["stage_outcome"] == "completed"
        expected_notices[case["game"]].append(case["node"])
        if i == 9:
            assert len(steps) == 3 and case["observer_status"] == "failed"
            assert case["observer_reason"] == "successor_failed" and steps[1]["status"] == "failed"
            extra = case["extra_failure"]
            assert extra["signal"] == "none" and extra["failure"] == "model_response_terminated"
            assert extra["player"] != case["player"] and game["model_errors"][extra["player"]] == 1
            assert extra["node"] == f"speak_{game['seat_order'].index(extra['player']) + 1}"
            assert extra["failed_run"] == steps[1]["id"] and extra["replacement"] == steps[2]["id"]
            assert extra["verified_status"] == extra["retry_calls"] == extra["private_sends"] == 1
            assert extra["retry_number"] == 2 and 0 < extra["failure_to_reopen_ms"] <= 60_000
            expected_notices[case["game"]].append(extra["node"])
        else:
            assert len(steps) == 2 and case["observer_status"] == "passed" and not case["extra_failure"]

    for n, game in games.items():
        assert game["chat_status"] == "completed" and game["revealed"]
        assert sorted(game["seat_order"]) == ["H"] + plan["population"]
        assert set(game["model_outputs"]) == {"referee", *plan["population"]}
        assert min(game["model_outputs"].values()) > 0
        assert game["retries"] == len(game["notices"]) <= 2
        assert [d["node"] for d in game["notices"]] == expected_notices[n]
        assert sum(r["status"] == "failed" for r in game["runs"]) == game["retries"]
        for notice in game["notices"]:
            assert notice["reason"] == "node_failed" and notice["send"] == "completed"
            assert notice["receipt_count"] == notice["verify_count"] == notice["retry"] == 1
        assert all(row[:3] == ["chat", "failed", True] and row[3] >= 0 and not row[4]
                   for row in game["other_unfinished_sends"])

    summary = report["summary"]
    assert summary["first_successors_completed"] == sum(c["first_successor_status"] == "completed" for c in cases) == 9
    assert summary["injections"] == summary["stage_completed"] == summary["reopened_within_60s"] == len(cases)
    assert summary["stalls"] == 0 and summary["games_revealed"] == len(games)
    assert summary["injected_failure_notices"] == len(cases) and summary["other_failure_notices"] == 1
    assert summary["other_unfinished_sends"] == sum(len(g["other_unfinished_sends"]) for g in games.values())
    assert summary["distinct_players"] == len({c["player"] for c in cases})
    assert summary["ignored_late_events"] == sum(c["ignored_late_events"] for c in cases)
    assert summary["min_ms"] == min(times) and summary["max_ms"] == max(times)
    assert summary["median_ms"] == statistics.median(times)
    print(f"0744b3ab45 (retest) 10/10 reopened within 60s, 9/10 first successors completed, 6/6 games revealed. "
          f"Median {statistics.median(times)/1000:.3f}s, maximum {max(times)/1000:.3f}s.")
    print("Injection 9 recorded successor_failed and a second automatic retry. Draw 10 ran in game 6.")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O or PYTHONOPTIMIZE to enable assertions.")
    verify_historical(load_report(
        "3899f554e8df162d89860eed42ac8f6f2ebd147a",
        evidence_sha256="56449b24944600ae946d9cf785351baa68f00bb934bfd717d92ad9c5c145bb22",
        plan_sha256="b7de04683c31f14285e9ba6c3fbaa519ea983fd80ac017dd441fa3f0469bf1ec",
        plan_newline=False,
    ))
    verify_retest(load_report(
        "0744b3ab458bde50642294c7be7afad566925378",
        evidence_sha256="c27386de1eb5c83b5960eb00d9dfa97093c1db8555ca8446ef4aa1b3c41f9fdb",
        plan_sha256="ea8651e57d38e0b6ac11941ddabdacba2eecb201539f9eebddd241b11433f27c",
        plan_newline=True,
    ))
