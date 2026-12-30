"""Verify deployment selection and the immutable boundary between rounds."""

import json
from dataclasses import asdict, dataclass
from types import SimpleNamespace as NS

import pytest
from agentclaw.community.core.evolution_runs.control import (
    bot_feedback,
    feedback,
    receipts,
)
from agentclaw.community.core.evolution_runs.control.deployed_runtime import (
    RuntimeDeployment,
    runtime_dir,
)
from agentclaw.community.core.evolution_runs.control.objects import digest, encode
from agentclaw.community.core.evolution_runs.control.protocols import Rejected


class Registry(dict):
    root = "rsi/registry/test/"
    read_bytes = read = dict.get
    write_bytes = dict.__setitem__

    def create(self, key, data):
        assert key not in self
        self[key] = data


def test_installed_bundle_is_shared_but_namespace_and_strategy_are_verified():
    deployment = RuntimeDeployment(
        "test", {"bot": ("goal", "goal@1"), "repo": ("review", "review@1")}
    )
    registry = Registry()
    sha = deployment.publish(registry)
    assert list(registry)[-1].endswith(".ready")
    assert (
        "rsi/shared/" + runtime_dir(sha) + "/avernet_evolution/workspace.py" in registry
    )
    assert deployment.publish(registry) == sha
    for strategy in [
        {"scope": "bot", "strategy_ref": "goal@1"},
        {"scope": "repo", "release_protocol": "review"},
    ]:
        spec = strategy | {
            "runtime_overlay_rel_dir": runtime_dir(sha),
            "runtime_overlay_sha256": sha,
            "api": {"environment": "test"},
        }
        deployment.bind(registry, spec)
        assert spec["runtime_source"] == "deployment"
        assert deployment.approved_runtime(spec, True) == sha
        for patch in [
            {"scope": "unknown"},
            {"release_protocol": "other"},
            {"runtime_overlay_sha256": "changed"},
            {"runtime_overlay_rel_dir": "other"},
            {"api": {"environment": "other"}},
        ]:
            with pytest.raises(ValueError):
                deployment.approved_runtime(spec | patch, True)
        with pytest.raises(ValueError):
            deployment.approved_runtime(spec, False)
    registry.root = "rsi/registry/other/"
    with pytest.raises(ValueError, match="namespace"):
        deployment.publish(registry)


@dataclass(frozen=True)
class Target:
    bot_id: str = "bot"
    revision_ref: str = "active-revision"


def snapshot(bot):
    store = Registry()
    spec = NS(
        run_id="first",
        conditions_sha256="conditions",
        evaluator_ref="judge@1",
        strategy_ref="goal@1",
        repo_pins=[] if bot else ["repo=commit"],
        bot_experience=Target() if bot else None,
        run_oss_prefix=lambda: "rsi/runs/second",
        scope="scope",
    )
    state = NS(
        request_sha256="a" * 64, frozen_repos={} if bot else {"repo": {"sha": "commit"}}
    )
    api = {
        "mode": "strategy_and_eval",
        "owner": "owner",
        "tenant": "tenant",
        "release_id": "release",
        "environment": "test",
        "request": {"evaluation": {"profile_ref": "review@1"}},
    }
    target = {
        "api": api,
        "max_rounds": 3,
        "conditions_sha256": spec.conditions_sha256,
        "repo_allowlist": ["repo:docs/**"],
        "repo_pins": spec.repo_pins,
    }
    if bot:
        target["bot_experience"] = asdict(spec.bot_experience)
    payload = {
        "spec": target,
        "candidate": {"id": "candidate"},
        "candidate_revision": "candidate-revision",
        "parent_revision": "active-revision",
    }
    rows = [{"case_id": "q1", "attempt": 1, "candidate": False, "baseline": True}]
    ref = feedback.archive(store, spec, state, payload, rows, {})
    payload["feedback"] = ref
    row = {"id": "first", "state": "completed", "payload": payload}
    return NS(
        store=store,
        spec=spec,
        ref=ref,
        ctx=NS(registry=store, row=lambda _: row),
        row=row,
        target=target,
    )


def bind(h, target):
    return feedback.bind(
        h.ctx, {"evaluation_id": "first"}, [feedback.CAPABILITY], target
    )


def test_bot_next_round_uses_only_pinned_genome_and_feedback():
    h = snapshot(True)
    assert bind(h, h.target) == h.ref
    with pytest.raises(Rejected):
        bind(h, h.target | {"bot_experience": {"bot_id": "other"}})
    summary = feedback.stage(h.store, h.spec, h.ref)
    previous = h.row["payload"]
    previous.update(
        bot_feedback.save_genome(
            h.store, "rsi/runs/first", previous, {"skills/demo/SKILL.md": b"edit"}
        )
    )
    child = {"spec": h.target | {"api": h.target["api"] | {"feedback": h.ref}}}
    journal = NS(get=lambda *_: h.row)

    def transfer():
        return feedback.stage_candidate(h.store, journal, h.spec, child, summary)

    sha = transfer()
    staged = h.store["rsi/runs/second/input/evaluation/" + sha + ".json"]
    assert json.loads(staged)["files"] == {"skills/demo/SKILL.md": "edit"}
    assert b"SKILL.md" not in h.store[feedback.path("first", h.ref["sha256"])]
    previous["candidate_revision"] = "changed"
    with pytest.raises(Rejected):
        transfer()
    previous["candidate_revision"] = "candidate-revision"
    h.store["rsi/runs/first/eval/genome/" + sha + ".json"] = b"changed"
    with pytest.raises(Rejected):
        transfer()


@pytest.mark.parametrize(
    "fault", ["none", "wrong_attempt", "wrong_digest", "wrong_run", "invalid_json"]
)
def test_late_analysis_is_verified_and_does_not_replace_the_original_input(fault):
    h = snapshot(False)
    assert bind(h, h.target) == h.ref
    prefix = "rsi/runs/first/eval/analysis/root-causes"
    md = b"private raw report"
    result = {
        "version": 1,
        "evaluation_id": "other" if fault == "wrong_run" else "first",
        "request_sha256": "a" * 64,
        "markdown_sha256": "changed" if fault == "wrong_digest" else digest(md),
        "groups": [
            {
                "category": "MISSING_CHECK",
                "finding": "Skipped validation",
                "evidence": "One test failed",
                "next_check": "Run the missing check",
                "cases": [
                    {"case_id": "q1", "attempt": 2 if fault == "wrong_attempt" else 1}
                ],
            }
        ],
    }
    h.store[prefix + ".json"] = b"{" if fault == "invalid_json" else encode(result)
    h.store[prefix + ".md"] = md
    ref = bind(h, h.target)
    raw = feedback.read(h.store.read, ref)
    assert md not in raw
    assert (b"Skipped validation" in raw) == (fault == "none")
    assert (ref != h.ref) == (fault == "none")
    assert b"Skipped validation" not in feedback.read(h.store.read, h.ref)
    assert feedback.stage(h.store, h.spec, ref)["repo_pins"] == {"repo": "commit"}
    with pytest.raises(Rejected):
        bind(h, h.target | {"repo_pins": ["repo=other"]})
    h.store[feedback.path("first", ref["sha256"])] = b"changed"
    with pytest.raises(Rejected):
        feedback.stage(h.store, h.spec, ref)


@pytest.mark.parametrize(
    "fault",
    ["valid", "duplicate", "count", "confirmation", "score", "identity", "attempt"],
)
def test_reconcile_final_receipt_with_per_case_counts(fault):
    spec = NS(run_id="first", conditions_sha256="conditions")
    rows = [
        {
            "case_id": key,
            "attempt": 1,
            "candidate": passed,
            "baseline": not passed,
            "status": "completed",
        }
        for key, passed in [("a", True), ("b", False)]
    ]
    confirmation = NS(
        instance_ids=["b"], before_passes={"b": 2}, after_passes={"b": 0}, k=2
    )
    report = NS(
        comparison_mode="paired",
        comparison_id="first",
        conditions_sha256="conditions",
        scheduled=2,
        scored=2,
        unknown_count=0,
        scope_mode="full",
        in_scope_regression_count=1,
        in_scope_resolved_delta=0,
        needs_paired_confirmation_ids=["b"],
        paired_confirmation=confirmation,
    )
    if fault == "valid":
        receipts.validate_report(report, spec, 2, rows)
        return
    if fault == "duplicate":
        rows[1]["case_id"] = "a"
    if fault == "count":
        report.in_scope_resolved_delta = 1
    if fault == "confirmation":
        confirmation.before_passes["b"] = 3
    if fault == "score":
        rows[1]["candidate"] = 1
    if fault == "identity":
        report.comparison_id = "other"
    if fault == "attempt":
        rows[1]["attempt"] = False
    with pytest.raises(Rejected):
        receipts.validate_report(report, spec, 2, rows)


@pytest.mark.parametrize("bot", [False, True])
def test_large_feedback_preserves_verified_results_and_mount(bot):
    h = snapshot(bot)
    state = NS(
        request_sha256="a" * 64, frozen_repos={} if bot else {"repo": {"sha": "commit"}}
    )
    rows = [dict(case_id=f"case{i}", attempt=1, candidate=False) for i in range(300)]
    tests = [
        dict(status="FAIL", group="fail_to_pass", test_id="测试" * 150 + str(i))
        for i in range(20)
    ]
    info = dict(attempt=1, outcome=False, failed_tests=tests, failed_test_count=22)
    source = {"diagnostics": {r["case_id"]: info for r in rows}}
    payload = h.row["payload"]
    ref = feedback.archive(h.store, h.spec, state, payload, rows, source)
    raw = feedback.read(h.store.read_bytes, ref)
    doc = json.loads(raw)
    assert len(raw) <= feedback.MAX_BYTES
    assert feedback.stage(h.store, h.spec, ref) == doc["summary"]
    assert doc["summary"]["failed"] == len(rows)
    assert doc["summary"]["truncated"] and doc["summary"]["omitted_cases"] == 0
    assert doc["summary"]["omitted_failed_tests"] == 19 * len(rows)
    assert doc["root_causes"]["counts"]["hypothesis"] == len(rows)
    assert len(doc["cases"]) == len(rows)
    assert doc["cases"][0]["evidence"]["failed_test_count"] == 22
    assert len(doc["cases"][0]["evidence"]["failed_tests"]) == 1
    assert not any("document" in c for c in doc["cases"])
    assert json.loads(doc["documents"]["cases.json"]) == doc["cases"]
    assert json.loads(doc["documents"]["summary.json"]) == doc["summary"]
    assert feedback.archive(h.store, h.spec, state, payload, rows, source) == ref
    assert len(info["failed_tests"]) == 20


def test_queued_runtime_survives_deployment_but_cannot_be_bound_again(monkeypatch):
    from agentclaw.community.core.evolution_runs.control import deployed_runtime

    deployment = RuntimeDeployment("test", {"bot": ("goal", "goal@1")})
    registry = Registry()
    pinned = "sha256:" + "a" * 64
    current = "sha256:" + "b" * 64
    spec = {
        "scope": "bot",
        "strategy_ref": "goal@1",
        "runtime_overlay_rel_dir": runtime_dir(pinned),
        "runtime_overlay_sha256": pinned,
        "api": {"environment": "test"},
    }
    monkeypatch.setattr(
        deployed_runtime, "installed_runtime", lambda: (pinned, {"sdk": b"v1"})
    )
    deployment.bind(registry, spec)
    monkeypatch.setattr(
        deployed_runtime, "installed_runtime", lambda: (current, {"sdk": b"v2"})
    )
    before = dict(registry)
    assert deployment.approved_runtime(spec, True, registry=registry) == pinned
    with pytest.raises(ValueError):
        deployment.bind(registry, spec)
    for patch in [
        {"runtime_overlay_rel_dir": runtime_dir(current)},
        {"runtime_overlay_sha256": "../escape"},
        {"api": {"environment": "other"}},
        {"scope": "other"},
    ]:
        with pytest.raises(ValueError):
            deployment.approved_runtime(spec | patch, True, registry=registry)
    assert registry == before
    receipt = registry.root + "runtimes/" + pinned[7:] + ".ready"
    registry[receipt] = current.encode()
    with pytest.raises(ValueError):
        deployment.approved_runtime(spec, True, registry=registry)
    del registry[receipt]
    with pytest.raises(ValueError):
        deployment.approved_runtime(spec, True, registry=registry)


@pytest.mark.parametrize(
    "bad", [[], {"wrong": {}}, {"q1": {"attempt": 2, "outcome": False}}]
)
def test_optional_invalid_diagnostics_cannot_discard_verified_scores(bad):
    h = snapshot(False)
    rows = [{"case_id": "q1", "attempt": 1, "candidate": False, "baseline": True}]
    ref = feedback.archive(
        h.store,
        h.spec,
        NS(request_sha256="a" * 64, frozen_repos={"repo": {"sha": "commit"}}),
        h.row["payload"],
        rows,
        {"diagnostics": bad},
    )
    doc = json.loads(feedback.read(h.store.read, ref))
    assert doc["summary"]["failed"] == 1 and doc["summary"]["scored"] == 1
    assert doc["summary"]["diagnostics_omitted"]
    assert doc["cases"][0]["root_cause"] is None


@pytest.mark.parametrize("category", ["factual_accuracy", "PARIS"])
def test_reference_feedback_screens_pre_upgrade_judge_evidence_before_staging(category):
    from agentclaw.community.core.evolution_runs.control.bot_catalog import questions

    h = snapshot(True)
    p = h.row["payload"]
    plan = {
        "protocol": 1,
        "rule": {
            "kind": "llm_judge",
            "model": "judge",
            "rubric": "accuracy",
            "pass_score": 7,
        },
    }
    cases = questions(
        [
            {
                "case_id": "q1",
                "turns": ["Capital?"],
                "reference": ["The capital is Paris."],
            }
        ]
    )
    h.spec.conditions_sha256 = digest(encode([plan, cases]))
    h.target.update(
        bot_plan=plan, bot_eval_cases=cases, conditions_sha256=h.spec.conditions_sha256
    )
    grade = {
        "score": 3,
        "reason": "Should have answered Paris",
        "diagnosis": {
            "category": category,
            "root_cause": "Forgot Paris",
            "evidence": "No Paris",
            "suggestion": "Try Paris",
            "confidence": "high",
        },
    }
    pair = {
        "candidate": {"cases": [{"case_id": "q1", "passed": False, "grade": grade}]}
    }
    p["bot_eval_pair"] = pair
    raw = encode(pair)
    p["evidence"] = {"evaluation/pair.json": "sha256:" + digest(raw)}
    h.store[h.spec.run_oss_prefix() + "/eval/output/evaluation/pair.json"] = raw
    ref = bot_feedback.archive(
        h.store, h.spec, NS(request_sha256="a" * 64, frozen_repos={}), p
    )
    p["feedback"] = ref
    assert bind(h, h.target) == ref
    feedback.stage(h.store, h.spec, ref)
    mounted = h.store[
        h.spec.run_oss_prefix() + "/input/evaluation/" + ref["sha256"] + ".json"
    ]
    assert b"Paris" not in mounted and b"PARIS" not in mounted
    doc = json.loads(mounted)
    assert doc["summary"]["failed"] == 1
    assert doc["cases"][0]["reason"] == "Conversation score 3/10 below threshold 7/10."
    expected = "FACTUAL_ACCURACY" if category == "factual_accuracy" else None
    assert doc["cases"][0]["evidence"].get("diagnosis_kind") == expected
    (group,) = doc["root_causes"]["groups"]
    assert group["category"] == (expected or "BELOW_THRESHOLD")
    assert group["status"] == ("hypothesis" if expected else "unknown")
    assert group["finding"] == doc["cases"][0]["reason"]
    assert group["examples"] == [{"case_id": "q1"}]
    assert "root-causes.md" not in doc["documents"]


@pytest.mark.parametrize("referenced", [True, False])
def test_legacy_bot_feedback_checks_original_reference_policy_before_mount(referenced):
    h = snapshot(True)
    h.target.update(
        bot_plan={"rule": {"kind": "llm_judge"}},
        bot_eval_cases=[{"reference": ["The capital is Paris."] if referenced else []}],
    )
    old = json.loads(feedback.read(h.store.read, h.ref))
    old["summary"].pop("bot_projection_version", None)
    old["documents"]["evaluation.md"] = "Should have answered Paris"
    raw = encode(old)
    ref = {"evaluation_id": "first", "sha256": digest(raw)}
    h.store[feedback.path("first", ref["sha256"])] = raw
    h.row["payload"]["feedback"] = ref
    journal = NS(get=lambda *_: h.row)
    if referenced:
        with pytest.raises(Rejected, match="feedback_requires_reevaluation"):
            bind(h, h.target)
        with pytest.raises(Rejected, match="feedback_requires_reevaluation"):
            feedback.stage(h.store, h.spec, ref, journal=journal)
        assert not any("/input/evaluation/" in key for key in h.store)
    else:
        assert bind(h, h.target) == ref
        assert feedback.stage(h.store, h.spec, ref, journal=journal) == old["summary"]


@pytest.mark.parametrize(
    "fault", ["lost_ack", "delayed_read", "read_timeout", "missing", "corrupted"]
)
def test_feedback_write_must_read_back_the_exact_verified_bytes(fault):
    h = snapshot(False)
    writes = []

    def write(key, raw):
        writes.append(key)
        if fault == "missing":
            raise RuntimeError("write failed")
        h.store[key] = b"changed" if fault == "corrupted" else raw
        if fault == "lost_ack":
            raise TimeoutError("write acknowledgement lost")

    def read(key):
        if (
            fault in ("delayed_read", "read_timeout")
            and writes
            and key == writes[0]
            and not getattr(read, "delayed", False)
        ):
            read.delayed = True
            if fault == "read_timeout":
                raise TimeoutError("read timeout")
            return None
        return h.store.get(key)

    h.store.write_bytes, h.store.read_bytes = write, read

    def archive():
        return feedback.archive(
            h.store,
            h.spec,
            NS(request_sha256="b" * 64, frozen_repos={"repo": {"sha": "commit"}}),
            h.row["payload"],
            [{"case_id": "q1", "attempt": 1, "candidate": True, "baseline": True}],
            {},
        )

    if fault in ("corrupted", "missing"):
        with pytest.raises(Rejected, match="feedback_write_failed"):
            archive()
    else:
        ref = archive()
        assert digest(feedback.read(read, ref)) == ref["sha256"]
    assert len(writes) == 1


def test_mixed_missing_arms_accept_only_coherent_denominators():
    from avernet_evolution.core.evolution_verify.rsi_gate import ComparisonReport

    spec = NS(run_id="first", conditions_sha256="f" * 64)
    rows = [
        dict(case_id=key, attempt=1, status="completed", baseline=b, candidate=c)
        for key, b, c in [
            ("gain", False, True),
            ("loss", True, False),
            ("no_before", None, True),
            ("no_after", True, None),
            ("neither", None, None),
        ]
    ]
    paired = ComparisonReport(
        comparison_id="first",
        comparison_mode="paired",
        comparable=True,
        conditions_sha256=spec.conditions_sha256,
        scheduled=5,
        scored=2,
        unknown_count=3,
        in_scope_regression_count=1,
        in_scope_resolved_delta=0,
    )
    bridge = paired.model_copy(
        update={
            "scored": 3,
            "unknown_count": 2,
            "in_scope_regression_count": 2,
            "needs_paired_confirmation_ids": ["loss", "no_after"],
        }
    )
    assert receipts.validate_report(paired, spec, 5, rows) == paired
    assert receipts.validate_report(bridge, spec, 5, rows) == paired
    assert bridge.scored == 3 and bridge.in_scope_regression_count == 2
    for invalid in (
        {"scored": 4, "unknown_count": 1},
        {"scored": 2, "unknown_count": 3},
        {"in_scope_resolved_delta": 1},
        {"in_scope_regression_count": 1, "needs_paired_confirmation_ids": ["loss"]},
        {"needs_paired_confirmation_ids": ["loss", "no_before"]},
    ):
        with pytest.raises(Rejected, match="evaluation_counts_mismatch"):
            receipts.validate_report(bridge.model_copy(update=invalid), spec, 5, rows)
