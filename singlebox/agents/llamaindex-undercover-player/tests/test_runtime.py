"""BCN V3 runtime contract tests: abort, late suppression, isolation, idempotency."""

from __future__ import annotations

import asyncio

from conftest import bcs_wrap, node_prompt

from llamaindex_player.domain import PlayerAnswer, PlayerTask
from llamaindex_player.envelope import PrivateSeat
from llamaindex_player.runtime import Runtime


class FakePlayer:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[PlayerTask] = []

    async def answer(self, task: PlayerTask) -> PlayerAnswer:
        self.calls.append(task)
        return await self.handler(task)


async def test_abort_cancels_inflight_and_suppresses_late_final():
    sent: list[dict] = []
    started = asyncio.Event()
    gate = asyncio.Event()

    async def slow(task: PlayerTask) -> PlayerAnswer:
        started.set()
        try:
            await gate.wait()
        except asyncio.CancelledError:
            raise
        return PlayerAnswer("迟到发言", 1, 10, 5)

    runtime = Runtime(
        FakePlayer(slow), lambda f: _append(sent, f), private_seats={}, player_timeout=10
    )
    await runtime.dispatch(
        {
            "type": "req",
            "id": "req-1",
            "method": "chat.send",
            "params": {
                "bcs_session_id": "g:s1",
                "session_key": "g:s1",
                "message": {
                    "content": bcs_wrap(
                        node_prompt("speak_2", "你是2号，词是【雨伞】。不超过25字。")
                    )
                },
            },
        }
    )
    await started.wait()
    await runtime.dispatch(
        {
            "type": "req",
            "id": "abort-1",
            "method": "chat.abort",
            "params": {"session_key": "g:s1", "run_id": "req-1"},
        }
    )
    # Attempt to emit a late final result — must be ignored.
    emitted = await runtime.emit("req-1", "final", content="迟到发言")
    assert emitted is False
    events = [f for f in sent if f.get("type") == "event"]
    assert len(events) == 1
    assert events[0]["payload"]["state"] == "aborted"
    assert events[0]["payload"]["runId"] == "req-1"
    abort_res = [f for f in sent if f.get("id") == "abort-1"][0]
    assert abort_res["ok"] is True
    assert abort_res["payload"]["aborted_run_ids"] == ["req-1"]


async def test_timeout_suppressed_by_player_cannot_emit_late_final():
    sent: list[dict] = []
    started = asyncio.Event()

    async def stubborn(task: PlayerTask) -> PlayerAnswer:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # Model call ignores cancellation and returns a late answer after the deadline.
            await asyncio.sleep(0.05)
        return PlayerAnswer("迟到发言", 1, 10, 5)

    runtime = Runtime(
        FakePlayer(stubborn), lambda f: _append(sent, f), private_seats={}, player_timeout=10
    )
    await runtime.dispatch(
        {
            "type": "req",
            "id": "timeout-1",
            "method": "chat.send",
            "params": {
                "bcs_session_id": "g:s1",
                "session_key": "g:s1",
                "timeout_ms": 80,
                "message": {
                    "content": node_prompt("speak_2", "你是2号，词是【雨伞】。不超过25字。")
                },
            },
        }
    )
    await started.wait()
    await asyncio.sleep(0.25)
    emitted = await runtime.emit("timeout-1", "final", content="迟到发言")
    assert emitted is False
    events = [f for f in sent if f.get("type") == "event"]
    assert len(events) == 1
    assert events[0]["payload"]["state"] == "error"
    assert events[0]["payload"]["errorCode"] == "PLAYER_TIMEOUT"
    assert events[0]["payload"]["runId"] == "timeout-1"
    await runtime.close()


async def test_session_isolation_and_eulogy_memory():
    sent: list[dict] = []
    seats: dict[str, PrivateSeat] = {}

    async def ok(task: PlayerTask) -> PlayerAnswer:
        return PlayerAnswer(f"seat={task.seat}", 1, 1, 1)

    runtime = Runtime(
        FakePlayer(ok), lambda f: _append(sent, f), private_seats=seats, player_timeout=10
    )
    await runtime.dispatch(
        {
            "type": "req",
            "id": "s1-speak",
            "method": "chat.send",
            "params": {
                "bcs_session_id": "g:s1",
                "session_key": "g:s1",
                "message": {
                    "content": node_prompt("speak_2", "你是2号，词是【雨伞】。不超过25字。")
                },
            },
        }
    )
    await runtime.dispatch(
        {
            "type": "req",
            "id": "s2-speak",
            "method": "chat.send",
            "params": {
                "bcs_session_id": "g:s2",
                "session_key": "g:s2",
                "message": {
                    "content": node_prompt("speak_5", "你是5号，词是【咖啡】。不超过25字。")
                },
            },
        }
    )
    await asyncio.sleep(0.05)
    assert seats["g:s1"] == PrivateSeat(2, "雨伞")
    assert seats["g:s2"] == PrivateSeat(5, "咖啡")
    await runtime.dispatch(
        {
            "type": "req",
            "id": "s1-eulogy",
            "method": "chat.send",
            "params": {
                "bcs_session_id": "g:s1",
                "session_key": "g:s1",
                "message": {"content": "你在第1轮被投出局了，留一句不超过25字的遗言。"},
            },
        }
    )
    await asyncio.sleep(0.05)
    eulogy_evt = [
        f for f in sent if f.get("type") == "event" and f["payload"]["runId"] == "s1-eulogy"
    ][0]
    assert eulogy_evt["payload"]["content"] == "seat=2"
    await runtime.close()


async def test_duplicate_delivery_and_inject_and_history():
    sent: list[dict] = []
    calls = 0

    async def ok(task: PlayerTask) -> PlayerAnswer:
        nonlocal calls
        calls += 1
        return PlayerAnswer("我投1号", 1, 1, 1)

    runtime = Runtime(
        FakePlayer(ok), lambda f: _append(sent, f), private_seats={}, player_timeout=10
    )
    frame = {
        "type": "req",
        "id": "dup-1",
        "method": "chat.send",
        "params": {
            "bcs_session_id": "g:s1",
            "session_key": "g:s1",
            "message": {
                "content": node_prompt(
                    "vote_2",
                    "你是2号，词是【雨伞】。\n可以投：1号、3号；不能投自己。",
                    {"alive": ["1号 A", "2号 B", "3号 C"]},
                )
            },
        },
    }
    await runtime.dispatch(frame)
    await runtime.dispatch(frame)
    await runtime.dispatch(
        {
            "type": "req",
            "id": "inj-1",
            "method": "chat.inject",
            "params": {
                "bcs_session_id": "g:s1",
                "session_key": "g:s1",
                "message": {"content": "广播"},
            },
        }
    )
    await runtime.dispatch(
        {"type": "req", "id": "hist-1", "method": "chat.history", "params": {"session_key": "g:s1"}}
    )
    await asyncio.sleep(0.05)
    assert calls == 1
    assert [f for f in sent if f.get("id") == "inj-1"][0]["ok"] is True
    assert [f for f in sent if f.get("id") == "hist-1"][0]["payload"]["messages"] == []
    await runtime.close()


async def test_provider_exception_does_not_leak_secrets():
    sent: list[dict] = []

    async def boom(task: PlayerTask) -> PlayerAnswer:
        raise RuntimeError("SECRET_API_KEY_LEAK")

    runtime = Runtime(
        FakePlayer(boom), lambda f: _append(sent, f), private_seats={}, player_timeout=10
    )
    await runtime.dispatch(
        {
            "type": "req",
            "id": "err-1",
            "method": "chat.send",
            "params": {
                "bcs_session_id": "g:s1",
                "session_key": "g:s1",
                "message": {
                    "content": node_prompt("speak_2", "你是2号，词是【雨伞】。不超过25字。")
                },
            },
        }
    )
    await asyncio.sleep(0.05)
    evt = [f for f in sent if f.get("type") == "event"][0]
    assert evt["payload"]["state"] == "error"
    assert "SECRET_API_KEY_LEAK" not in str(evt)
    await runtime.close()


async def test_abort_timeout_isolated_other_sessions_continue():
    sent: list[dict] = []
    started = asyncio.Event()
    release = asyncio.Event()

    async def handler(task: PlayerTask) -> PlayerAnswer:
        if task.word == "雨伞":
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                # Model call ignores cancellation and only returns after the abort times out.
                await release.wait()
            return PlayerAnswer("迟到发言", 1, 10, 5)
        return PlayerAnswer("我投2号", 1, 2, 1)

    runtime = Runtime(
        FakePlayer(handler),
        lambda f: _append(sent, f),
        private_seats={},
        player_timeout=10,
        cancel_timeout=0.05,
    )
    await runtime.dispatch(
        {
            "type": "req",
            "id": "a-run",
            "method": "chat.send",
            "params": {
                "bcs_session_id": "g:s1",
                "session_key": "g:s1",
                "message": {
                    "content": node_prompt("speak_2", "你是2号，词是【雨伞】。不超过25字。")
                },
            },
        }
    )
    await started.wait()
    await runtime.dispatch(
        {
            "type": "req",
            "id": "abort-a",
            "method": "chat.abort",
            "params": {"session_key": "g:s1", "run_id": "a-run"},
        }
    )
    abort_res = [f for f in sent if f.get("id") == "abort-a"]
    assert abort_res and abort_res[0]["ok"] is True
    assert abort_res[0]["payload"]["aborted_run_ids"] == ["a-run"]

    # Another session on the same connection must continue normally after the abort timeout.
    await runtime.dispatch(
        {
            "type": "req",
            "id": "b-run",
            "method": "chat.send",
            "params": {
                "bcs_session_id": "g:s2",
                "session_key": "g:s2",
                "message": {
                    "content": node_prompt("speak_5", "你是5号，词是【咖啡】。不超过25字。")
                },
            },
        }
    )
    await asyncio.sleep(0.05)
    b_events = [f for f in sent if f.get("type") == "event" and f["payload"]["runId"] == "b-run"]
    assert len(b_events) == 1
    assert b_events[0]["payload"]["state"] == "final"
    assert b_events[0]["payload"]["sessionId"] == "g:s2"

    a_events = [f for f in sent if f.get("type") == "event" and f["payload"]["runId"] == "a-run"]
    assert len(a_events) == 1
    assert a_events[0]["payload"]["state"] == "aborted"
    release.set()
    await asyncio.sleep(0.05)
    assert await runtime.emit("a-run", "final", content="迟到发言") is False
    a_events = [f for f in sent if f.get("type") == "event" and f["payload"]["runId"] == "a-run"]
    assert len(a_events) == 1
    await runtime.close()


async def test_close_isolates_unresponsive_player_task():
    sent: list[dict] = []
    started = asyncio.Event()
    release = asyncio.Event()

    async def handler(task: PlayerTask) -> PlayerAnswer:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
        return PlayerAnswer("迟到发言", 1, 1, 1)

    runtime = Runtime(
        FakePlayer(handler),
        lambda f: _append(sent, f),
        private_seats={},
        player_timeout=10,
        cancel_timeout=0.05,
    )
    await runtime.dispatch(
        {
            "type": "req",
            "id": "stuck-1",
            "method": "chat.send",
            "params": {
                "bcs_session_id": "g:s1",
                "session_key": "g:s1",
                "message": {
                    "content": node_prompt("speak_2", "你是2号，词是【雨伞】。不超过25字。")
                },
            },
        }
    )
    await started.wait()
    await runtime.close()
    assert await runtime.emit("stuck-1", "final", content="迟到发言") is False
    release.set()
    await asyncio.sleep(0.05)
    assert not [f for f in sent if f.get("type") == "event"]


async def _append(sent: list[dict], frame: dict) -> None:
    sent.append(frame)
