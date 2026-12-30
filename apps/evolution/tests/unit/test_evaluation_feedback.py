import asyncio
import hashlib
import json
from unittest.mock import AsyncMock

import pytest

from avernet_evolution.core.evolution_strategy.errors import CapabilityNotGranted
from avernet_evolution.core.evolution_strategy.feedback import (
    CAPABILITY,
    SCHEMA,
    mounted_feedback,
)
from avernet_evolution.core.evolution_strategy.local import (
    StaticRevision,
    build_context,
)


def test_independent_grants_and_optional_feedback():
    parent = StaticRevision("id", "1")
    train = AsyncMock()
    train.add_train_cases.return_value = ["q"]
    ctx = build_context(parent=parent, evaluation=train, granted=["evaluation.train@1"])
    assert asyncio.run(ctx.evaluation.add_train_cases([])) == ["q"]
    with pytest.raises(CapabilityNotGranted):
        asyncio.run(ctx.evaluation.root_causes())
    ctx = build_context(parent=parent, granted=[CAPABILITY])
    assert asyncio.run(ctx.evaluation.summary()) is None
    assert asyncio.run(ctx.evaluation.root_causes()) is None
    assert asyncio.run(ctx.evaluation.list_cases()) == []
    with pytest.raises(CapabilityNotGranted):
        asyncio.run(ctx.evaluation.add_train_cases([]))


def test_one_snapshot_is_read_only(tmp_path):
    root = tmp_path.resolve()
    data = {
        "schema_version": SCHEMA,
        "summary": {"total": 2},
        "root_causes": {"groups": []},
        "cases": [{"case_id": "q1", "outcome": "failed"}, {"case_id": "q2", "outcome": "unscored"}],
        "documents": {"report.md": "example"},
    }
    raw = json.dumps(data).encode()
    sha = hashlib.sha256(raw).hexdigest()
    p = root / "evaluation" / (sha + ".json")
    p.parent.mkdir()
    p.write_bytes(raw)
    record = mounted_feedback(root, sha)
    parent = StaticRevision("id", "1")
    with pytest.raises(CapabilityNotGranted):
        build_context(parent=parent, evaluation_feedback=record)
    ev = build_context(parent=parent, granted=[CAPABILITY], evaluation_feedback=record).evaluation
    record["cases"].clear()
    asyncio.run(ev.root_causes())["groups"].append(0)
    assert asyncio.run(ev.root_causes())["groups"] == []
    assert asyncio.run(ev.list_cases(outcome="unscored")) == [data["cases"][1]]
    with pytest.raises(ValueError):
        asyncio.run(ev.list_cases(outcome="regressed"))
    with pytest.raises(FileNotFoundError):
        asyncio.run(ev.read_document("../report.md"))
    with pytest.raises(KeyError):
        asyncio.run(ev.get_case("missing"))
    p.write_bytes(raw + b" ")
    with pytest.raises(ValueError):
        mounted_feedback(root, sha)
    p.rename(root / "other")
    p.symlink_to(root / "other")
    with pytest.raises(ValueError):
        mounted_feedback(root, sha)
