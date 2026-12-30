"""Bot execution controls must be bounded, frozen and independent of evidence."""

from dataclasses import replace

import pytest
from agentclaw.community.core.evolution_runs.control import bot_run_policy
from agentclaw.community.core.evolution_runs.control.protocols import Rejected

from .test_experience_dataset import published_profile
from .test_mounted_http import api as api


def owner(api):
    profile, _ = published_profile(api)
    pid = profile["profile_id"]
    api.service.cfg = replace(
        api.policy,
        dynamic_bot_targets=True,
        shared_bot_profiles={pid: "user"},
        self_service_bot_profile=pid,
        strategy_identity="",
        bot_targets={},
        bot_run_defaults={
            "budget": {"strategy_idle_timeout_s": 55},
            "evaluation": {"judge_max_retries": 2},
        },
    )
    api.caller.user_id = api.bots.resolve.return_value.owner_id = "newcomer"
    return {
        "target": {"kind": "bot", "bot_id": "mine"},
        "evaluation": {"profile_ref": pid},
    }


def test_owner_policy_frozen_and_retry_cannot_repeat_delivery(api):
    body = owner(api)
    body["budget"] = {"max_strategy_wakeups": 3, "output_retry_count": 2}
    body["evaluation"].update(
        timeout_s=1800,
        case_timeout_s=100,
        judge_timeout_s=60,
        empty_answer_max_retries=0,
    )
    body["delivery"] = {"auto_apply_best_to_draft": True, "min_judge_gain": 0.75}
    body["early_stop"] = {"consecutive_no_change": 3, "stop_on_all_passed": False}
    rid = api.request("POST", "/runs", 202, json=body)["run_id"]
    spec = api.journal[rid]["payload"]["spec"]
    policy = spec["api"]["bot_policy"]
    assert policy["budget"]["strategy_idle_timeout_s"] == 55
    assert policy["budget"]["max_strategy_wakeups"] == 3
    assert policy["evaluation"]["judge_max_retries"] == 2
    assert policy["evaluation"]["empty_answer_max_retries"] == 0
    assert policy["delivery"]["auto_apply_best_to_draft"]
    assert spec["eval_timeout_s"] == 1800
    assert spec["params"]["max_agent_calls"] == 3
    assert "case_timeout_s" not in spec["api"]["request"]["evaluation"]
    api.service.cfg = replace(api.service.cfg, bot_run_defaults={})
    api.request("POST", f"/runs/{rid}:cancel", 202)
    other = api.request("POST", f"/runs/{rid}:retry", 202)["run_id"]
    frozen = api.journal[other]["payload"]["spec"]["api"]["bot_policy"]
    assert (
        frozen["budget"] == policy["budget"]
        and frozen["evaluation"] == policy["evaluation"]
    )
    assert not frozen["delivery"]["auto_apply_best_to_draft"]
    assert frozen["delivery"]["min_judge_gain"] == 0.75
    assert frozen["early_stop"] == policy["early_stop"] == body["early_stop"]


@pytest.mark.parametrize(
    "group,key,value",
    [
        ("budget", "max_strategy_wakeups", True),
        ("budget", "max_strategy_wakeups", 4),
        ("budget", "strategy_idle_timeout_s", 0),
        ("budget", "output_retry_count", -1),
        ("budget", "heartbeat", 2),
        ("evaluation", "case_max_retries", True),
        ("evaluation", "judge_max_retries", 4),
        ("evaluation", "judge_timeout_s", 0),
        ("evaluation", "empty_answer_max_retries", 1.0),
        ("evaluation", "case_timeout_s", 3601),
        ("delivery", "auto_apply_best_to_draft", 1),
        ("delivery", "auto_publish", True),
        ("early_stop", "consecutive_no_change", 0),
        ("early_stop", "consecutive_no_change", True),
        ("early_stop", "consecutive_no_change", 11),
        ("early_stop", "stop_on_all_passed", 1),
        ("early_stop", "ignore_failures", True),
        ("delivery", "min_passed_gain", 0),
        ("delivery", "min_passed_gain", 10001),
        ("delivery", "min_passed_gain", True),
        ("delivery", "min_judge_gain", 0),
        ("delivery", "min_judge_gain", True),
        ("delivery", "min_judge_gain", 9.1),
    ],
)
def test_bounds(api, group, key, value):
    body = owner(api)
    body.setdefault(group, {})[key] = value
    api.request("POST", "/runs", 422, json=body)


def test_registered_defaults_cannot_authorize_writes(api):
    cfg = replace(
        api.policy,
        bot_run_defaults={
            "budget": {"strategy_idle_timeout_s": 60, "max_strategy_wakeups": 2}
        },
    )
    info = {
        "run_defaults": {"budget": {"max_strategy_wakeups": 3, "output_retry_count": 2}}
    }
    got = bot_run_policy.resolve(cfg, info, {"budget": {"output_retry_count": 0}})
    assert got["budget"]["max_strategy_wakeups"] == 3
    assert got["budget"]["output_retry_count"] == 0
    assert got["early_stop"] == {"consecutive_no_change": 2, "stop_on_all_passed": True}
    assert got["delivery"]["min_judge_gain"] == 0.5
    assert got["budget"]["strategy_idle_timeout_s"] == 60
    with pytest.raises(Rejected):
        bot_run_policy.validate_defaults(
            cfg, {"delivery": {"auto_apply_best_to_draft": True}}
        )
    info = {
        "release_id": "r",
        "params_schema": {"properties": {"style": {}, "agent_backend": {}}},
    }
    assert bot_run_policy.strategy_args(info, {"style": "short"}, got["budget"]) == {
        "style": "short"
    }
    with pytest.raises(Rejected):
        bot_run_policy.strategy_args(info, {"agent_backend": "local"}, got["budget"])


def test_registration_and_submission_merge_only_bot_controls(api):
    call = api.request
    body = {
        "type": "prompt",
        "name": "mine/assistant",
        "version": "1.0.0",
        "template": "bot-prompt-v1",
        "prompt": "Keep responses concise.",
        "run_defaults": {
            "budget": {"max_strategy_wakeups": 2, "output_retry_count": 2},
            "evaluation": {"case_max_retries": 0},
        },
    }
    call(
        "POST",
        "/strategies",
        422,
        json=body | {"run_defaults": {"delivery": {"auto_apply_best_to_draft": True}}},
    )
    release = call("POST", "/strategies", 201, json=body)
    request = {
        "strategy_ref": release["strategy_ref"],
        "execution_mode": "strategy_and_eval",
        "target": {"kind": "bot", "bot_id": "target"},
        "budget": {"max_strategy_wakeups": 0},
        "evaluation": {
            "profile_ref": "bot-keywords@1.0.0",
            "cases": [{"prompt": "hi", "keywords": ["ok"]}],
        },
    }
    rid = call("POST", "/runs", 202, json=request)["run_id"]
    policy = call("GET", f"/runs/{rid}/strategy-input")["bot_policy"]
    assert policy["budget"]["max_strategy_wakeups"] == 0
    assert policy["budget"]["output_retry_count"] == 2
    assert policy["evaluation"]["case_max_retries"] == 0
    assert not policy["delivery"]["auto_apply_best_to_draft"]


def test_legacy_genome_refs_are_not_input_bindings(api):
    rid = api.request("POST", "/runs", 202, json=owner(api))["run_id"]
    spec = api.journal[rid]["payload"]["spec"]
    assert spec["api"]["inputs"] == []
    api.request("POST", f"/runs/{rid}:cancel", 202)
    spec["api"]["inputs"] = {"active": "legacy"}
    retry = api.request("POST", f"/runs/{rid}:retry", 202)["run_id"]
    assert api.journal[retry]["payload"]["spec"]["api"]["inputs"] == []
    spec["api"]["request"]["inputs"] = [{"alias": "lost", "input_id": "unavailable"}]
    api.request("POST", f"/runs/{rid}:retry", 409)
