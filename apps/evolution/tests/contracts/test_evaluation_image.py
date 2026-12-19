"""Run an author plugin in a separate Python process, not a claimed sandbox."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from avernet_evolution.evaluation_release import EvaluationImageManifest, descriptor, validated_descriptor

EXAMPLE = Path(__file__).resolve().parents[2] / "examples/image-evaluators/persona-heading"


def test_descriptor_is_pinned_and_does_not_load_author_code():
    manifest = EvaluationImageManifest.model_validate_json((EXAMPLE / "evaluator.json").read_bytes())
    with pytest.raises(ValueError):
        descriptor(manifest, "registry.test/evaluators/persona-heading:latest", "b" * 40)
    record = descriptor(manifest, "registry.test/evaluators/persona-heading@sha256:" + "c" * 64, "b" * 40)
    assert validated_descriptor(record) == record
    for patch in ({"kind": "strategy"}, {"entrypoint": "a:bad()"}, {"sdk": True}, {"verdict": "accept"}):
        with pytest.raises(ValueError):
            validated_descriptor(record | patch)


def test_single_case_scores_only_the_supplied_revision(tmp_path):
    env = os.environ | {
        "PYTHONPATH": str(EXAMPLE),
        "EVOLUTION_EVALUATOR_MANIFEST": str(EXAMPLE / "evaluator.json"),
    }
    job = {
        "assignment_id": "f" * 32,
        "evaluator": "examples/persona-heading@1.0.0",
        "bot": {
            "entity_id": "e",
            "bot_id": "b",
            "owner_id": "o",
            "engine_type": "local",
            "bot_type": "personal",
        },
        "revision_id": "sha256:" + "a" * 64,
        "case_id": "persona-heading",
        "seed": 1,
    }

    def run(payload):
        return subprocess.run(
            [sys.executable, "-m", "avernet_evolution.plugins.evaluation_worker"],
            cwd=tmp_path,
            env=env,
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )

    (tmp_path / "persona").mkdir()
    for content, score, digest in [("plain text", 0.0, "a"), ("# Heading", 1.0, "b")]:
        (tmp_path / "persona/SOUL.md").write_text(content)
        job["revision_id"] = "sha256:" + digest * 64
        result = run(job)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == {k: v for k, v in job.items() if k != "bot"} | {"score": score}
    for patch in ({"evaluator": "examples/unknown@1.0.0"}, {"case_id": "other"}, {"verdict": "accept"}):
        result = run(job | patch)
        assert result.returncode != 0 and not result.stdout
