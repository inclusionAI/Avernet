"""Exercise task projection and durable approval through the mounted control plane."""

import json
from dataclasses import replace

import pytest

from agentclaw.community.core.evolution_runs.control import (
    auto_pr,
    datasets,
    task_config,
)
from agentclaw.community.core.evolution_runs.control.objects import digest
from agentclaw.community.core.evolution_runs.control.protocols import Actor, Rejected

from .test_datasets import create, ready
from .test_datasets import enabled as enabled
from .test_experience_dataset import published_profile
from .test_mounted_http import PUBLISH, RUN
from .test_mounted_http import api as api


def context(api):
    return api.service.context(Actor(api.service.tenant, api.caller.user_id))


@pytest.mark.parametrize("owner", ["other", "newcomer"])
def test_automatic_owner_preview_and_run_share_admission(api, owner):
    profile, _ = published_profile(api)
    pid = profile["profile_id"]
    api.service.cfg = replace(
        api.policy,
        dynamic_bot_targets=True,
        shared_bot_profiles={pid: "user"},
        self_service_bot_profile=pid,
        strategy_identity="source:user",
        bot_targets={},
    )
    api.caller.user_id = owner
    api.bots.resolve.return_value.owner_id = owner
    call = api.request
    body = {
        "config_version": 1,
        "target": {"type": "bot", "bot_id": "mine"},
        "budget": {"max_rounds": 1},
    }
    for change in (
        {"strategy": {"ref": "other/strategy@1"}},
        {"evaluation": {"profile_ref": "full"}},
    ):
        call("POST", "/task-config:preview", 403, json=body | change)
        call(
            "POST",
            "/task-configs",
            403,
            json={"name": "invalid", "config": body | change},
        )
        call("POST", "/runs", 403, json=body | change)
    preview = call("POST", "/task-config:preview", json=body)
    rid = call("POST", "/runs", 202, json=preview)["run_id"]
    spec = api.journal[rid]["payload"]["spec"]
    assert spec["api"]["owner_source"] and spec["strategy_identity"] == "mine:" + owner
    if owner == "newcomer":
        call("GET", "/task-templates/aicoding", 403)
        call("GET", "/datasets", 403)
    api.caller.user_id = "user"
    call("GET", "/tasks/" + rid, 404)


def test_selector_never_reads_another_operators_catalog(enabled):
    api = enabled
    ref, _ = create(api)
    ready(api, ref)
    for selector in ("history", ref):
        assert datasets.resolve_selector(context(api), selector) == ref
    api.caller.user_id = "other"
    for selector in ("history", ref):
        with pytest.raises(Rejected) as failure:
            datasets.resolve_selector(context(api), selector)
        assert "not_found" in failure.value.code


REPO = {
    "config_version": 1,
    "target": {"type": "aicoding"},
    "budget": {"max_rounds": 1},
}


@pytest.fixture
def repo(api):
    api.request("POST", "/strategies", 201, json=PUBLISH | {"input_schema": {}})
    api.service.cfg = replace(
        api.policy,
        pr_delivery=True,
        repo_task_template={
            "target": {
                "type": "aicoding",
                "version": "main",
                "scope": {"demo": ["docs/**"]},
            },
            "strategy": {"ref": RUN["strategy_ref"]},
            "inputs": {},
            "evaluation": {"enabled": True, "profile_ref": "full", "mode": "paired"},
        },
    )
    return api


def test_preview_and_preset_do_not_enable_single_round_gates(repo):
    call = repo.request
    preview = call("POST", "/task-config:preview", json=REPO)
    assert call("POST", "/task-config:preview", json=preview) == preview
    data = {"name": "standalone", "config": preview}
    saved = call("POST", "/task-configs", 201, json=data, key="save")
    assert call("POST", "/task-configs", 201, json=data, key="save") == saved
    assert saved["config"] == preview
    path = f"/task-configs/{saved['preset_id']}/versions"
    headers = {"If-Match": saved["etag"]}
    updated = call("POST", path, 201, headers=headers, json=data | {"name": "updated"})
    call("POST", path, 409, headers=headers, json=data)
    assert call("GET", path)["items"] == [updated, saved]
    for body in (REPO, preview, saved["config"]):
        rid = call("POST", "/runs", 202, json=body)["run_id"]
        meta = repo.journal[rid]["payload"]["spec"]["api"]
        assert not meta.get("loop_policy") and not meta.get("create_pr_after_approval")
    repo.caller.user_id = "other"
    assert not call("GET", "/task-configs")["items"]
    call("GET", "/task-configs/" + saved["preset_id"] + "/versions", 404)


def test_projection_keeps_effective_defaults_and_drops_unused_dataset(repo):
    template = repo.service.cfg.repo_task_template
    template["strategy"].update(goal="review", params={"level": 2})
    template["inputs"].update(bindings=[], evaluation_id="previous")
    ctx = context(repo)

    def project(body):
        task = task_config.normalize(ctx, body)
        config = task_config.project(ctx, body, task["request"], None, False)
        assert task_config.normalize(ctx, config) == task
        return config

    config = project(REPO)
    assert (
        config["strategy"] == template["strategy"]
        and config["inputs"] == template["inputs"]
    )
    template["strategy"] = {"ref": "other@1"}
    config = project(
        REPO | {"strategy": {"ref": RUN["strategy_ref"]}, "inputs": {"dataset": ""}}
    )
    assert config["inputs"] == {}


def completed(repo, body=REPO):
    rid = repo.request("POST", "/runs", 202, json=body)["run_id"]
    row = repo.journal[rid]
    row["state"] = "completed"
    p = row["payload"]
    p.update(
        phase="completed",
        round_index=1,
        gate={"verdict": "PASS"},
        mount_state={"frozen_repos": {"demo": {"sha": "a" * 40}}},
        repo_patches=[
            {
                "repo": "demo",
                "base_sha": "a" * 40,
                "unified_diff": "diff",
                "bundle_sha256": "sha256:" + digest(b"diff"),
            }
        ],
        comparison={
            "scope_mode": "full",
            "comparison_mode": "paired",
            "comparable": True,
            "scheduled": 5,
            "scored": 5,
            "unknown_count": 0,
            "policy_violations": 0,
            "conditions_sha256": p["spec"].get("conditions_sha256"),
        },
    )
    return rid


def test_standalone_comparison_requires_verified_scores(repo):
    ids = [completed(repo) for _ in range(2)]
    url = "/experiments/compare?ids=" + ",".join(ids)
    assert not repo.request("GET", url)["comparable"]
    for index, rid in enumerate(ids):
        p = repo.journal[rid]["payload"]
        p.update(
            feedback={"evaluation_id": rid, "sha256": "archive"},
            scores=[{"candidate": i >= index} for i in range(5)],
        )
    result = repo.request("GET", url)
    assert result["comparable"], result["differences"]
    assert result["items"][1]["passed_delta"] == -1


@pytest.mark.parametrize("fault", [RuntimeError, ValueError, OSError])
@pytest.mark.parametrize("recovery", ["success", "stale", "revoked"])
def test_durable_approval_and_handoff(repo, monkeypatch, fault, recovery):
    rid = completed(repo)
    row = repo.journal[rid]
    p = row["payload"]
    p["spec"]["api"]["create_pr_after_approval"] = True
    repo.storage[f"rsi/runs/{rid}/eval/output/evaluation/comparison.json"] = json.dumps(
        p["comparison"]
    ).encode()
    repo.journal.record_review = lambda row, doc: row["payload"].setdefault(
        "review", doc
    )
    call = repo.request
    root = "/runs/" + rid
    decision = {
        "candidate_id": call("GET", root)["candidate_id"],
        "evaluation_id": rid,
        "decision": "approve",
        "reason": "verified",
    }
    registry = context(repo).registry
    original = registry.create

    def outage(key, value):
        if key.startswith("rsi/pr-jobs/"):
            raise fault("registry offline")
        return original(key, value)

    with monkeypatch.context() as m:
        m.setattr(registry, "create", outage)
        result = call("POST", root + "/review", key="approve", json=decision)
        assert result["delivery"]["status"] == "pending"
        assert call("POST", root + "/review", key="approve", json=decision) == result
        assert call("GET", "/tasks/" + rid)["delivery_status"] == "pending"
        with pytest.raises(fault):
            auto_pr.recover(
                repo.service, row, lambda: pytest.fail("premature acknowledgement")
            )
    cfg = repo.service.cfg
    if recovery == "stale":
        p["review"]["evidence_sha256"] = "changed"
    if recovery == "revoked":
        repo.service.cfg = replace(cfg, operators=frozenset({"other"}))
    ack = []
    for _ in range(2):
        auto_pr.recover(repo.service, row, lambda: ack.append(True))
    assert len(ack) == 2
    repo.service.cfg = cfg
    status = "queued" if recovery == "success" else "blocked"
    assert sum(k.startswith("rsi/pr-jobs/") for k in repo.storage) == int(
        status == "queued"
    )
    assert call("GET", "/tasks")["items"][0]["delivery_status"] == status
    receipt = call("GET", root + "/delivery")
    detail = call("GET", "/tasks/" + rid)
    assert receipt["status"] == status and detail["delivery"] == receipt["delivery"]
    assert detail["review"] == receipt["review"]
    if status == "blocked":
        assert detail["delivery"]["reason"] == (
            "approval_stale" if recovery == "stale" else "access_denied"
        )
