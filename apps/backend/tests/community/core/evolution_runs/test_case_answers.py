"""Exercise the shared conversation archive independently of a live device."""

import json
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from agentclaw.community.core.evolution_runs.control.bot_evidence import store_conversations


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["mismatch", "missing", "readback", "timeout"])
async def test_archive_failure_and_missing_answers(failure):
    files = {}
    store = NS(write_bytes=files.__setitem__, read_bytes=files.get)
    case = NS(case_id="0", turns=("hello",))
    outcome = NS(case_id="0", error=None, transcript=[{"role": "assistant", "content": "ok"}])
    if failure == "mismatch":
        case.case_id = "different"
    if failure == "missing":
        outcome.transcript = []
    if failure == "readback":
        store.read_bytes = Mock(return_value=None)
    if failure == "timeout":
        outcome.error = "timeout"
        outcome.transcript = []
        index = await store_conversations(store, "run", [case], [outcome], [outcome])
        record = json.loads(files[f"rsi/runs/run/eval/conversations/{index['0']}.json"])
        assert record["baseline"] == record["candidate"] == []
        assert record["prompts"] == ["hello"]
        return
    with pytest.raises(ValueError):
        await store_conversations(store, "run", [case], [outcome], [outcome])
