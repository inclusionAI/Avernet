"""Upgrade queued, running and retried paired runs against a verified final receipt."""

import json
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from avernet_evolution.core.evolution_strategy.models import RepoPatch

from agentclaw.community.core.evolution_runs.control.objects import digest, encode
from agentclaw.community.core.evolution_runs.mount_driver import MountRunState
from agentclaw.community.core.evolution_runs.mount_loop import MountRunLoopService
from agentclaw.community.core.evolution_runs.mount_run_coordinator import (
    MountRunCoordinator,
    StrategySettlement,
)

from .test_mounted_http import PUBLISH, RUN
from .test_mounted_http import api as api
from .test_snapshot_evaluation import Driver


def legacy(api):
    api.request("POST", "/strategies", 201, json=PUBLISH | {"input_schema": {}})
    body = RUN | {
        "execution_mode": "strategy_and_eval",
        "evaluation": {"profile_ref": "smoke"},
    }
    rid = api.request("POST", "/runs", 202, json=body)["run_id"]
    row = api.journal[rid]
    assert row["payload"]["spec"]["api"].pop("evaluation_total") == 1
    return row


def publish(storage, rid, stage):
    root = f"rsi/runs/{rid}/eval/"
    raw = storage[root + "request.json"]
    req = json.loads(raw)
    missing_baseline = stage in ("baseline_unknown_pass", "baseline_unknown_fail")
    candidate_pass = stage == "baseline_unknown_pass"
    unscored = stage in (
        "bridge_unknown",
        "pairs_unknown",
        "wrong_unknown_delta",
        "wrong_unknown_id",
    )
    # benchmark_bridge counts resolved -> unscored as a regression. Paired-only
    # receivers can instead count just the cases scored on both arms.
    bridge = unscored and stage != "pairs_unknown"
    report = encode(
        dict(
            comparison_id="rsi-cmp-" + rid,
            comparison_mode="paired",
            conditions_sha256=req["conditions_sha256"],
            comparable=True,
            scope_mode="full",
            scheduled=1,
            scored=0 if unscored else 1,
            unknown_count=int(unscored),
            policy_violations=0,
            in_scope_regression_count=int(bridge),
            in_scope_resolved_delta=-1
            if bridge and stage != "wrong_unknown_delta"
            else int(candidate_pass),
            needs_paired_confirmation_ids=[
                "wrong" if stage == "wrong_unknown_id" else "q"
            ]
            if bridge
            else [],
        )
    )
    path = "evaluation/comparison.json"
    storage[root + "output/" + path] = report
    storage[root + "output/result.json"] = encode(
        dict(
            io_mode="mount_v1",
            stage="evaluate",
            run_id=rid,
            ref=req["evaluator_ref"],
            status="completed",
            evaluation_kind="comparison",
            report_file=path,
            files={path: "sha256:" + digest(report)},
        )
    )
    storage[root + "progress.json"] = encode(
        dict(
            request_sha256=digest(raw),
            status="completed",
            cases=[
                dict(
                    case_id="q",
                    baseline=None if missing_baseline else unscored,
                    candidate=None if unscored else candidate_pass,
                    error_code="INFRA_ERROR"
                    if unscored or stage == "baseline_unknown_fail"
                    else None,
                    status="completed",
                    attempt=1,
                )
            ],
        )
    )


@pytest.mark.parametrize(
    "stage",
    [
        "bridge_unknown",
        "pairs_unknown",
        "wrong_unknown_delta",
        "wrong_unknown_id",
        "baseline_unknown_pass",
        "baseline_unknown_fail",
        "retry",
        "queued",
        "strategy_running",
        "eval_queued",
        "old_waiting",
        "old_missing_job",
        "old_wrong_run",
        "old_wrong_deadline",
        "old_wrong_digest",
        "old_wrong_request",
        "old_invalid_job",
        "current_wrong_pin",
        "late",
        "legacy_heartbeat",
        "missing",
        "running",
        "unbound",
        "wrong_digest",
        "bad_attempt",
    ],
)
def test_legacy_run_reaches_paired_settlement(api, stage):
    row = legacy(api)
    if stage == "retry":
        row["state"] = "failed"
        rid = api.request("POST", f"/runs/{row['id']}:retry", 202)["run_id"]
        assert "evaluation_total" not in row["payload"]["spec"]["api"]
        row = api.journal[rid]
        assert row["payload"]["spec"]["api"]["evaluation_total"] == 1
    elif stage != "queued":
        row["payload"]["spec"]["api"]["evaluation_total"] = 1
    rid = row["id"]
    row["state"] = "running"

    def download(prefix, dest):
        for key, data in api.storage.items():
            if key.startswith(prefix + "/"):
                file = dest / key.removeprefix(prefix + "/")
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(data)

    store = NS(
        read_bytes=api.storage.get,
        write_bytes=api.storage.__setitem__,
        download_prefix=download,
    )
    driver = Driver(
        journal=api.journal,
        coordinator=MountRunCoordinator(Mock(), Mock()),
        sandbox=Mock(),
        store=store,
    )
    patch = RepoPatch(
        "demo",
        "a" * 40,
        "patch",
        ("docs/a.md",),
        "fix",
        (),
        "sha256:" + digest(b"patch"),
    )
    driver.start_strategy = Mock(
        return_value=MountRunState(
            run_id=rid, phase="strategy_running", deadline_ts=500
        )
    )

    def finish(state, spec, *, now):
        pending = driver._fork(
            spec,
            {
                "spec": row["payload"]["spec"],
                "source_frozen": {"demo": {"sha": "a" * 40}},
                "repo_patches": [patch.to_json()],
            },
            now,
        )
        return pending, StrategySettlement(0, {}, None, (patch,), None)

    driver.poll_strategy = finish
    loop = MountRunLoopService(api.journal, evaluation_profiles=api.profiles)
    row = loop._start_claimed(
        row, driver=driver, outbound_rule_builder=None, prior_evaluation=None, now=1
    )
    assert row["payload"]["spec"]["api"]["evaluation_total"] == 1
    if stage == "strategy_running":
        row["payload"]["spec"]["api"].pop("evaluation_total")
    now = 2
    root = f"rsi/runs/{rid}/eval/"
    for _ in range(5):
        row = loop.step_scope(row["scope"], driver=driver, store=store, now=now)
        now += 1
        if row["state"] == "failed":
            code = {
                "wrong_unknown_delta": "evaluation_counts_mismatch",
                "wrong_unknown_id": "evaluation_counts_mismatch",
                "old_missing_job": "evaluation_dispatch_unavailable",
                "old_wrong_run": "evaluation_request_changed",
                "old_wrong_deadline": "evaluation_request_changed",
                "old_wrong_digest": "evaluation_request_changed",
                "old_wrong_request": "evaluation_request_changed",
                "old_invalid_job": "evaluation_request_changed",
                "current_wrong_pin": "evaluation_request_changed",
                "missing": "eval_deadline_exceeded",
                "running": "eval_deadline_exceeded",
                "unbound": "evaluation_request_changed",
                "wrong_digest": "evaluation_request_changed",
                "bad_attempt": "invalid_evaluation_cases",
            }.get(stage)
            assert code and code in row["payload"]["error"], row["payload"]
            assert not row["payload"].get("feedback")
            return
        if (
            row["payload"]["phase"] == "eval_queued"
            and f"rsi/runs/{rid}/eval/progress.json" not in api.storage
        ):
            mount = row["payload"]["mount_state"]
            job_key = f"jobs/{rid}"
            if stage == "eval_queued":
                row["payload"]["spec"]["api"].pop("evaluation_total")
            if stage == "eval_queued" or stage.startswith("old_"):
                # Old hosts only persisted the digest in the dispatch marker.
                sha = mount.pop("request_sha256")
                if stage == "old_waiting":
                    original = api.storage.pop(job_key)
                    row = loop.step_scope(
                        row["scope"], driver=driver, store=store, now=now
                    )
                    assert row["state"] == "running" and job_key not in api.storage
                    assert not row["payload"]["mount_state"].get("request_sha256")
                    api.storage[job_key] = original
                    row = loop.step_scope(
                        row["scope"], driver=driver, store=store, now=now
                    )
                    assert row["state"] == "running"
                    assert row["payload"]["mount_state"]["request_sha256"] == sha
                    # A subsequent poll must use the journal pin.
                    assert api.storage.pop(job_key) == original
                elif stage == "old_missing_job":
                    del api.storage[job_key]
                    now = mount["eval_deadline_ts"] + 1
                elif stage == "old_invalid_job":
                    api.storage[job_key] = b"not JSON"
                elif stage == "old_wrong_request":
                    api.storage[root + "request.json"] += b" "
                elif stage.startswith("old_wrong_"):
                    job = json.loads(api.storage[job_key])
                    bad = {
                        "old_wrong_run": {"run_id": "other"},
                        "old_wrong_deadline": {"deadline": job["deadline"] + 1},
                        "old_wrong_digest": {"request_sha256": "0" * 64},
                    }
                    api.storage[job_key] = encode(job | bad[stage])
            if stage == "current_wrong_pin":
                mount["request_sha256"] = "0" * 64
            publish(api.storage, rid, stage)
            if stage in ("late", "missing", "running"):
                now = row["payload"]["mount_state"]["eval_deadline_ts"] + 1
            key = root + "progress.json"
            progress = json.loads(api.storage[key])
            if stage == "missing":
                del api.storage[key]
            elif stage == "running":
                api.storage[key] = encode(progress | {"status": "running"})
            elif stage in (
                "legacy_heartbeat",
                "unbound",
                "wrong_digest",
                "bad_attempt",
            ):
                marker = root + "output/result.json"
                sha = progress.pop("request_sha256")
                if stage != "unbound":
                    api.storage[marker] = encode(
                        json.loads(api.storage[marker]) | {"request_sha256": sha}
                    )
                if stage == "wrong_digest":
                    progress["request_sha256"] = "0" * 64
                progress["cases"][0].pop("attempt")
                if stage == "bad_attempt":
                    progress["cases"][0]["attempt"] = 0
                api.storage[key] = encode(progress)
        if row["state"] == "completed":
            break
    assert not stage.startswith("old_wrong_") and stage not in (
        "old_invalid_job",
        "old_missing_job",
        "current_wrong_pin",
        "wrong_unknown_delta",
        "wrong_unknown_id",
    )
    assert stage not in ("missing", "running", "unbound", "wrong_digest", "bad_attempt")
    assert row["state"] == "completed"
    assert row["payload"]["comparison"]["scheduled"] == 1
    assert row["payload"]["gate"]["verdict"]
    record = api.request("GET", f"/evaluations/{rid}/feedback")
    assert record["summary"]["request_sha256"] == digest(
        api.storage[root + "request.json"]
    )
    if stage in ("baseline_unknown_pass", "baseline_unknown_fail"):
        from agentclaw.community.core.evolution_runs.control.selection import _score

        p = row["payload"]
        assert p["gate"]["verdict"] == "BLOCKED"
        assert p["promotion"]["action"] == "do_not_promote"
        assert not p["promotion"]["auto_merge"] and p["phase"] == "completed"
        assert _score(row) is None
        assert p["comparison"]["scored"] == 0
        assert p["comparison"]["unknown_count"] == 1
        assert p["comparison"]["in_scope_resolved_delta"] == 0
        original = json.loads(api.storage[root + "output/evaluation/comparison.json"])
        assert original["scored"] == 1
        assert original["in_scope_resolved_delta"] == int(
            stage == "baseline_unknown_pass"
        )
        assert record["summary"]["scored"] == 1
        assert record["cases"][0]["outcome"] == (
            "passed" if stage == "baseline_unknown_pass" else "failed"
        )
        assert "INFRA_ERROR" not in json.dumps(record)
    elif stage in ("bridge_unknown", "pairs_unknown"):
        assert row["payload"]["gate"]["verdict"] == "BLOCKED"
        assert record["summary"]["unscored"] == 1
        assert record["summary"]["failed"] == 0
        assert record["cases"][0]["outcome"] == "unscored"
    else:
        assert record["summary"]["failed"] == 1
    driver.start_strategy.assert_called_once()


@pytest.mark.parametrize(
    "field", ["absent", "conditions_sha256", "evaluator_ref", "total"]
)
def test_legacy_unresolvable_profile_never_starts(api, field):
    row = legacy(api)
    if field == "absent":
        del api.profiles["smoke"]
    else:
        api.profiles["smoke"][field] = 0 if field == "total" else "changed"
    row["state"] = "expired"
    api.request("POST", f"/runs/{row['id']}:retry", 409)
    row["state"] = "running"
    driver = Mock()
    loop = MountRunLoopService(api.journal, evaluation_profiles=api.profiles)
    failed = loop._start_claimed(
        row, driver=driver, outbound_rule_builder=None, prior_evaluation=None, now=1
    )
    assert failed["state"] == "failed"
    assert "evaluation_profile_unavailable" in failed["payload"]["error"]
    driver.start_strategy.assert_not_called()


@pytest.mark.parametrize("terminal", ["failed", "cancelled", "expired"])
def test_explicit_evaluation_can_approve_after_interrupted_loop(api, terminal):
    first = legacy(api)
    rid = first["id"]
    first["state"] = "completed"
    p = first["payload"]
    p["spec"]["max_rounds"] = 2
    p["spec"]["api"]["evaluation_total"] = 1
    p.update(
        phase="completed",
        next_round_run_id="second",
        loop_status="continued_next_round",
        feedback={"evaluation_id": rid, "sha256": "digest"},
        mount_state={"frozen_repos": {"demo": {"sha": "a" * 40}}},
        repo_patches=[
            {
                "repo": "demo",
                "base_sha": "a" * 40,
                "unified_diff": "diff",
                "bundle_sha256": "sha256:" + digest(b"diff"),
            }
        ],
        gate={"verdict": "PASS"},
        final_cases=[
            {
                "case_id": "q",
                "baseline": False,
                "candidate": False,
                "status": "completed",
                "attempt": 1,
            }
        ],
        comparison={
            "conditions_sha256": p["spec"]["conditions_sha256"],
            "comparable": True,
            "scheduled": 1,
            "scored": 1,
            "unknown_count": 0,
            "policy_violations": 0,
        },
    )
    api.journal["second"] = first | {
        "id": "second",
        "state": terminal,
        "payload": {
            "spec": p["spec"],
            "round_index": 2,
            "loop_key": p["loop_key"],
            "loop_root_run_id": rid,
            "parent_run_id": rid,
            "prior_evaluation_run_id": rid,
            "phase": terminal,
        },
    }
    api.journal.record_review = lambda row, doc: row["payload"].setdefault(
        "review", doc
    )
    call = api.request
    root = "/runs/" + rid
    summary = call("GET", root)
    assert not summary["selection_final"] and summary["best_candidate"]["run_id"] == rid
    cid = summary["candidate_id"]
    decision = {
        "candidate_id": cid,
        "evaluation_id": rid,
        "decision": "approve",
        "reason": "verified",
    }
    call("POST", root + "/review", 409, json=decision)
    eid = call(
        "POST",
        root + "/evaluations",
        202,
        json={"candidate_id": cid, "profile_ref": "full"},
    )["evaluation_id"]
    evaluation = api.journal[eid]
    ev = evaluation["payload"]
    assert ev["spec"]["api"]["parent_run_id"] == rid and ev["spec"]["max_rounds"] == 1
    assert "next_round_run_id" not in ev
    evaluation["state"] = "completed"
    ev["gate"] = {"verdict": "PASS"}
    decision["evaluation_id"] = eid
    report = {
        "scope_mode": "full",
        "comparison_mode": "paired",
        "comparable": True,
        "scheduled": 5,
        "scored": 5,
        "unknown_count": 0,
        "policy_violations": 0,
        "conditions_sha256": ev["spec"]["conditions_sha256"],
    }
    path = f"rsi/runs/{eid}/eval/output/evaluation/comparison.json"
    api.storage[path] = encode(report | {"scored": 4, "unknown_count": 1})
    call("POST", root + "/review", 409, json=decision)
    api.storage[path] = encode(report)
    assert call("POST", root + "/review", json=decision)["evaluation_id"] == eid
