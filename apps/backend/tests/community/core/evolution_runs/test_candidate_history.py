"""Bot history is host-selected evidence, never a choice of parent revision."""

import json
from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from agentclaw.community.core.evolution_runs.control.candidate_history import options
from agentclaw.community.core.evolution_runs.control.experience_dataset import (
    stage_experience,
)
from agentclaw.community.core.evolution_runs.control.objects import encode, digest
from agentclaw.community.core.evolution_runs.control.protocols import Rejected
from agentclaw.community.core.evolution_runs.control.registry import MountedRegistry
from agentclaw.community.core.evolution_runs.control.submissions import candidate_id
from agentclaw.community.core.evolution_runs.experience_exporter import (
    BotExperienceSnapshotSpec,
)

from .test_mounted_http import api as api

REQUEST = {
    "strategy_ref": "examples/goal@1.0.0",
    "execution_mode": "strategy_and_eval",
    "target": {"kind": "bot", "bot_id": "target"},
    "params": {"goal": "new goal", "include_candidates": True},
    "evaluation": {
        "profile_ref": "bot-keywords@1.0.0",
        "cases": [{"prompt": "help", "keywords": ["hidden"]}],
    },
}
MANIFEST = "rsi/plugins/strategy/examples/goal/1.0.0/" + "b" * 64 + "/strategy.json"


def start(api, config=None, status=202):
    body = deepcopy(REQUEST)
    if config is not None:
        body["params"]["candidate_history"] = config
    response = api.request("POST", "/runs", status, json=body)
    if status == 202:
        return api.journal[response["run_id"]]


def prior(api, name, passed):
    request = deepcopy(REQUEST)
    request["params"] = {"goal": "old task 13812345678"}
    rid = api.request("POST", "/runs", 202, json=request)["run_id"]
    row = api.journal[rid]
    row["state"] = "completed"
    p = row["payload"]
    s = p["spec"]
    assert "candidate_history" not in s["api"] and "experience_version" not in s["api"]
    base = "sha256:" + "a" * 64
    s["bot_experience"]["revision_ref"] = base
    raw = encode(
        dict(
            patch_schema=1,
            base=base,
            ops=[
                dict(
                    op="file.edit",
                    target="persona/SOUL.md",
                    edits=[
                        dict(kind="diff", diff="@@ -1 +1 @@\n-before\n+" + name + "\n")
                    ],
                )
            ],
            rationale="hidden reasoning",
            evidence=["episode:1"],
        )
    )
    api.storage[f"rsi/runs/{rid}/output/candidate/genome_patch.json"] = raw
    p.update(
        parent_revision=base,
        candidate_revision="sha256:" + digest(raw),
        candidate={"patch_sha256": "sha256:" + digest(raw)},
        gate={"verdict": "PASS" if passed else "FAIL"},
        feedback={"evaluation_id": rid, "sha256": "1" * 64},
        comparison=dict(
            comparable=True,
            conditions_sha256=s["conditions_sha256"],
            scheduled=1,
            scored=1,
            unknown_count=0,
            policy_violations=0,
        ),
        bot_eval_pair={
            "candidate": {"cases": [dict(passed=passed, transcript="hidden")]}
        },
    )
    return row


def test_owner_input_frozen_once_across_three_rounds(api, tmp_path):
    api.storage[MANIFEST] = encode({"needs": {"experience.candidates@1": {}}})
    bad = prior(api, "weaker", False)
    good = prior(api, "winning", True)
    other = prior(api, "excluded", True)
    other["payload"]["spec"]["bot_experience"]["bot_id"] = "different"
    row = start(api)
    spec = row["payload"]["spec"]
    assert spec["bot_experience"]["revision_ref"] == "parent"
    assert "winning" not in json.dumps(row)
    store = MountedRegistry(api.storage, "local", frozenset({"goal"}))
    exporter = Mock()
    previous = None
    for i in range(1, 4):
        rid = row["id"] if i == 1 else f"round{i}"
        exp = BotExperienceSnapshotSpec(**spec["bot_experience"])
        payload = dict(spec=spec, round_index=i, loop_root_run_id=row["id"])
        folder = tmp_path / rid
        stage_experience(
            store, exporter, NS(bot_experience=exp, run_id=rid), payload, folder
        )
        directory = folder / "experience"
        raw = (directory / "candidates.jsonl").read_text()
        records = [json.loads(line) for line in raw.splitlines()]
        assert [r["candidate_id"] for r in records] == [
            candidate_id(good),
            candidate_id(bad),
        ]
        assert records[0]["passed"] == 1 and records[1]["failed_cases"] == [1]
        assert "winning" in raw and "hidden" not in raw and "13812345678" not in raw
        assert json.loads((directory / "manifest.json").read_text())["counts"] == {
            "candidates": 2
        }
        assert not (directory / "sessions.jsonl").exists()
        assert not (directory / "feedback.jsonl").exists()
        if i == 1:
            for key in list(api.storage):
                if "/candidate-history/" in key or key.endswith("/genome_patch.json"):
                    del api.storage[key]
        else:
            assert raw == previous
        previous = raw


def test_explicit_and_changed_evidence(api):
    api.storage[MANIFEST] = encode({"needs": {"experience.candidates@1": {}}})
    earlier = prior(api, "approved", True)
    config = {"selection": "explicit", "candidate_ids": [candidate_id(earlier)]}
    start(api, config)
    api.storage[f"rsi/runs/{earlier['id']}/output/candidate/genome_patch.json"] = (
        b"corrupt"
    )
    start(api, config, status=409)
    earlier["payload"]["spec"]["api"]["tenant"] = "other"
    start(api, config, status=404)


@pytest.mark.parametrize(
    "params",
    [
        {"include_candidates": 1},
        {"candidate_history": {}},
        {"include_candidates": True, "candidate_history": {"limit": True}},
        {"include_candidates": True, "candidate_history": {"days": 91}},
        {"include_candidates": True, "candidate_history": {"selection": "explicit"}},
        {
            "include_candidates": True,
            "candidate_history": {"candidate_ids": ["cand_" + "1" * 32]},
        },
    ],
)
def test_invalid_options(params):
    with pytest.raises(Rejected):
        options(params)


def test_disabled_or_unsupported_history(api):
    assert options({}) is None
    start(api, status=422)
    api.storage[MANIFEST] = encode({"needs": {"experience.candidates@1": {}}})
    api.bots.resolve.return_value.owner_id = "someone-else"
    start(api, status=403)
