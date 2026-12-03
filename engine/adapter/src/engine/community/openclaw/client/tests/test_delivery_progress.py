from __future__ import annotations

import asyncio

import pytest

from engine.community.openclaw.client import chat_serialization
from engine.community.openclaw.client.delivery_progress import DeliveryProgress
from engine.community.openclaw.client.tests.test_chat_completion import Gateway, cleanup, collect, eventually
from engine.community.openclaw.client.tests.test_dispatch_recovery import announce, finish_child, spawn

pytestmark = pytest.mark.usefixtures("cleanup")


@pytest.mark.parametrize("child", [False, True])
async def test_long_active_run_delivers_one_final(monkeypatch, child):
    monkeypatch.setattr(chat_serialization, "DEFAULT_TIMEOUT", .20)
    g = Gateway()
    task = asyncio.create_task(collect(g.client(), "old"))
    await eventually(lambda: g.sent)
    if child:
        session = spawn(g)
        g.finish("old", text="root done")
    for step in range(5):
        await asyncio.sleep(.06)
        if child:
            g.event("agent", {"runId": "child", "sessionKey": session, "stream": "tool",
                              "data": {"phase": "start", "name": "read", "args": {"file": step}}})
        else:
            g.agent("old", "assistant", text=f"working {step}")
        assert not task.done()
    if child:
        finish_child(g)
        assert not task.done()
        announce(g)
    else:
        g.finish("old")
    result = await task
    assert [e["state"] for e in result if e.get("state") in ("final", "error")] == ["final"]
    assert g.sent == ["old"]


async def test_idle_run_expires_despite_noise_then_settles_without_replay(monkeypatch):
    monkeypatch.setattr(chat_serialization, "DEFAULT_TIMEOUT", .08)
    g = Gateway()
    client = g.client()
    task = asyncio.create_task(collect(client, "old"))
    await eventually(lambda: g.sent)
    session = spawn(g)
    injected_child = "agent:main:subagent:unrelated"
    g.agent("inject-elsewhere", "tool", name="sessions_spawn", phase="result", result={"details": {
        "status": "accepted", "childSessionKey": injected_child, "runId": "unrelated",
    }})
    g.final("old", "waiting")
    for i in range(15):
        await asyncio.sleep(.012)
        g.agent("old", "tool", name="process", phase="result", toolCallId=str(i), result={"elapsed": i})
        g.event("tick", {"runId": "old", "tick": i})
        g.agent("other", "assistant", text=str(i))
        g.event("agent", {"runId": "child", "sessionKey": "wrong", "stream": "assistant", "data": {"text": str(i)}})
        g.event("agent", {"runId": "other", "sessionKey": session, "stream": "assistant", "data": {"text": str(i)}})
        g.event("agent", {"runId": "unrelated", "sessionKey": injected_child, "stream": "assistant",
                          "data": {"text": str(i)}})
        g.agent("old", "assistant", text="same snapshot")
    assert g.polled and task.done()
    assert (await task)[-1]["errorCode"] == "DISPATCH_UNCONFIRMED"
    assert (await collect(client, "next"))[-1]["errorCode"] == "DISPATCH_UNCONFIRMED"
    finish_child(g, "unrelated")
    announce(g, "unrelated")
    g.finish("old")
    finish_child(g)
    announce(g)
    await eventually(lambda: not chat_serialization._workers)
    assert g.sent == ["old"]


async def test_explicit_deadline_stays_fixed_during_progress():
    g = Gateway()
    task = asyncio.create_task(collect(g.client(), "old", timeout_ms=60))
    await eventually(lambda: g.sent)
    for step in range(10):
        g.agent("old", "assistant", text=f"working {step}")
        await asyncio.sleep(.012)
    assert task.done() and (await task)[-1]["errorCode"] == "DISPATCH_UNCONFIRMED"
    g.finish("old")
    await eventually(lambda: not chat_serialization._workers)


@pytest.mark.parametrize("prefix", ["approval", "exec.approval"])
async def test_approval_is_forwarded_without_final_or_unblocking_queue(prefix):
    gateway = Gateway()
    client = gateway.client()
    seen = []
    first = asyncio.create_task(collect(client, "first", seen=seen))
    await eventually(lambda: gateway.sent == ["first"])
    second = asyncio.create_task(collect(client, "next"))
    approval = {"runId": "first", "sessionKey": "sk", "approvalId": "request-1"}
    gateway.event(f"{prefix}.requested", approval)
    await eventually(lambda: any(e.get("state") == "approval_requested" for e in seen))
    gateway.event(f"{prefix}.resolved", {**approval, "decision": "allow-once"})
    await eventually(lambda: any(e.get("state") == "approval_resolved" for e in seen))
    forwarded = [e for e in seen if e.get("approvalId") == "request-1"]
    assert [e["state"] for e in forwarded] == ["approval_requested", "approval_resolved"]
    assert forwarded[-1]["decision"] == "allow-once"
    assert gateway.sent == ["first"] and not first.done()
    assert not any(e.get("state") == "final" for e in seen)
    gateway.finish("first")
    assert sum(e.get("state") == "final" for e in await first) == 1
    await eventually(lambda: gateway.sent == ["first", "next"])
    gateway.finish("next")
    assert (await second)[-1]["state"] == "final"


def test_deduplicate_semantic_progress_and_never_revive_expired_deadline():
    now = 0
    progress = DeliveryProgress(1200, lambda: now)
    now = 1100
    def frame(call, file):
        return {"runId": "r", "stream": "tool", "data": {
            "name": "read", "phase": "start", "toolCallId": call, "args": {"file": file},
        }}
    progress.observe("agent", frame("a", "one"))
    assert progress.deadline == 2300
    now = 1201
    progress.observe("agent", frame("b", "one"))
    assert progress.deadline == 2300
    progress.observe("agent", frame("c", "two"))
    assert progress.deadline == 2401
    now = 2401
    progress.observe("agent", frame("d", "three"))
    assert progress.deadline == 2401


def test_tool_output_ignores_elapsed_time_but_counts_changed_partial_text():
    now = 0
    progress = DeliveryProgress(1200, lambda: now)
    def tool(phase, text):
        key = "result" if phase == "result" else "partialResult"
        progress.observe("agent", {"runId": "r", "stream": "tool", "data": {
            "name": "exec", "phase": phase, key: {"content": [{"type": "text", "text": text}],
                                                  "details": {"durationMs": now}},
        }})
    now = 100
    tool("result", "RUNNING")
    now = 1100
    tool("result", "RUNNING")
    assert progress.deadline == 1300
    tool("update", "row 1")
    now = 2100
    tool("update", "row 2")
    assert progress.deadline == 3300
    now = 2500
    progress.observe("agent", {"runId": "r", "stream": "command_output",
                               "data": {"name": "exec", "phase": "delta", "output": "row 3"}})
    assert progress.deadline == 3700


@pytest.mark.parametrize("make_args", [lambda: {"handle": object()}, lambda: (lambda d: d.update(self=d) or d)({})])
def test_unhashable_tool_args_are_ignored_without_extending_deadline(make_args):
    now = [0.0]
    progress = DeliveryProgress(10, lambda: now[0])
    now[0] = 5.0
    progress.observe("agent", {"runId": "old", "stream": "tool",
                               "data": {"phase": "start", "name": "read", "args": make_args()}})
    assert progress.deadline == 10
    progress.observe("agent", {"runId": "old", "stream": "tool",
                               "data": {"phase": "start", "name": "read", "args": {"file": 1}}})
    assert progress.deadline == 15
