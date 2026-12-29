import asyncio
import json
from collections import OrderedDict

import pytest
from conftest import frame, prompt

from dspy_player.runtime import Runtime
from scripts.abort_evidence import SlowModel, exercise

SESSION = "g:abcd1234"
OTHER = "g:1234abcd"
EULOGY = "[from:主持人] 你在第 1 轮被投出局了。请说一句遗言，不超过 35 个字。"


def request(method, key=SESSION, **params):
    return {"type": "req", "method": method, "id": "req", "params": {"session_key": key, **params}}


class Recorder:
    def __init__(self):
        self.tasks = []
        self.frames = []
        self.event = asyncio.Event()

    async def send(self, value):
        self.frames.append(value)
        if value["type"] == "event":
            self.event.set()

    async def answer(self, task):
        self.tasks.append(task)
        return "一种比较日常的东西。"

    async def wait(self):
        await asyncio.wait_for(self.event.wait(), 2)
        self.event.clear()
        return self.frames[-1]["payload"]


@pytest.fixture
async def table():
    io = Recorder()
    runtime = Runtime(io, io.send, receipts=OrderedDict())
    try:
        yield runtime, io
    finally:
        await runtime.close()


async def test_duplicate_before_and_after_terminal_ack_only(table):
    runtime, io = table
    await runtime.dispatch(frame())
    await runtime.dispatch(frame())
    result = await io.wait()
    assert result["state"] == "final" and result["sessionId"] == SESSION
    assert (
        result["ts"] > 0 and result["runId"] == "r1" and result["seq"] == io.frames[2]["seq"] == 1
    )
    assert set(result) == {"state", "ts", "runId", "sessionId", "seq", "stopReason", "content"}
    await runtime.dispatch(frame())
    assert [f["type"] for f in io.frames] == ["res", "res", "event", "res"]
    assert io.frames[0] == io.frames[1] == io.frames[-1]
    assert len(io.tasks) == 1
    await runtime.dispatch(frame(text=prompt(word="篡改")))
    assert io.frames[-1]["error"]["code"] == "invalid_request"
    await runtime.dispatch(frame(session=OTHER))
    assert not io.frames[-1]["ok"]
    await runtime.dispatch(request("chat.abort", run_id="r1"))
    assert io.frames[-1]["payload"] == {"aborted": True, "aborted_run_ids": []}


async def test_ack_finishes_before_execution_and_no_run_if_ack_fails():
    io = Recorder()
    blocked = asyncio.Event()
    release = asyncio.Event()

    async def fail_send(value):
        blocked.set()
        await release.wait()
        raise ConnectionError

    runtime = Runtime(io, fail_send, receipts=OrderedDict())
    ack = asyncio.create_task(runtime.dispatch(frame()))
    await blocked.wait()
    await asyncio.sleep(0)
    assert not io.tasks
    release.set()
    with pytest.raises(ConnectionError):
        await ack
    assert not io.tasks and not runtime.active
    await runtime.close()


@pytest.mark.parametrize("method", ["chat.send", "chat.inject"])
@pytest.mark.parametrize("bad", ["", " ", None, 1, OTHER])
async def test_requires_canonical_session(table, method, bad):
    runtime, io = table
    await runtime.dispatch(request(method, bcs_session_id=bad, message={"content": prompt()}))
    assert io.frames[-1]["error"]["code"] == "invalid_request" and not io.tasks


async def test_no_history_or_observation_leaks(table):
    runtime, io = table
    await runtime.dispatch(
        request("chat.inject", bcs_session_id=SESSION, message={"content": prompt()})
    )
    assert io.frames[-1]["payload"] == {} and not runtime.tables
    await runtime.dispatch(frame(text=EULOGY))
    assert not io.frames[-1]["ok"]
    await runtime.dispatch(frame())
    await io.wait()
    await runtime.dispatch(request("chat.history", limit=1))
    assert io.frames[-1]["payload"] == {
        "session_key": SESSION,
        "session_id": SESSION,
        "messages": [],
    }
    await runtime.dispatch(request("chat.history", limit=-1))
    assert not io.frames[-1]["ok"]
    await runtime.dispatch(request("tools.invoke"))
    assert io.frames[-1]["error"]["code"] == "unknown_method"
    before = len(io.frames)
    await runtime.dispatch({"type": "event", "event": "chat"})
    assert len(io.frames) == before and len(io.tasks) == 1
    assert "折叠伞" not in json.dumps(io.frames, ensure_ascii=False)


async def test_private_card_only_in_current_game_and_not_after_close(table):
    runtime, io = table
    await runtime.dispatch(frame())
    await io.wait()
    await runtime.dispatch(frame("cross", OTHER, EULOGY))
    assert not io.frames[-1]["ok"]
    await runtime.dispatch(frame("changed", text=prompt(word="别的词")))
    assert not io.frames[-1]["ok"]
    await runtime.dispatch(frame("eulogy", text=EULOGY))
    await io.wait()
    assert io.tasks[-1].card == io.tasks[0].card and io.tasks[-1].limit == 35
    await runtime.dispatch(frame("new", OTHER, prompt(word="苹果")))
    await io.wait()
    assert runtime.tables[OTHER].card.word == "苹果"
    assert runtime.tables[SESSION].card.word == "折叠伞"
    # A sibling session in the same group must not retire or leak into an active session.
    await runtime.dispatch(frame("stale", SESSION, prompt()))
    assert not io.frames[-1]["ok"]
    await runtime.close()
    assert not runtime.tables and not runtime.active
    fresh = Runtime(io, io.send, receipts=runtime.receipts)
    await fresh.dispatch(frame("reconnected", OTHER, EULOGY))
    assert not io.frames[-1]["ok"]
    await fresh.dispatch(frame("new", OTHER, prompt(word="苹果")))
    assert io.frames[-1]["ok"] and not fresh.active and not fresh.tables


async def test_concurrent_sessions_in_same_group_do_not_retire_each_other(table):
    runtime, io = table
    # Session A starts round 1, then sibling Session B in the same group runs round 1;
    # Session A retry (same round, new delivery id) must still be accepted without rejection.
    await runtime.dispatch(frame("a-attempt1", SESSION, prompt(word="折叠伞", number=1)))
    await io.wait()
    await runtime.dispatch(frame("b-round1", OTHER, prompt(word="苹果", number=1)))
    await io.wait()
    await runtime.dispatch(frame("a-attempt2", SESSION, prompt(word="折叠伞", number=1)))
    result = await io.wait()
    assert result["state"] == "final" and result["sessionId"] == SESSION
    assert runtime.tables[SESSION].card.word == "折叠伞"
    assert runtime.tables[OTHER].card.word == "苹果"


async def test_old_round_and_out_of_order_delivery_are_rejected(table):
    runtime, io = table
    await runtime.dispatch(frame("newer", text=prompt("vote_2", number=2)))
    await io.wait()
    for index, stale in enumerate([prompt(number=2), prompt("vote_2", number=1), prompt()]):
        await runtime.dispatch(frame(f"old{index}", text=stale))
        assert not io.frames[-1]["ok"]
    await runtime.dispatch(frame("pk", text=prompt(number=2, pk=True)))
    await io.wait()
    assert io.tasks[-1].pk and len(io.tasks) == 2


async def test_abort_matches_one_run_in_one_session():
    io = Recorder()
    slow = SlowModel(False)
    runtime = Runtime(slow, io.send, receipts=OrderedDict())
    await runtime.dispatch(frame("first"))
    await slow.started.wait()
    await runtime.dispatch(frame("second"))
    await runtime.dispatch(request("chat.abort", OTHER, run_id="first"))
    assert io.frames[-1]["error"]["code"] == "invalid_request" and not slow.cancel_seen.is_set()
    await runtime.dispatch(request("chat.abort", run_id="unknown"))
    assert io.frames[-1]["error"]["code"] == "not_found"
    await runtime.dispatch(request("chat.abort", run_id="first"))
    assert io.frames[-1]["payload"]["aborted_run_ids"] == ["first"]
    assert set(runtime.active) == {"second"}
    io.event.clear()
    slow.release.set()
    assert (await io.wait())["runId"] == "second"
    assert [f["payload"]["state"] for f in io.frames if f["type"] == "event"] == [
        "aborted",
        "final",
    ]
    await runtime.close()


@pytest.mark.parametrize("fail_late", [True, False])
async def test_real_loopback_abort_suppresses_provider_result(fail_late):
    assert (await exercise(fail_late))["late_events"] == 0


@pytest.mark.parametrize("cause", ["timeout", "disconnect", "new_phase", "abort"])
async def test_stubborn_model_loses_publication_rights(cause):
    io = Recorder()
    model = SlowModel(True)
    runtime = Runtime(model, io.send, receipts=OrderedDict())
    await runtime.dispatch(frame(timeout_ms=50 if cause == "timeout" else 5000))
    await model.started.wait()
    if cause == "timeout":
        assert (await io.wait())["errorCode"] == "TIMEOUT"
    elif cause == "disconnect":
        await runtime.close()
    elif cause == "abort":
        await runtime.dispatch(request("chat.abort", run_id="r1"))
        assert io.frames[-2]["payload"]["state"] == "aborted"
    else:
        await runtime.dispatch(frame("r2", SESSION, prompt(number=2)))
        assert io.frames[-2]["payload"]["state"] == "aborted"
    await asyncio.wait_for(model.cancel_seen.wait(), 1)
    await runtime.close()
    before = len(io.frames)
    model.release.set()
    await asyncio.wait_for(model.finished.wait(), 1)
    await asyncio.sleep(0)
    assert len(io.frames) == before
    assert not runtime.tables and not runtime.active


async def test_error_does_not_echo_model_exception(table):
    runtime, io = table

    async def fail(task):
        raise RuntimeError(task.card.word)

    io.answer = fail
    await runtime.dispatch(frame())
    assert (await io.wait())["state"] == "error"
    assert "折叠伞" not in json.dumps(io.frames, ensure_ascii=False) and len(io.frames) == 2


async def test_stock_direct_task_null_deadline_and_delivery_key(table):
    runtime, io = table
    await runtime.dispatch(frame())
    await io.wait()
    await runtime.dispatch(
        frame("direct", text=EULOGY, timeout_ms=None, idempotency_key=None, bcs_group_id=SESSION)
    )
    assert (await io.wait())["runId"] == "direct"
    assert io.tasks[-1].kind == "eulogy"


async def test_idempotent_redelivery_with_different_request_id(table):
    runtime, io = table
    await runtime.dispatch(frame("first", idempotency_key="first"))
    await io.wait()
    await runtime.dispatch(frame("redelivery", idempotency_key="first"))
    assert io.frames[-1] == {
        "type": "res",
        "id": "redelivery",
        "ok": True,
        "payload": {"run_id": "first"},
    }
    assert len(io.tasks) == 1


async def test_failed_terminal_write_is_not_retried_as_error():
    io = Recorder()

    async def broken(frame):
        await io.send(frame)
        if frame["type"] == "event":
            raise ConnectionError

    runtime = Runtime(io, broken, receipts=OrderedDict())
    await runtime.dispatch(frame())
    await asyncio.wait_for(runtime.failed.wait(), 2)
    assert len(io.frames) == 2 and not runtime.active
    assert io.frames[-1]["payload"]["state"] == "final"
    await runtime.close()


@pytest.mark.parametrize("bad", [-1, 0, False, "80", 1.5])
async def test_invalid_deadline_makes_no_model_call(table, bad):
    runtime, io = table
    await runtime.dispatch(frame(timeout_ms=bad))
    assert not io.frames[-1]["ok"] and not io.tasks
