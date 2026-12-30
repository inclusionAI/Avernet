"""Exercise the Bot evaluation catalog through the authenticated mounted API."""

import json
from dataclasses import replace

import pytest

from .test_mounted_http import api as api


def test_bot_registrations_freeze_versions_and_isolate_owners(api):
    from agentclaw.community.core.evolution_runs.control.bot_catalog import (
        verified_cases,
    )

    call = api.request
    path = "/bot/benchmarks"
    cases = [
        {
            "case_id": "101",
            "turns": ["remember", "recall"],
            "reference": ["private", "answer"],
        }
    ]
    bench = {"name": "multi", "version": "1", "cases": cases}
    call("POST", path, 422, json=bench | {"cases": cases * 2})
    first = call("POST", path, 201, key="publish-one", json=bench)
    assert call("POST", path, 201, key="publish-one", json=bench) == first
    assert call("GET", path)["total"] == 1
    assert call("GET", path + "/multi")["active"] == "1"
    etag = {"If-Match": first["etag"]}
    call("POST", path, 409, json=bench, headers=etag)
    call("POST", path, 412, json=bench | {"version": "2"})
    rule = {
        "kind": "llm_judge",
        "model": "test-model",
        "rubric": "correctness",
        "pass_score": 7,
    }
    judge = {"name": "quality", "version": "1", "rule": rule}
    call(
        "POST",
        "/bot/evaluators",
        403,
        json=judge | {"rule": rule | {"model": "unapproved"}},
    )
    call("POST", "/bot/evaluators", 422, json=judge | {"rule": rule | {"url": "other"}})
    call("POST", "/bot/evaluators", 201, json=judge)
    config = {
        "profile_ref": "bot-registered@1.0.0",
        "benchmark_ref": "multi",
        "evaluator_ref": "quality",
    }
    request = {
        "strategy_ref": "examples/goal@1.0.0",
        "execution_mode": "strategy_and_eval",
        "target": {"kind": "bot", "bot_id": "target"},
        "params": {"goal": "clarify"},
        "evaluation": config,
    }
    rid = call("POST", "/runs", 202, json=request)["run_id"]
    spec = api.journal[rid]["payload"]["spec"]
    assert verified_cases(spec)[0]["reference"] == ["private", "answer"]
    assert "private" not in json.dumps(spec["params"])
    assert spec["api"]["request"]["evaluation"]["benchmark_ref"] == "multi@1"
    assert spec["api"]["request"]["evaluation"]["evaluator_ref"] == "quality@1"
    second = call(
        "POST",
        path,
        201,
        json=bench
        | {"version": "2", "cases": [{"case_id": "102", "turns": ["other"]}]},
        headers=etag,
    )
    assert verified_cases(spec)[0]["case_id"] == "101"
    rid2 = call("POST", "/runs", 202, json=request)["run_id"]
    assert verified_cases(api.journal[rid2]["payload"]["spec"])[0]["case_id"] == "102"
    assert call("GET", path + "/multi/versions/1")["cases"][0]["case_id"] == "101"
    call("POST", path + "/multi:activate", 412, json={"version": "1"}, headers=etag)
    assert (
        call(
            "POST",
            path + "/multi:activate",
            json={"version": "1"},
            headers={"If-Match": second["etag"]},
        )["active"]
        == "1"
    )
    assert spec["eval_timeout_s"] == 86400
    other = api.journal[rid2]
    other["state"] = "completed"
    other["payload"].update(
        mount_state={"phase": "completed"}, candidate={"patch_sha256": "other"}
    )
    new_id = call(
        "POST",
        f"/runs/{rid2}/evaluations",
        202,
        json={
            "candidate_id": call("GET", f"/runs/{rid2}")["candidate_id"],
            "profile_ref": "bot-keywords@1.0.0",
            "cases": [{"prompt": "hello", "keywords": ["ok"]}],
        },
    )["evaluation_id"]
    assert api.journal[new_id]["payload"]["spec"]["eval_timeout_s"] == 16200
    for invalid in (True, 59, 86401):
        call(
            "POST",
            "/runs",
            422,
            json=request | {"evaluation": config | {"timeout_s": invalid}},
        )
    assert "private" not in json.dumps(call("GET", f"/runs/{rid}/strategy-input"))
    call("GET", "/evaluations/" + rid, 404)
    row = api.journal[rid]
    row["payload"]["candidate"] = {"patch_sha256": "fixed"}
    assert call("GET", "/evaluations/" + rid)["total"] == 1
    row["payload"]["bot_eval_pair"] = {
        k: {
            "cases": [
                {
                    "case_id": "101",
                    "passed": v >= 7,
                    "grade": {"score": v, "reason": "quality"},
                }
            ]
        }
        for k, v in (("parent", 4), ("candidate", 8))
    }
    assert call("GET", "/evaluations/" + rid)["paired"]["candidate_mean_score"] == 8
    assert (
        call("GET", "/evaluations/" + rid + "/cases/101")["baseline_grade"]["score"]
        == 4
    )
    from agentclaw.community.core.evolution_runs.control.review import review_evidence
    from agentclaw.community.core.evolution_runs.control.protocols import Rejected

    row["state"] = "completed"
    row["payload"]["bot_eval_pair"].update(publish_id=42, version=1)
    row["payload"].update(
        feedback={"evaluation_id": rid, "sha256": "verified"},
        parent_revision=spec["bot_experience"]["revision_ref"],
        gate={"verdict": "PASS"},
        comparison={
            "comparison_mode": "paired",
            "comparable": True,
            "scheduled": 1,
            "scored": 1,
            "unknown_count": 0,
            "policy_violations": 0,
            "conditions_sha256": spec["conditions_sha256"],
        },
    )
    assert call("GET", f"/runs/{rid}")["review_status"] == "not_ready"
    from agentclaw.community.core.evolution_runs.control.protocols import Actor

    ctx = api.service.context(Actor(api.service.tenant, api.caller.user_id))
    with pytest.raises(Rejected):
        review_evidence(ctx, row, row)
    root = "/bot/evaluation-profiles"
    profile = call("POST", root, 201, json={"evaluation_id": rid})
    assert profile["status"] == "draft"
    assert profile["evaluation"]["benchmark_ref"] == "multi@1"
    assert profile["conditions_sha256"] == spec["conditions_sha256"]
    path_to_profile = root + "/" + profile["profile_id"]
    assert call("GET", path_to_profile) == profile
    assert call("GET", root)["total"] == 1
    call("POST", root, 422, json={"conditions_sha256": spec["conditions_sha256"]})
    direct = request | {"evaluation": {"profile_ref": profile["profile_id"]}}
    call("POST", "/runs", 409, json=direct)

    def change(current, target, status=200):
        return call(
            "POST",
            path_to_profile + ":transition",
            status,
            json={"status": target, "reason": "Reviewed the exact versions"},
            headers={"If-Match": current["etag"]},
        )

    change(profile, "approved", 409)
    active = change(profile, "active")
    change(profile, "active", 412)
    assert call("GET", f"/runs/{rid}")["review_status"] == "not_ready"
    again = call("POST", "/runs", 202, json=direct)["run_id"]
    assert (
        api.journal[again]["payload"]["spec"]["conditions_sha256"]
        == spec["conditions_sha256"]
    )
    original = api.service.cfg
    api.service.cfg = replace(original, publishers=frozenset())
    change(active, "approved", 403)
    api.service.cfg = original
    approved = change(active, "approved")
    assert review_evidence(ctx, row, row)
    pending = call("GET", f"/runs/{rid}")
    assert pending["review_status"] == "pending"
    assert pending["evaluation_profile_status"] == "approved"
    assert pending["evaluation_profile_id"] == profile["profile_id"]
    assert call("GET", f"/runs/{rid2}")["evaluation_profile_status"] == "unregistered"
    assert call("GET", f"/runs/{rid2}")["review_status"] == "not_ready"
    row["payload"]["comparison"]["unknown_count"] = 1
    with pytest.raises(Rejected):
        review_evidence(ctx, row, row)
    row["payload"]["comparison"]["unknown_count"] = 0
    change(approved, "disabled")
    assert call("GET", f"/evaluations/{rid}")["evaluation_profile_status"] == "disabled"
    api.journal[again]["state"] = "failed"
    call("POST", f"/runs/{again}:retry", 409)
    assert call("GET", f"/runs/{rid}")["review_status"] == "not_ready"
    call("POST", "/runs", 409, json=direct)
    call("POST", "/runs", 409, json=request)
    with pytest.raises(Rejected):
        review_evidence(ctx, row, row)
    api.caller.user_id = "other"
    call("GET", path_to_profile, 404)
    call("GET", path + "/multi", 404)
    spec["bot_plan"]["rule"]["pass_score"] = 1
    with pytest.raises(ValueError):
        verified_cases(spec)


def test_bot_append_registered_keywords_pins_retry(api):
    call = api.request
    rid = call(
        "POST",
        "/runs",
        202,
        json={
            "strategy_ref": "examples/goal@1.0.0",
            "target": {"kind": "bot", "bot_id": "target"},
            "execution_mode": "strategy_only",
            "params": {"goal": "clarify"},
        },
    )["run_id"]
    source = api.journal[rid]
    source["state"] = "completed"
    source["payload"]["mount_state"] = {"phase": "completed"}
    source["payload"]["candidate"] = {"patch_sha256": "fixed"}
    cid = call("GET", "/runs/" + rid)["candidate_id"]
    benchmark = {
        "name": "basic",
        "version": "1",
        "cases": [{"case_id": "a", "turns": ["hello"], "keywords": ["world"]}],
    }
    initial = call("POST", "/bot/benchmarks", 201, json=benchmark)
    call(
        "POST",
        "/bot/evaluators",
        201,
        json={"name": "matches", "version": "1", "rule": {"kind": "keywords"}},
    )
    config = {
        "candidate_id": cid,
        "profile_ref": "bot-registered@1.0.0",
        "benchmark_ref": "basic",
        "evaluator_ref": "matches",
        "timeout_s": 7200,
        "case_max_retries": 3,
        "case_timeout_s": 303,
        "empty_answer_max_retries": 0,
        "judge_timeout_s": 77,
        "judge_max_retries": 2,
    }
    eid = call("POST", f"/runs/{rid}/evaluations", 202, json=config)["evaluation_id"]
    ev = api.journal[eid]
    assert ev["payload"]["spec"]["eval_timeout_s"] == 7200
    options = ev["payload"]["spec"]["api"]["bot_policy"]["evaluation"]
    assert options["timeout_s"] == 7200 and options["case_max_retries"] == 3
    call(
        "POST",
        "/bot/benchmarks",
        201,
        json=benchmark | {"version": "2"},
        headers={"If-Match": initial["etag"]},
    )
    ev["state"] = "failed"
    retry = call("POST", f"/evaluations/{eid}:retry", 202)["evaluation_id"]
    assert (
        api.journal[retry]["payload"]["spec"]["api"]["bot_policy"]["evaluation"]
        == options
    )
    assert (
        api.journal[retry]["payload"]["spec"]["bot_plan"]["benchmark_ref"] == "basic@1"
    )
    assert (
        api.journal[retry]["payload"]["spec"]["conditions_sha256"]
        == ev["payload"]["spec"]["conditions_sha256"]
    )


def test_inline_profile_registration_and_changed_inputs(api):
    call = api.request
    root = "/bot/evaluation-profiles"
    config = {
        "profile_ref": "bot-keywords@1.0.0",
        "cases": [{"prompt": "help", "keywords": ["details"]}],
    }
    created = call("POST", root, 201, key="create", json={"evaluation": config})
    assert call("POST", root, 201, key="create", json={"evaluation": config}) == created
    call("POST", root, 409, json={"evaluation": config})
    assert created["status"] == "draft" and created["evaluation"] == config
    changed = config | {"cases": [{"prompt": "help", "keywords": ["new"]}]}
    other = call("POST", root, 201, json={"evaluation": changed})
    assert created["profile_id"] != other["profile_id"]
    call(
        "POST",
        root + "/" + created["profile_id"] + ":transition",
        409,
        json={"status": [], "reason": "invalid"},
        headers={"If-Match": created["etag"]},
    )
    assert call("GET", root + "?status=draft")["total"] == 2


def test_keyword_aliases_keep_distinct_approvals_and_readable_history(api):
    call = api.request
    root = "/bot/evaluation-profiles"
    name = "bot-keywords@1.0.0"
    api.profiles["alias"] = dict(api.profiles[name])
    first = {
        "profile_ref": name,
        "cases": [{"prompt": "help", "keywords": ["details"]}],
    }
    other = first | {"profile_ref": "alias"}

    def submit(config):
        return call(
            "POST",
            "/runs",
            202,
            json={
                "strategy_ref": "examples/goal@1.0.0",
                "execution_mode": "strategy_and_eval",
                "target": {"kind": "bot", "bot_id": "target"},
                "params": {"goal": "ask"},
                "evaluation": config,
            },
        )["run_id"]

    a, b = submit(first), submit(other)
    profile = call("POST", root, 201, json={"evaluation": first})
    assert call("GET", "/runs")["total"] == 2
    assert call("GET", "/runs/" + b)["evaluation_profile_status"] == "unregistered"
    for status in ("active", "approved"):
        profile = call(
            "POST",
            root + "/" + profile["profile_id"] + ":transition",
            json={"status": status, "reason": "test"},
            headers={"If-Match": profile["etag"]},
        )
    assert call("GET", "/runs/" + a)["evaluation_profile_status"] == "approved"
    assert call("GET", "/runs/" + b)["evaluation_profile_status"] == "unregistered"
    submit(other)
    second = call("POST", root, 201, json={"evaluation": other})
    assert profile["conditions_sha256"] == second["conditions_sha256"]
    assert profile["profile_id"] != second["profile_id"]
    call(
        "POST",
        root + "/" + profile["profile_id"] + ":transition",
        json={"status": "disabled", "reason": "test"},
        headers={"If-Match": profile["etag"]},
    )
    submit(other)
    assert call("GET", "/runs/" + b)["evaluation_profile_status"] == "draft"
    assert call("GET", "/runs")["total"] == 4
    from unittest.mock import patch

    from agentclaw.community.core.evolution_runs.control import bot_profiles

    with patch.object(bot_profiles, "lookup", wraps=bot_profiles.lookup) as lookup:
        page = call("GET", "/runs?limit=1&cursor=1&kind=bot")
        assert page["total"] == 4 and page["next_cursor"] == "2"
        assert len(page["items"]) == 1
        assert lookup.call_count == 1
        assert call("GET", "/runs?kind=repo")["total"] == 0
        assert lookup.call_count == 1


def test_legacy_approval_is_scoped_and_corrupt_profile_cannot_authorize(api):
    from agentclaw.community.core.evolution_runs.control import bot_profiles
    from agentclaw.community.core.evolution_runs.control.protocols import (
        Actor,
        Rejected,
    )

    ctx = api.service.context(Actor(api.service.tenant, api.caller.user_id))
    name = "bot-keywords@1.0.0"
    api.profiles["old"] = dict(api.profiles[name])
    config = {
        "profile_ref": name,
        "cases": [{"prompt": "check", "keywords": ["match"]}],
    }
    body = {
        "strategy_ref": "examples/goal@1.0.0",
        "execution_mode": "strategy_and_eval",
        "target": {"kind": "bot", "bot_id": "target"},
        "params": {"goal": "ask"},
        "evaluation": config,
    }
    call = api.request
    rid = call("POST", "/runs", 202, json=body)["run_id"]
    spec = api.journal[rid]["payload"]["spec"]
    sha = spec["conditions_sha256"]
    key = "bot-profiles/bp_" + sha
    record = {
        "profile_id": "bp_" + sha,
        "conditions_sha256": sha,
        "evaluation": config,
        "status": "approved",
    }
    ctx.objects.write(key, record)
    assert bot_profiles.approved(ctx, spec)
    direct = body | {"evaluation": {"profile_ref": record["profile_id"]}}
    call("POST", "/runs", 202, json=direct)
    call("POST", "/bot/evaluation-profiles", 409, json={"evaluation": config})
    ctx.objects.write(key, record | {"status": "disabled"})
    call("POST", "/runs", 409, json=body)
    alias = body | {"evaluation": config | {"profile_ref": "old"}}
    other = call("POST", "/runs", 202, json=alias)["run_id"]
    assert call("GET", "/runs/" + other)["evaluation_profile_status"] == "unregistered"
    assert not bot_profiles.approved(ctx, api.journal[other]["payload"]["spec"])
    ctx.objects.write(key, record | {"evaluation": None})
    assert call("GET", "/runs")["total"] == 3
    call("POST", "/runs", 409, json=body)
    ctx.objects.write(key, record | {"conditions_sha256": "mismatch"})
    assert call("GET", "/runs/" + rid)["evaluation_profile_status"] == "unregistered"
    assert call("GET", "/runs")["total"] == 3
    with pytest.raises(Rejected, match="evaluation_profile_changed"):
        bot_profiles.approved(ctx, spec)
    call("POST", "/runs", 409, json=body)
