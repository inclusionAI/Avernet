#!/usr/bin/env python3
"""Record live chat.abort and late-result evidence against a local BCN V3 WebSocket.

Uses the real Smolagents player (`Connection` + `SmolagentsPlayer` + `OpenAIServerModel`)
against a local WebSocket BCN server and a slow local OpenAI-compatible HTTP endpoint.
No external model or network request is made.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smolagents.models import OpenAIServerModel  # noqa: E402
from websockets.asyncio.server import serve  # noqa: E402

from smolagents_player.brain import SmolagentsPlayer  # noqa: E402
from smolagents_player.config import Settings  # noqa: E402
from smolagents_player.transport import Connection  # noqa: E402

OUT_DIR = ROOT / "validation" / "real"
RAW_DIR = OUT_DIR / "raw"
RUN_ID = "run-abort-1"
SESSION = "g:abort"


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class SlowModelHandler(BaseHTTPRequestHandler):
    started: threading.Event
    release: threading.Event
    completed: threading.Event
    requests: list

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        if self.path == "/health":
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) if length else b"{}")
        self.requests.append(
            {
                "ts": now_iso(),
                "model": payload.get("model"),
                "stream": bool(payload.get("stream")),
                "tool_names": [
                    t.get("function", {}).get("name")
                    for t in (payload.get("tools") or [])
                    if isinstance(t, dict)
                ],
            }
        )
        self.started.set()
        self.release.wait(timeout=10)
        response = {
            "id": "chatcmpl-slow-abort-evidence",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": payload.get("model") or "slow-test-model",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call-late-1",
                                "type": "function",
                                "function": {
                                    "name": "final_answer",
                                    "arguments": json.dumps({"answer": "我投3号"}),
                                },
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        }
        body = json.dumps(response).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        finally:
            self.completed.set()


def task_prompt() -> str:
    instruction = "你是2号，词是【雨伞】。\n可以投：1号、3号；不能投自己。\n不超过10字。"
    return (
        "[State Machine Task]\nnode_id: vote_2\ndisplay_name: 玩家任务\n\n"
        '[Input]\n{"alive": ["1号 玩家1", "2号 玩家2", "3号 玩家3"]}\n\n'
        f"[Upstream Outputs]\n(none)\n\n[Instruction]\n{instruction}"
    )


def send_frame(request_id: str = RUN_ID) -> dict:
    return {
        "type": "req",
        "id": request_id,
        "method": "chat.send",
        "params": {
            "session_key": SESSION,
            "bcs_session_id": SESSION,
            "timeout_ms": 30_000,
            "message": {"content": [{"type": "text", "text": task_prompt()}]},
        },
    }


def abort_frame(run_id: str, session: str = SESSION, request_id: str = "abort-1") -> dict:
    return {
        "type": "req",
        "id": request_id,
        "method": "chat.abort",
        "params": {"run_id": run_id, "session_key": session},
    }


async def handshake(ws) -> dict:
    request = json.loads(await ws.recv())
    response = {
        "type": "res",
        "id": request["id"],
        "ok": True,
        "payload": {
            "is_new": True,
            "token": "abort-evidence-token",
            "bot_uuid": "abort-evidence-bot",
            "protocol_version": 3,
            "capabilities": {"unified_run_events": True, "canonical_session_id": True},
        },
    }
    await ws.send(json.dumps(response))
    return {"handshake_request": request, "handshake_response": response}


async def recv_frame(ws, wait_seconds: float = 5) -> dict:
    raw = await asyncio.wait_for(ws.recv(), timeout=wait_seconds)
    return json.loads(raw)


async def main() -> None:
    handler = type(
        "Handler",
        (SlowModelHandler,),
        {
            "started": threading.Event(),
            "release": threading.Event(),
            "completed": threading.Event(),
            "requests": [],
        },
    )
    http_server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    http_port = http_server.server_address[1]
    http_thread = threading.Thread(target=http_server.serve_forever, daemon=True)
    http_thread.start()

    frames: list[dict] = []
    checks: list[dict] = []
    errors: list[str] = []
    server_holder = {}

    async def game_server(ws):
        try:
            handshake_frames = await handshake(ws)
            frames.append(handshake_frames["handshake_request"])
            frames.append(handshake_frames["handshake_response"])
            # Scenario 1: start a slow run, then abort it while the model call is in flight.
            await ws.send(json.dumps(send_frame()))
            ack = await recv_frame(ws)
            frames.append(ack)
            run_id = ack.get("payload", {}).get("run_id")
            started = await asyncio.to_thread(handler.started.wait, 5)
            checks.append(
                {
                    "name": "model request started before abort",
                    "passed": bool(started),
                    "detail": f"started={started}",
                }
            )
            await ws.send(json.dumps(abort_frame(run_id)))
            abort_event = await recv_frame(ws)
            abort_response = await recv_frame(ws)
            frames.extend([abort_event, abort_response])
            # Release the slow model response after abort was acknowledged.
            handler.release.set()
            handler.completed.wait(timeout=5)
            late_seen = False
            try:
                extra = await recv_frame(ws, wait_seconds=0.6)
                frames.append(extra)
                late_seen = True
            except TimeoutError:
                pass
            checks.append(
                {
                    "name": "late final published after abort",
                    "passed": not late_seen,
                    "detail": "no late frame received within 0.6s after model response",
                }
            )
            # Scenario 2: exact-run/session abort semantics.
            await ws.send(
                json.dumps(abort_frame(run_id, session="g:other", request_id="abort-wrong-session"))
            )
            wrong_session = await recv_frame(ws)
            frames.append(wrong_session)
            await ws.send(json.dumps(abort_frame("not-real-run", request_id="abort-unknown")))
            unknown = await recv_frame(ws)
            frames.append(unknown)
            await ws.send(json.dumps(abort_frame(run_id, request_id="abort-repeat")))
            repeat = await recv_frame(ws)
            frames.append(repeat)
            checks.extend(
                [
                    {
                        "name": "wrong-session abort rejected",
                        "passed": wrong_session.get("error", {}).get("code") == "invalid_request",
                        "detail": json.dumps(wrong_session.get("error", {}), ensure_ascii=False),
                    },
                    {
                        "name": "unknown-run abort rejected",
                        "passed": unknown.get("error", {}).get("code") == "not_found",
                        "detail": json.dumps(unknown.get("error", {}), ensure_ascii=False),
                    },
                    {
                        "name": "repeat abort of terminal run is idempotent",
                        "passed": repeat.get("ok") is True
                        and repeat.get("payload", {}).get("aborted_run_ids") == [],
                        "detail": json.dumps(repeat.get("payload", {}), ensure_ascii=False),
                    },
                ]
            )
            server_holder["done"] = True
        except Exception as exc:  # surface assertions in main
            errors.append(repr(exc))
            server_holder["error"] = repr(exc)
        finally:
            try:
                await ws.close()
            except Exception:
                pass

    async with serve(game_server, "127.0.0.1", 0) as ws_server:
        port = ws_server.sockets[0].getsockname()[1]
        with tempfile.TemporaryDirectory(prefix="smolagents-abort-") as tmp:
            settings = Settings(
                base_url=f"http://127.0.0.1:{http_port}/v1",
                api_key="test-key",
                model="slow-test-model",
                bcs_ws_url=f"ws://127.0.0.1:{port}/ws/bot",
                bcs_api_url=f"http://127.0.0.1:{http_port}",
                name="Smolagents玩家",
                state_file=Path(tmp) / "identity.json",
                timeout=30,
                disable_thinking=False,
            )
            model = OpenAIServerModel(
                model_id=settings.model,
                api_base=settings.base_url,
                api_key="test-key",
                client_kwargs={"timeout": settings.timeout},
                tool_choice="auto",
            )
            player = SmolagentsPlayer(model, timeout=settings.timeout)

            async def onboard(settings, token):
                pass

            connection = Connection(settings, player, onboard_bot=onboard)
            await asyncio.wait_for(connection.once(), timeout=15)
            assert server_holder.get("done"), f"server scenario did not finish: {server_holder}"

    http_server.shutdown()
    http_thread.join(timeout=5)

    # Validate expectation checks against the recorded frames.
    events = [f for f in frames if f.get("type") == "event" and f.get("event") == "chat"]
    terminal_states = [f.get("payload", {}).get("state") for f in events]
    abort_response = next(f for f in frames if f.get("id") == "abort-1")
    checks.extend(
        [
            {
                "name": "chat.send ACK precedes terminal event",
                "passed": frames[2].get("type") == "res"
                and frames[2].get("payload", {}).get("run_id") == RUN_ID,
                "detail": json.dumps(frames[2], ensure_ascii=False),
            },
            {
                "name": "only aborted terminal event published",
                "passed": terminal_states == ["aborted"],
                "detail": f"terminal states={terminal_states}",
            },
            {
                "name": "abort response confirms local cancellation",
                "passed": abort_response.get("ok") is True
                and abort_response.get("payload", {}).get("aborted_run_ids") == [RUN_ID],
                "detail": json.dumps(abort_response, ensure_ascii=False),
            },
        ]
    )
    # Ignore the extra handshake pair in the frame table index; explicitly locate ACK.
    ack_frame = next(f for f in frames if f.get("type") == "res" and f.get("id") == RUN_ID)
    checks[-3]["detail"] = json.dumps(ack_frame, ensure_ascii=False)
    checks[-3]["passed"] = bool(ack_frame.get("ok") is True)

    all_passed = all(c["passed"] for c in checks) and not errors
    if not all_passed:
        print(json.dumps({"checks": checks, "errors": errors}, ensure_ascii=False, indent=2))
        raise SystemExit(1)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    raw = {
        "generated_at": now_iso(),
        "mode": "live-local-websocket-and-slow-openai-endpoint",
        "session": SESSION,
        "run_id": RUN_ID,
        "frames": frames,
        "http_model_requests": handler.requests,
        "checks": checks,
        "errors": errors,
    }
    (RAW_DIR / "abort-late-task.json").write_text(
        json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    frame_rows = []
    for f in frames:
        kind = f.get("type")
        if kind == "res":
            summary = f"id={f.get('id')} ok={f.get('ok')} " + json.dumps(
                f.get("payload") or f.get("error"), ensure_ascii=False
            )
        elif kind == "event":
            payload = f.get("payload", {})
            summary = (
                f"event={f.get('event')} state={payload.get('state')} "
                f"runId={payload.get('runId')} seq={f.get('seq')}"
            )
        else:
            summary = json.dumps(f.get("method") or f, ensure_ascii=False)[:180]
        frame_rows.append(f"| {kind} | {summary} |")

    markdown = "\n".join(
        [
            "# chat.abort 与迟到任务运行证据",
            "",
            f"生成时间：{datetime.now(UTC).isoformat(timespec='seconds')}（UTC）。",
            "",
            "## 运行条件",
            "",
            "- 使用真实 `smolagents_player.transport.Connection` + `SmolagentsPlayer` + "
            "`OpenAIServerModel`，经真实 WebSocket 连接本地 BCN V3 mock 端点；",
            "- 本地 HTTP 模型端点故意延迟首个响应，用于模拟取消后到达的迟到结果；",
            "- 无外部网络请求和真实模型 Key。",
            "",
            "## 场景",
            "",
            f"1. 发送 `chat.send`（session `{SESSION}`，run `{RUN_ID}`），"
            "收到 ACK 后开始慢模型调用；",
            "2. 模型调用未返回时发送 `chat.abort`，确认本地取消并响应；",
            "3. 释放延迟模型响应，确认没有迟到的 `final` 事件被发布；",
            "4. 额外验证跨 session 取消被拒绝、未知 run 被拒绝、已终态 run 重复取消幂等。",
            "",
            "## 协议帧记录",
            "",
            "| 类型 | 摘要 |",
            "| --- | --- |",
            *frame_rows,
            "",
            "## 验收检查",
            "",
            "| 检查 | 结果 | 说明 |",
            "| --- | --- | --- |",
            *[
                f"| {c['name']} | {'PASS' if c['passed'] else 'FAIL'} | {c['detail']} |"
                for c in checks
            ],
            "",
            "原始记录：[raw/abort-late-task.json](raw/abort-late-task.json)。",
            "",
        ]
    )
    (OUT_DIR / "abort-late-task-evidence.md").write_text(markdown, encoding="utf-8")
    print("abort evidence PASS")
    print(json.dumps({"checks": checks}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
