"""Exercise direct chat routing through a live BCS and local HTTPS endpoints."""
import json
import sqlite3
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from a2a_server_env import bcs_server, fixture_config, peer_tls
from native_task_caller_story import NativeBotSocket


class DeliveryPeer(BaseHTTPRequestHandler):
    """Give the Provider webhook, AgentCard and chat gateway distinct replies."""

    def log_message(self, *_args):
        pass

    def reply(self, content_type, body):
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/webhook":
            if self.headers.get("Authorization") != "Bearer " + self.server.provider_token:
                return self.send_error(401)
            self.server.webhooks.append(request["id"])
            event = {"runId": request["id"], "seq": 1, "state": "final",
                     "message": {"role": "assistant", "content": [{"type": "text", "text": "webhook"}]}}
            return self.reply("text/event-stream", "event: chat\ndata: " + json.dumps(event) + "\n\n")

        if self.path in (self.server.gateway_path, "/rpc"):
            if (self.headers.get_all("Authorization") != ["Bearer " + self.server.gateway_token]
                    or "x-e2e-app-identity" in self.headers):
                return self.send_error(401)
            route = "gateway"
        elif (self.path == "/agent" and "Authorization" not in self.headers
              and "x-e2e-app-identity" in self.headers):
            route = "agent"
        else:
            return self.send_error(404)
        if request.get("jsonrpc") != "2.0" or self.headers.get("A2A-Version") != "1.0":
            return self.send_error(400)
        method, params = request["method"], request["params"]
        if self.path == "/rpc":
            if params.get("tenant") != self.server.tenant:
                return self.send_error(400)
            if method != "CancelTask":
                return self.stream(request)
        task = {"id": "active-task", "contextId": "active-context",
                "status": {"state": "TASK_STATE_WORKING"}}
        if method == "SendMessage":
            message = params["message"]
            self.server.messages.append((route, message))
            if message["parts"][0]["text"] == "cancel me":
                result = {"task": task}
            else:
                result = {"message": {"messageId": uuid.uuid4().hex, "role": "ROLE_AGENT",
                                      "parts": [{"text": route}]}}
        elif method == "GetTask" and route == "gateway" and params["id"] == task["id"]:
            self.server.polled.set()
            result = task
        elif method == "CancelTask" and params["id"] == task["id"]:
            self.server.cancel_route = (route, self.path, params["id"])
            task["status"]["state"] = "TASK_STATE_CANCELED"
            result = task
        else:
            return self.send_error(400)
        self.reply("application/json", json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}))

    def stream(self, request):
        method, params = request["method"], request["params"]
        self.server.calls.append((method, params))
        task = {"contextId": "reused", "status": {"state": "TASK_STATE_WORKING"}}
        if method == "SendStreamingMessage":
            message = params["message"]
            if len(self.server.calls) == 1:
                return self.reply("text/event-stream", "")
            task["id"] = "task-" + message["messageId"]
            result = {"task": task}
        elif method == "GetTask":
            task["id"] = params["id"]
            return self.reply("application/json", json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": task}))
        elif method == "SubscribeToTask":
            task["id"] = params["id"]
            task["status"]["state"] = "TASK_STATE_COMPLETED"
            task["artifacts"] = [{"artifactId": "answer", "parts": [{"text": "recovered"}]}]
            result = {"task": task}
        else:
            return self.send_error(400)
        envelope = {"jsonrpc": "2.0", "id": request["id"], "result": result}
        self.reply("text/event-stream", "data: " + json.dumps(envelope) + "\n\n")


def exercise_routes(story, peer, origin, database):
    story.request("POST", "/me/ensure-human", {})
    provider = story.request("POST", "/providers", {
        "slug": "gateway-story", "name": "Chat gateway story", "webhook_url": origin + "/webhook",
        "auth": {"mode": "static_bearer"}, "protocol_version": "2.0", "collaboration_scope": "same_owner",
    })
    peer.provider_token = provider["bcs_to_provider_token"]
    admin = provider["provider_admin_token"]
    prefix = "/a2a/providers/gateway-story/bots"
    card = {
        "description": "Direct chat", "version": "1",
        "supportedInterfaces": [{"url": origin + "/agent", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}],
        "capabilities": {"streaming": False}, "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [{"id": "chat", "name": "Chat", "description": "Answer questions", "tags": ["chat"]}],
    }

    def register(ref):
        return story.request("POST", prefix, {
            "provider_bot_ref": ref, "owners": [story.owner], "agent_card": dict(card, name=f"Chat {ref}"),
        }, token=admin, status=201)

    token = register("caller")["bot_runtime_token"]
    registration = register("target")
    target = registration["bot_id"]
    plain = story.bot(provider, story.owner, "no-card")
    peer.gateway_path = f"/a2a/agents/{target}"
    chat = f"/bots/{target}/chat-async"

    def allow(*bots):
        updated = story.request("PUT", "/admin/chat-a2a-gray/bots", {"bot_uuids": list(bots)})
        assert updated["bot_uuids"] == sorted(bots), updated

    def submit(path, text, **options):
        accepted = story.request("POST", path, {"message": text, **options}, token=token, status=202)
        return "/chat/runs/" + accepted["run_id"]

    def completed(run, expected):
        deadline = time.monotonic() + 20
        version = 0
        while time.monotonic() < deadline:
            result = story.request("GET", f"{run}?wait_ms=500&since_version={version}", token=token)
            if result["is_terminal"]:
                assert result["state"] == "completed", result
                assert result["response"]["content"] == expected, result
                return
            version = result["version"]
        raise AssertionError(f"{run} did not complete via {expected}")

    def set_queue_paused(paused):
        path = "/admin/message-delivery/policy"
        current = story.request("GET", path)
        policy = current["policy"]
        policy["flow_enabled"]["direct_a2a"] = True
        policy["bots"][target] = {"mode": "enforce", "max_running": 1, "min_send_interval_ms": 1}
        policy["pause_dispatch"] = paused
        story.request("PUT", path, {"expected_version": current["version"], "policy": policy})

    # An eligible Bot still needs a Card with the exact gateway interface.
    allow(target, plain)
    completed(submit(f"/bots/{plain}/chat-async", "no card"), "webhook")
    completed(submit(chat, "unmatched card"), "webhook")
    updated_card = registration["agent_card"]
    updated_card["supportedInterfaces"].append({
        "url": origin + peer.gateway_path, "protocolBinding": "JSONRPC", "protocolVersion": "1.0",
    })
    story.request("PUT", f"/a2a/agents/{target}/agent-card", {"agent_card": updated_card}, token=admin)
    allow()
    completed(submit(chat, "excluded"), "webhook")

    # Wait for the remote task to be bound before removing the Bot and cancelling.
    allow(target)
    active = submit(chat, "cancel me", session_id="bcs-cli:overlap")
    assert peer.polled.wait(15), "Gateway task was never polled"
    completed(submit(chat, "overlap", session_id="bcs-cli:overlap"), "gateway")
    assert peer.messages[-1][1]["contextId"] == "active-context"
    peer.tenant = target
    rpc = {"url": origin + "/rpc", "tenant": target, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
    switched = dict(updated_card, supportedInterfaces=[rpc, *updated_card["supportedInterfaces"]])
    story.request("PUT", f"/a2a/agents/{target}/agent-card", {"agent_card": switched}, token=admin)
    allow()
    cancelled = story.request("POST", active + "/cancel", {}, token=token)
    assert cancelled["cancelled"] and cancelled["state"] == "cancelled", cancelled
    assert peer.cancel_route == ("gateway", "/rpc", "active-task")
    story.request("PUT", f"/a2a/agents/{target}/agent-card", {"agent_card": updated_card}, token=admin)

    # Change the policy between queue admission and dispatch.
    set_queue_paused(True)
    allow(target)
    before = len(peer.messages)
    pending = submit(chat, "queued", tags=[" first ", "", "second"])
    allow()
    assert len(peer.messages) == before, "Gateway received the message while dispatch was paused"
    set_queue_paused(False)
    completed(pending, "gateway")
    assert [(route, message["parts"][0]["text"]) for route, message in peer.messages] == [
        ("gateway", "cancel me"), ("gateway", "overlap"), ("gateway", "queued"),
    ]
    assert peer.messages[-1][1]["metadata"]["tags"] == ["first", "second"]
    assert len(peer.webhooks) == 3

    peer.gateway_path = "/rpc"
    peer.calls = []
    updated_card["supportedInterfaces"][-1].update(url=origin + "/rpc", tenant=target)
    dedup = "https://github.com/inclusionAI/Avernet/blob/dev/docs/specs/a2a/extensions/message-dedup/v1.md"
    updated_card["capabilities"] = {"streaming": True, "extensions": [{"uri": dedup, "required": False}]}
    story.request("PUT", f"/a2a/agents/{target}/agent-card", {"agent_card": updated_card}, token=admin)
    allow(target)
    for turn in range(2):
        run = submit(chat, f"recover {turn}", session_id="bcs-cli:rounds")
        completed(run, "recovered")
        send, query, subscribe = peer.calls[-3:]
        assert [send[0], query[0], subscribe[0]] == ["SendStreamingMessage", "GetTask", "SubscribeToTask"]
        message = send[1]["message"]
        assert message["messageId"] == run.rsplit("/", 1)[1]
        assert query[1]["id"] == subscribe[1]["id"] == "task-" + message["messageId"]
        if turn == 0:
            assert "contextId" not in message
        else:
            assert message["contextId"] == "reused"
    assert len(peer.calls) == 7 and peer.calls[0] == peer.calls[1]

    registration = register("plugin")
    target = registration["bot_id"]
    peer.gateway_path = f"/a2a/agents/{target}"
    chat = f"/bots/{target}/chat-async"
    plugin_card = registration["agent_card"]
    with sqlite3.connect(database) as fixture:
        changed = fixture.execute(
            "UPDATE bcs_bots SET connection_mode='plugin' WHERE bot_uuid=? AND agent_card IS NOT NULL",
            (target,),
        )
        removed = fixture.execute("DELETE FROM bcs_provider_bot_bindings WHERE bot_uuid=?", (target,))
        assert changed.rowcount == removed.rowcount == 1

    plugin = NativeBotSocket(story.base, story.owner)

    def websocket_chat(text):
        run = submit(chat, text)
        plugin.final(plugin.wait_send(text), "websocket")
        completed(run, "websocket")

    try:
        connected = plugin.request("bot.connect", {
            "protocol_version": 2, "client_kind": "plugin", "token": registration["bot_runtime_token"],
        })
        assert connected.get("ok") and connected["payload"]["bot_uuid"] == target
        assert plugin.request("bot.status", {"status": "idle"}).get("ok")
        before = len(peer.messages)
        allow(target)
        websocket_chat("unmatched plugin card")
        plugin_card["supportedInterfaces"].append({
            "url": origin + peer.gateway_path, "protocolBinding": "JSONRPC", "protocolVersion": "1.0",
        })
        with sqlite3.connect(database) as fixture:
            fixture.execute("UPDATE bcs_bots SET agent_card=?, agent_card_revision=agent_card_revision+1 WHERE bot_uuid=?",
                            (json.dumps(plugin_card), target))
        completed(submit(chat, "plugin"), "gateway")
        set_queue_paused(True)
        pending = submit(chat, "queued plugin")
        allow()
        assert len(peer.messages) == before + 1
        set_queue_paused(False)
        completed(pending, "gateway")

        websocket_chat("removed from allowlist")
        allow(target)
        with sqlite3.connect(database) as fixture:
            fixture.execute("UPDATE bcs_bots SET connection_mode='gateway' WHERE bot_uuid=?", (target,))
        story.request("POST", chat, {"message": "missing gateway binding"}, token=token, status=400)
        with sqlite3.connect(database) as fixture:
            fixture.execute("UPDATE bcs_bots SET connection_mode='plugin', agent_card=NULL WHERE bot_uuid=?", (target,))
        websocket_chat("no plugin card")
        assert len(plugin.sends) == 3
    finally:
        plugin.close()
    assert [(route, message["parts"][0]["text"]) for route, message in peer.messages[before:]] == [
        ("gateway", "plugin"), ("gateway", "queued plugin"),
    ]
    assert len(peer.webhooks) == 3


def run_gateway_story(binary, root, storage="persistent"):
    story, config, env = fixture_config(binary, root, "gatewayowner")
    config["async_chat_run_store"] = storage
    with ThreadingHTTPServer(("127.0.0.1", 0), DeliveryPeer) as peer:
        peer.socket = peer_tls(root).wrap_socket(peer.socket, server_side=True)
        peer.messages = []
        peer.webhooks = []
        peer.polled = threading.Event()
        peer.cancel_route = None
        peer.gateway_token = uuid.uuid4().hex
        origin = f"https://127.0.0.1:{peer.server_port}"
        config["chat_a2a_gateway"] = {"base_url": origin, "token_secret": "chat-gateway"}
        config["chat_a2a_gray"] = {"mode": "gray", "operator_staff_nos": [story.owner]}
        env.update(SSL_CERT_FILE=str(root / "ca.pem"), A2A_E2E_CHAT_GATEWAY=peer.gateway_token)
        thread = threading.Thread(target=peer.serve_forever, daemon=True)
        thread.start()
        try:
            with bcs_server(binary, story, root, config, env):
                with sqlite3.connect(root / "bcs.db") as fixture:
                    for table in ("bcs_a2a_contexts", "bcs_a2a_run_bindings", "bcs_a2a_tasks"):
                        fixture.execute(f"ALTER TABLE {table} RENAME TO unavailable_{table}")
                exercise_routes(story, peer, origin, root / "bcs.db")
                if storage == "persistent":
                    with sqlite3.connect(root / "bcs.db") as fixture:
                        assert fixture.execute("SELECT count(*) FROM bcs_chat_dist_sessions").fetchone() == (2,)
                        assert fixture.execute(
                            "SELECT count(DISTINCT dist_task_id) FROM bcs_chat_runs WHERE session_key='bcs-cli:rounds'"
                        ).fetchone() == (2,)
                        assert fixture.execute(
                            "SELECT dist_task_id FROM bcs_chat_runs WHERE state='cancelled'"
                        ).fetchall() == [("active-task",)]
        finally:
            peer.shutdown()
            thread.join()
    print("A2A chat gateway E2E passed")
