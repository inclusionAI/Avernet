"""Group session history through GET /sessions/{sid}/messages and a real HTTP provider."""
import json
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

from a2a_server_env import bcs_server, fixture_config


class HistoryProvider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        response = {"ok": True}
        if body["method"] == "chat.history":
            source = body["to_bot"]["provider_bot_ref"]
            session = body["session_id"]
            self.server.reads.append((source, session, body["bcn_group_id"], body["limit"], body.get("before")))
            response = self.server.replies.get((session, source), {"ok": False})
        data = json.dumps(response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def transcript(*messages):
    return {"ok": True, "messages": list(messages), "has_more": False}


def message(timestamp, content, role="user", **fields):
    return {"timestamp": timestamp, "content": content, "role": role, **fields}


def check_sessions(story, server):
    story.request("POST", "/me/ensure-human", {})
    provider = story.request("POST", "/providers", {
        "name": "History fixture", "webhook_url": f"http://127.0.0.1:{server.server_port}/bot",
        "auth": {"mode": "static_bearer"}, "protocol_version": "2.0",
    })
    driver, peer = [story.bot(provider, story.owner, ref) for ref in ("driver", "peer")]
    for bot in (driver, peer):
        story.request("PUT", f"/bots/{bot}/visibility", {"visibility": "public"})
    group = story.group(driver, [driver, peer, "human_" + story.owner])
    first, second = [
        story.request("POST", f"/groups/{group}/sessions", {"session_title": name}, status=201)["session_id"]
        for name in ("Draft", "Published")
    ]
    assert first != second
    server.replies[first, "driver"] = transcript(
        {"content": "missing role"},
        message(100, " NO_REPLY ", "assistant"),
        message(200, [{"text": "look"}, {"type": "toolCall", "name": "search", "id": "s1",
                                        "arguments": {"page": 1}}, {"text": "up"}],
                "assistant", id="tool-step", stopReason="toolUse"),
        message(300, "found", "toolResult", toolName="search", toolCallId="s1", isError=False),
        message(400, "[from:Owner scope peer]reply"),
        message(500, "[Queued messages while agent was busy]\n---\nQueued #1\nFirst\n---\nQueued #2\nSecond"),
        message(600, f"[BCS Context]\n- 消息来自: Reviewer({peer})\n[消息内容]\nreviewed"),
        message(700, "NO_REPLY"),
    )
    server.replies[first, "peer"] = transcript(message(800, "peer copy", "assistant"))
    server.replies[second, "driver"] = transcript(message(900, "published", "assistant"))

    start = story.checks

    def read(session=first, *, status=200, owner=None, sources=("driver",), **query):
        server.reads.clear()
        path = f"/sessions/{session}/messages"
        if query:
            path += "?" + urlencode(query)
        rows = story.request("GET", path, owner=owner, status=status)
        limit = min(query.get("limit", 1000), 1000)
        expected = [(source, session, group, limit, query.get("before")) for source in sources]
        assert server.reads == expected, (path, server.reads, expected)
        return rows

    rows = read()
    assert [m["content"] for m in rows] == ["lookup", "found", "reply", "First", "Second", "reviewed", "NO_REPLY"], rows
    call, result, reply, first_part, second_part, review, user = rows
    assert call["sender"] == driver and call["id"] == "tool-step" and call["role"] == "assistant"
    assert call["metadata"] == {"stop_reason": "toolUse", "tool_calls": [
        {"tool_name": "search", "tool_call_id": "s1", "arguments": {"page": 1}}]}
    assert result["role"] == "tool_result" and result["metadata"] == {
        "tool_name": "search", "tool_call_id": "s1", "is_error": False, "result": "found"}
    assert first_part["timestamp"] == second_part["timestamp"] == 500
    assert user["role"] == "user"
    for m in (reply, review):
        assert m["sender"] == peer and m["role"] == "assistant"
    assert [m["content"] for m in read(second)] == ["published"]
    assert [m["content"] for m in read(limit=1)] == ["lookup"]
    assert [m["timestamp"] for m in read(before=400)] == [200, 300]
    assert read(before=200, sources=("driver", "peer")) == []
    assert len(read(limit=2000)) == len(rows)
    assert read(view_bot_id=driver)[0]["sender"] == driver
    alternate = read(view_bot_id=peer, sources=("peer",))
    assert [(m["sender"], m["content"]) for m in alternate] == [(peer, "peer copy")]

    # A rejected or empty response must fall back to the next participant.
    for response in (transcript(), {"ok": False, "messages": [], "has_more": False}, {"ok": True}):
        server.replies[second, "peer"] = response
        fallback = read(second, view_bot_id=peer, sources=("peer", "driver"))
        assert [m["content"] for m in fallback] == ["published"]
    server.replies[second, "driver"] = transcript()
    assert read(second, sources=("driver", "peer")) == []

    # Rejected requests must not contact the provider.
    read(limit=0, status=400, sources=())
    read(view_bot_id="absent", status=403, sources=())
    read(owner=story.foreign, status=403, sources=())
    read(owner=story.foreign, view_bot_id=driver, status=403, sources=())
    read("unknown", status=404, sources=())
    print(f"Session history: {story.checks - start} HTTP checks passed", flush=True)


def check_history(binary):
    with tempfile.TemporaryDirectory(prefix="bcs-history-") as directory, \
            ThreadingHTTPServer(("127.0.0.1", 0), HistoryProvider) as server:
        root = Path(directory)
        story, config, env = fixture_config(binary, root, "historyowner")
        # Route new test sessions through the pre-cutoff provider history path.
        config["message_history"]["cutoff_timestamp"] = 2**63 - 1
        server.reads, server.replies = [], {}
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with bcs_server(binary, story, root, config, env):
                check_sessions(story, server)
        finally:
            server.shutdown()
