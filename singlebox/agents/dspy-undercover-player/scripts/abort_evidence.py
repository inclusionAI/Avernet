"""Prove late-result suppression with real loopback WebSocket frames and a stubborn fake model."""

from __future__ import annotations

import asyncio
import json
from collections import OrderedDict

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from dspy_player.runtime import Runtime


class SlowModel:
    def __init__(self, fail_late: bool):
        self.fail_late = fail_late
        self.started = asyncio.Event()
        self.cancel_seen = asyncio.Event()
        self.release = asyncio.Event()
        self.finished = asyncio.Event()

    async def answer(self, task):
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancel_seen.set()
            await self.release.wait()
        finally:
            self.finished.set()
        if self.fail_late:
            raise RuntimeError("late provider failure")
        return "迟到结果"


def require(value: bool) -> None:
    if not value:
        raise RuntimeError("Unexpected cancellation sequence")


async def exercise(fail_late: bool) -> dict:
    model = SlowModel(fail_late)
    closed = asyncio.Event()

    async def handler(ws):
        async def send(frame):
            await ws.send(json.dumps(frame))

        runtime = Runtime(model, send, receipts=OrderedDict())
        try:
            async for raw in ws:
                await runtime.dispatch(json.loads(raw))
        finally:
            model.release.set()
            await runtime.close()
            closed.set()

    async with asyncio.timeout(8), serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        session = "table:00000001"
        prompt = (
            '[State Machine Task]\nnode_id: speak_2\n\n[Input]\n{"round":1}\n\n'
            "[Upstream Outputs]\n(none)\n\n[Instruction]\n"
            "你是 2 号，你的词是【纸杯】。第 1 轮发言。\n不超过 25 字。"
        )
        async with connect(f"ws://127.0.0.1:{port}/ws/bot", proxy=None) as ws:

            async def send(rid, method, **params):
                await ws.send(
                    json.dumps(
                        {
                            "id": rid,
                            "type": "req",
                            "method": method,
                            "params": {"session_key": session, **params},
                        }
                    )
                )

            await send("run", "chat.send", message={"content": prompt}, bcs_session_id=session)
            ack = json.loads(await ws.recv())
            require(ack["id"] == "run" and ack["ok"] and ack["payload"] == {"run_id": "run"})
            await model.started.wait()
            await send("cancel", "chat.abort", run_id="run")
            terminal = json.loads(await ws.recv())
            require(terminal["type"] == "event" and terminal["event"] == "chat")
            result = terminal["payload"]
            require(
                result["runId"] == "run"
                and result["sessionId"] == session
                and result["state"] == "aborted"
                and result["seq"] == terminal["seq"] == 1
            )
            abort = json.loads(await ws.recv())
            require(
                abort["ok"]
                and abort["id"] == "cancel"
                and abort["payload"] == {"aborted": True, "aborted_run_ids": ["run"]}
            )
            await model.cancel_seen.wait()
            model.release.set()
            await model.finished.wait()
            # A second abort and a history read are ordered barriers after the fake finishes.
            await send("repeat", "chat.abort", run_id="run")
            repeat = json.loads(await ws.recv())
            require(repeat["id"] == "repeat" and repeat["payload"]["aborted_run_ids"] == [])
            await send("barrier", "chat.history")
            history = json.loads(await ws.recv())
            require(history["id"] == "barrier" and history["payload"]["messages"] == [])
            await ws.close()
            require([raw async for raw in ws] == [])
        await closed.wait()
    return {
        "late": "error" if fail_late else "final",
        "order": ["ack", "aborted", "abort_ack"],
        "cancel_seen": True,
        "provider_finished": True,
        "late_events": 0,
        "repeat_ids": [],
    }


async def main():
    return {"mode": "loopback_runtime_no_bcs", "cases": [await exercise(b) for b in (False, True)]}


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main()), indent=2))
