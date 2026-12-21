"""Exercise the mounted control protocol with a local resolver and receiver."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agentclaw.community.core.evolution_runs.control.driver import ApiMountDriver
from agentclaw.community.core.evolution_runs.control.objects import digest, encode
from agentclaw.community.core.evolution_runs.control.protocols import Rejected
from agentclaw.community.core.evolution_runs.control.snapshots import (
    bind_baseline,
    resolve_source,
)
from agentclaw.community.core.evolution_runs.mount_loop import (
    MountRunLoopService,
    _spec_from_payload,
)


class Driver(ApiMountDriver):
    def _job_key(self, rid):
        return f"jobs/{rid}"


@pytest.fixture
def run():
    pins = {"demo": "a" * 40, "dependency": "b" * 40}
    profile = dict(
        kind="repo", evaluator_ref="example/eval@1", conditions_sha256="c" * 64, total=2
    )
    receipt = dict(
        **profile,
        pins=pins,
        baseline_id="stable",
        scores_sha256="f" * 64,
        scored=2,
        unknown=0,
        complete=True,
    )
    files = {
        "registry/baselines/" + profile["conditions_sha256"] + ".json": encode(receipt)
    }
    cfg = SimpleNamespace(
        repository="demo",
        snapshot_ref="main",
        snapshot_repositories=tuple(pins),
        profiles={"full": profile},
    )
    ctx = SimpleNamespace(
        cfg=cfg, registry=SimpleNamespace(root="registry/", read=files.get)
    )
    config = {"profile_ref": "full", "baseline_id": "stable"}
    _, request = resolve_source(ctx, pins["demo"])
    api = dict(
        environment="test",
        tenant="example",
        owner="owner",
        manifest=[],
        snapshot_request=request,
        baseline=bind_baseline(ctx, config, []),
    )
    spec = dict(
        api=api,
        scope="sample",
        profile="repo",
        strategy_image="",
        strategy_ref="example/demo@1",
        oss_mount_id="mount",
        repo_pins=[],
        requested_mode="paired",
        **profile,
    )
    row = dict(
        id="run",
        state="running",
        payload=dict(spec=spec, io_mode="mount_v1", phase="pending"),
    )
    journal = Mock()
    journal.get.return_value = row
    journal.page.return_value = (1, [row])

    def move(current, state, payload):
        current.update(state=state, payload=payload)
        return current

    journal.move.side_effect = move
    store = Mock(read_bytes=files.get, write_bytes=files.__setitem__)
    driver = Driver(journal=journal, coordinator=Mock(), store=store, sandbox=Mock())
    return SimpleNamespace(
        row=row,
        spec=spec,
        files=files,
        store=store,
        driver=driver,
        ctx=ctx,
        config=config,
        pins=pins,
        receipt=receipt,
        loop=MountRunLoopService(journal),
    )


@pytest.mark.parametrize(
    "fault", ["timeout", "wrong_commit", "wrong_dependency", "none"]
)
def test_checkpoint_before_launch(run, fault):
    loop, driver = run.loop, run.driver
    loop._start_claimed(
        run.row,
        driver=driver,
        outbound_rule_builder=None,
        prior_evaluation=None,
        now=10,
    )

    def advance(now):
        return loop.step_scope("sample", driver=driver, now=now)["payload"]

    assert advance(20)["phase"] == "snapshot_pending"
    key = "rsi/registry/test/snapshots/"
    job = json.loads(run.files[key + "requests/run.json"])
    assert job["deadline"] == 910
    pins = dict(run.pins)
    if fault == "wrong_commit":
        pins["demo"] = "e" * 40
    if fault == "wrong_dependency":
        pins["dependency"] = "d" * 40
    run.files[key + "results/run.json"] = encode(
        dict(request=job, status="ready", pins=pins)
    )
    result = advance(910 if fault == "timeout" else 30)
    driver._sandbox.start.assert_not_called()
    if fault != "none":
        assert result["phase"] == "failed"
        assert not result["spec"]["repo_pins"]
        assert {
            "wrong_commit": "target_changed",
            "wrong_dependency": "baseline_snapshot_mismatch",
            "timeout": "snapshot_timeout",
        }[fault] in result["error"]
        return
    assert result["phase"] == "snapshot_ready"
    spec = _spec_from_payload("run", result["spec"])
    run.files["rsi/shared/repos/latest.json"] = b"invalid"
    assert spec.pinned_snapshot
    assert driver._freeze_repos(spec) == result["mount_state"]["frozen_repos"]
    assert dict(item.split("=") for item in spec.repo_pins) == pins


def test_reference_requires_complete_results_and_matching_pins(run):
    pins = [f"{key}={value}" for key, value in run.pins.items()]
    assert bind_baseline(run.ctx, run.config, pins)["baseline_id"] == "stable"
    with pytest.raises(Rejected, match="baseline_snapshot_mismatch"):
        bind_baseline(run.ctx, run.config, pins[:1])
    key = next(iter(run.files))
    for change in (
        {"unknown": 1},
        {"scored": 1},
        {"complete": False},
        {"conditions_sha256": "a" * 64},
    ):
        run.files[key] = encode(run.receipt | change)
        with pytest.raises(Rejected, match="baseline_unavailable"):
            bind_baseline(run.ctx, run.config, pins)


def test_fork_requires_proof_for_exact_request_before_settlement(run):
    run.spec["api"]["parent_run_id"] = "origin"
    run.row["payload"].update(
        source_frozen={name: {"sha": sha} for name, sha in run.pins.items()},
        repo_patches=[
            dict(
                repo="demo",
                base_sha=run.pins["demo"],
                unified_diff="patch",
                bundle_sha256="sha256:" + digest(b"patch"),
            )
        ],
    )
    spec = _spec_from_payload("run", run.spec)
    state = run.driver.start_strategy(spec, now=10)
    assert state.phase == "eval_queued"
    root = spec.run_oss_prefix() + "/eval/"
    request = run.files[root + "request.json"]
    assert json.loads(request)["baseline"] == spec.baseline

    def poll(now=20):
        return run.driver.poll_evaluation(state, spec, (), now=now)

    assert poll() == (state, None)
    assert poll(state.eval_deadline_ts)[0].error == "eval_deadline_exceeded"
    marker = dict(
        evaluation_kind="comparison", report_file="evaluation/comparison.json"
    )
    run.files[root + "output/result.json"] = encode(marker)
    with pytest.raises(ValueError, match="baseline_proof_missing"):
        poll()
    proof = dict(
        request_sha256=digest(request),
        scores_sha256=run.receipt["scores_sha256"],
        status="verified",
    )
    for fault in (
        {"request_sha256": "b" * 64},
        {"scores_sha256": "c" * 64},
        {"status": "rejected"},
    ):
        run.files[root + "baseline-check.json"] = encode(proof | fault)
        with pytest.raises(Rejected, match="baseline_identity_mismatch"):
            poll()
    run.files[root + "baseline-check.json"] = encode(proof)

    def download(prefix, path):
        (path / "result.json").write_bytes(encode(marker))
        (path / "evaluation").mkdir()
        (path / "evaluation/comparison.json").write_bytes(
            encode(
                dict(
                    comparison_mode="paired",
                    conditions_sha256=spec.conditions_sha256,
                    baseline_id="wrong",
                )
            )
        )

    run.store.download_prefix.side_effect = download
    with pytest.raises(ValueError, match="baseline_identity_mismatch"):
        poll()
    marker["report_file"] = "other.json"
    with pytest.raises(ValueError, match="expected a paired comparison"):
        poll()
    run.driver._coordinator.settle_evaluation_output.assert_not_called()
    run.driver._sandbox.start.assert_not_called()


def test_strategy_only_keeps_verified_patch_when_baseline_service_is_unavailable(
    tmp_path, monkeypatch
):
    from agentclaw.community.core.evolution_runs import (
        mount_run_coordinator as coordinator,
    )
    from agentclaw.community.core.evolution_runs.mount_driver import MountRunState

    baselines = Mock()
    baselines.get_active.side_effect = RuntimeError("reference offline")
    candidate = {"kind": "repo"}
    patch = Mock()
    verify = Mock(
        return_value=dict(
            repo_patches=[patch], candidate=candidate, state=None, summary={}
        )
    )
    monkeypatch.setattr(coordinator, "verify_mounted_strategy_output", verify)
    service = coordinator.MountRunCoordinator(Mock(), baselines)
    storage = Mock(read_bytes=Mock(return_value=b'{"status":"completed"}'))
    row = {"state": "running", "payload": {"spec": {"api": {"mode": "strategy_only"}}}}
    driver = Driver(
        journal=Mock(get=Mock(return_value=row)),
        coordinator=service,
        store=storage,
        sandbox=Mock(),
    )
    state = MountRunState(
        run_id="run", phase="strategy_running", sandbox_id="instance", deadline_ts=100
    )
    spec = _spec_from_payload(
        "run",
        dict(
            scope="demo",
            profile="demo",
            strategy_ref="example/demo@1",
            strategy_image="",
            evaluator_ref="example/eval@1",
            oss_mount_id="mount",
            requested_mode="paired",
        ),
    )
    completed, settlement = driver.poll_strategy(state, spec, now=50)
    verify.assert_called_once()
    assert completed.phase == "completed"
    assert settlement.repo_patches == (patch,) and settlement.candidate == candidate
    baselines.get_active.assert_not_called()
    storage.write_bytes.assert_not_called()
