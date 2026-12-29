"""Loopback endpoints and representative BCN deliveries. No external services."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest

from dspy_player.config import Settings


def prompt(node="speak_2", *, number=1, word="折叠伞", data=None, upstream="(none)", pk=False):
    public = {"round": number, "history": [], "alive": ["1号 甲", "2号 乙", "3号 丙"]}
    public.update(data or {})
    phase = "PK " if pk else ""
    identity = f"你是 2 号，你的词是【{word}】。"
    if node == "vote_start":
        instruction = "【投票预备确认】主持人已经提交本轮投票。"
    elif node.startswith("vote"):
        public["phase"] = phase + "投票"
        rule = "禁止弃权" if pk else "或「我弃权」"
        instruction = (
            f"第 {number} 轮{phase}投票。只输出「我投N号」{rule}，不超过 10 字。\n"
            f"{identity}\n可以投：1号、3号；不能投自己。"
        )
    else:
        instruction = f"{identity}第 {number} 轮{phase}发言。\n输出一句话，不超过 25 字。"
    return (
        f"[State Machine Task]\nnode_id: {node}\ndisplay_name: 玩家\n\n"
        f"[Input]\n{json.dumps(public, ensure_ascii=False)}\n\n"
        f"[Upstream Outputs]\n{upstream}\n\n[Instruction]\n{instruction}"
    )


def frame(rid="r1", session="g:abcd1234", text=None, **params):
    message = {"content": [{"type": "text", "text": text if text is not None else prompt()}]}
    return {
        "type": "req",
        "id": rid,
        "method": "chat.send",
        "params": {"session_key": session, "bcs_session_id": session, "message": message, **params},
    }


@pytest.fixture
def endpoint(tmp_path):
    requests = []
    replies = []
    credential = uuid4().hex

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers["Content-Length"])
            request = json.loads(self.rfile.read(size))
            requests.append(
                (self.path, request, self.headers["Authorization"] == f"Bearer {credential}")
            )
            if self.path == "/bots/onboard":
                body = {"onboarded": True}
            else:
                content = replies.pop(0) if replies else "bad response"
                body = {
                    "id": "reply",
                    "object": "chat.completion",
                    "created": 1,
                    "model": request.get("model"),
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": content},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
                }
            encoded = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            yield (
                Settings(
                    base,
                    tmp_path / "id.json",
                    "测试玩家",
                    base + "/v1",
                    "deepseek/demo",
                    credential,
                ),
                requests,
                replies,
            )
        finally:
            server.shutdown()
            thread.join()
