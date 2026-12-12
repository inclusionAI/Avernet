"""Real plugin/SPI and host relay with synthetic questions, no platform or model credentials."""

import asyncio
import hashlib
import json
import time
from pathlib import Path

import httpx
import pytest

from avernet_evolution.plugins.arca_agent import Arca
from avernet_evolution.plugins.meeting_probe import continuation, job_for, verify
from avernet_evolution.plugins.model_relay import ModelRelay
from avernet_evolution.plugins.offline_step import execute
from avernet_evolution.plugins.verifiers.ifeval import dataset
from avernet_evolution.smoke_profiles import CASES, IFEVAL_KEYS

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


@pytest.fixture
def manifests(monkeypatch, tmp_path):
    strategy = EXAMPLES / "image-strategies/meeting-llm"
    evaluator = EXAMPLES / "image-evaluators/meeting-ifeval"
    for directory, kind in ((strategy, "strategy"), (evaluator, "evaluator")):
        monkeypatch.syspath_prepend(str(directory))
        monkeypatch.setenv("EVOLUTION_" + kind.upper() + "_MANIFEST", str(directory / (kind + ".json")))
    import meeting_ifeval

    # Runtime must verify the entire file even for one case. CI exercises the official pinned digest.
    data = b"\n".join(
        json.dumps(
            {
                "key": key,
                "prompt": "question " + str(key),
                "instruction_id_list": ["punctuation:no_comma" if i % 2 == 0 else "startend:quotation"],
            }
        ).encode()
        for i, key in enumerate(IFEVAL_KEYS)
    )
    (tmp_path / "input_data.jsonl").write_bytes(data)
    monkeypatch.setattr(meeting_ifeval, "__file__", str(tmp_path / "meeting_ifeval.py"))
    monkeypatch.setattr(dataset, "SHA256", hashlib.sha256(data).hexdigest())
    return tmp_path


@pytest.mark.parametrize("stage", ["strategy", "parent", "candidate"])
def test_host_runs_real_image_twice_with_one_credential_free_continuation(manifests, monkeypatch, stage):
    job = job_for(stage)
    calls, terminal_inputs, destroyed = [], [], []
    image = "registry.test/plugin@sha256:" + "1" * 64

    def model(request):
        assert request.url == "https://model.test/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer model-only"
        params = json.loads(request.content)
        assert params["model"] == "fixed" and params["max_tokens"] <= 512
        assert params.get("seed") == (None if stage == "strategy" else 1)
        assert any(job["text"] in m["content"] for m in params["messages"])
        calls.append(request)
        answer = {
            "parent": "bad, format",
            "candidate": '"good"',
            "strategy": "输入：周五交接。输出：负责人未提供。",
        }[stage]
        return httpx.Response(
            200,
            json={
                "model": "fixed",
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": answer}}],
            },
        )

    def terminal(sid, raw, deadline):
        assert b"model-only" not in raw
        terminal_inputs.append(json.loads(raw))
        return asyncio.run(execute(terminal_inputs[-1]))

    with httpx.Client(
        base_url="https://model.test",
        headers={"Authorization": "Bearer model-only"},
        transport=httpx.MockTransport(model),
    ) as client:
        arca = Arca(None, "test", "tpl", 1, ModelRelay(client, "fixed", 0.02))
        monkeypatch.setattr(arca, "request", lambda *args, **kw: {"sandbox_id": "test-sid"})
        monkeypatch.setattr(
            arca, "info", lambda *args: {"status": "RUNNING", "template_id": "tpl", "image": image}
        )
        monkeypatch.setattr(arca, "destroy", lambda sid, owner: destroyed.append(sid))
        monkeypatch.setattr(arca, "terminal", terminal)
        claim = {
            "job": job,
            "image": image,
            "model": "fixed",
            "max_usd": 0.34,
            "deadline": time.time() + 120,
            "run": job["run_id"],
        }
        for bad in ({"max_usd": 0.33}, {"model": "other"}):
            with pytest.raises(ValueError, match="not admitted"):
                arca.execute(claim | bad)
        assert not terminal_inputs
        result = arca.execute(claim)
        assert len(calls) == 1 and len(terminal_inputs) == 2 and destroyed == ["test-sid"]
        verify(job, result["result"])
        changed = terminal_inputs[-1] | {"text": "different input"}
        with pytest.raises(ValueError, match="does not match"):
            asyncio.run(execute(changed))


def test_all_cases_graded_fail_closed(manifests):
    for i, case in enumerate(CASES):
        job = job_for("parent")
        job["evaluation"]["case_id"] = case
        resumed = continuation(job, asyncio.run(execute(job)))
        for answer, expected in [("hello, world", 0), ('"hello"', 1), ("hello", int(i % 2 == 0))]:
            resumed["model_reply"]["text"] = answer
            assert asyncio.run(execute(resumed))["score"] == expected
    (manifests / "input_data.jsonl").write_text("changed")
    with pytest.raises(ValueError, match="digest"):
        asyncio.run(execute(job))
    job = job_for("strategy")
    assert asyncio.run(execute(job | {"text": job["text"] + "\n## 会议交接示例\n"})) == {"patch": None}


@pytest.mark.parametrize("fault", ["second-turn", "truncated", "wrong-model", "empty-text"])
def test_host_refuses_invalid_turn_and_destroys(manifests, monkeypatch, fault):
    job = job_for("parent")
    req = asyncio.run(execute(job))
    image = "registry.test/plugin@sha256:" + "2" * 64
    calls, destroyed = [], []

    def serve(r):
        calls.append(r)
        return httpx.Response(
            200,
            json={
                "model": "other" if fault == "wrong-model" else "fixed",
                "choices": [
                    {
                        "finish_reason": "length" if fault == "truncated" else "stop",
                        "message": {"role": "assistant", "content": "" if fault == "empty-text" else "text"},
                    }
                ],
            },
        )

    with httpx.Client(base_url="https://model.test", transport=httpx.MockTransport(serve)) as client:
        arca = Arca(None, "tenant", "tpl", 1, ModelRelay(client, "fixed", 0.02))
        monkeypatch.setattr(arca, "request", lambda *a, **kw: {"sandbox_id": "test"})
        monkeypatch.setattr(
            arca, "info", lambda *a: {"status": "RUNNING", "template_id": "tpl", "image": image}
        )
        monkeypatch.setattr(arca, "destroy", lambda sid, owner: destroyed.append(sid))
        monkeypatch.setattr(arca, "terminal", lambda *a: req)
        with pytest.raises(ValueError):
            arca.execute(
                {
                    "job": job,
                    "model": "fixed",
                    "max_usd": 1,
                    "deadline": time.time() + 60,
                    "image": image,
                    "run": job["run_id"],
                }
            )
        assert len(calls) == 1 and destroyed == ["test"]
