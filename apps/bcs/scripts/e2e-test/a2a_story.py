#!/usr/bin/env python3
"""Exercise Card administration and webhook delivery with a live BCS."""
from __future__ import annotations

import argparse
import copy
import json
import os
from ipaddress import IPv4Address
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, urlsplit, urlencode

from provider_scope_story import Story
from a2a_management_cases import exercise as exercise_management
from a2a_provider_config_cases import exercise as exercise_provider_config


class Peer:
    def __init__(self, binding="HTTP+JSON", *, bind_ip="127.0.0.1"):
        self.binding = binding
        self.bearer = ""
        self.requests = []
        self.webhooks = []
        self.card_reads = 0
        self.lock = threading.Lock()
        peer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass  # HTTP credentials and protocol messages are never logged.

            def json_response(self, status, body):
                encoded = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def do_GET(self):
                path = urlsplit(self.path).path
                if path == "/agent-card.json":
                    if self.headers.get("x-e2e-app-identity") is not None:
                        self.json_response(400, {"error": {"message": "credential sent to Card endpoint"}})
                        return
                    with peer.lock:
                        peer.card_reads += 1
                        card = copy.deepcopy(peer.card)
                    self.json_response(200, card)
                else:
                    peer.requests.append(path)
                    self.json_response(404, {})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path != "/webhook":
                    peer.requests.append(self.path)
                    return self.json_response(404, {})
                if self.headers.get("Authorization") != "Bearer " + peer.bearer:
                    return self.json_response(401, {})
                peer.webhooks.append(body["id"])
                event = {"runId": body["id"], "seq": 1, "state": "final",
                         "message": {"role": "assistant", "content": [{"type": "text", "text": "via webhook"}]}}
                data = ("event: chat\ndata: " + json.dumps(event) + "\n\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        address = IPv4Address(bind_ip)
        if address.is_unspecified or address.is_multicast or not address.is_private:
            raise ValueError("BCS_E2E_PEER_IPV4 requires a local private or loopback address")
        self.server = ThreadingHTTPServer((str(address), 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.base = f"http://{address}:{self.server.server_port}"
        self.card = {
                     "name": "A2A public E2E", "description": "Initial description", "version": "1",
                     "supportedInterfaces": [{"url": self.base + "/a2a", "protocolBinding": self.binding,
                                              "protocolVersion": "1.0"}],
                     "capabilities": {"streaming": True, "extensions": []},
                     "defaultInputModes": ["text/plain"],
                     "defaultOutputModes": ["text/plain"], "skills": [{"id": "e2e", "name": "Query",
                     "description": "Full skill description", "tags": ["e2e"], "futureField": {"keep": True}}]}

    def start(self):
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        assert not self.thread.is_alive(), "A2A peer failed to stop"


class A2aStory(Story):
    def __init__(self, base, owner, peer, a2a_prefix="/a2a"):
        super().__init__(base, owner)
        self.a2a_prefix = a2a_prefix
        self.peer = peer
        self.original_policy = None
        self.policy_revision = None

    def request(self, method, path, body=None, **kwargs):
        value = super().request(method, path, body, **kwargs)
        if path.startswith("/api/v1/collaboration/a2a/"):
            required = {"code", "message", "data", "request_id"}
            assert required <= value.keys() <= required | {"traceId"}
            if "traceId" in value:
                assert isinstance(value["traceId"], str) and value["traceId"]
            expected = kwargs.get("status", 200)
            assert value["code"] == expected * 100
            assert value["request_id"]
            if expected >= 400:
                assert "error_code" in value["data"]
                # Existing rejection cases compare machine codes on both protocols.
                return {"error": {"code": value["data"]["error_code"], "request_id": value["request_id"]}}
            return value["data"]
        return value

    def run(self):
        self.request("POST", "/me/ensure-human")
        provider_name = "a2a-e2e-" + uuid.uuid4().hex
        provider = self.request("POST", "/providers", {"slug": provider_name,
            "name": "A2A E2E " + uuid.uuid4().hex,
            "webhook_url": self.peer.base + "/webhook",
            "auth": {"mode": "static_bearer"}, "protocol_version": "2.0",
            "a2a": {"default_owner": self.owner}})
        self.peer.bearer = provider["bcs_to_provider_token"]
        admin = provider["provider_admin_token"]
        prefix = "/providers/" + provider["provider_id"] + "/bots"
        registered = self.request("POST", self.a2a_prefix + "/agents", {"provider_bot_ref": "story-" + uuid.uuid4().hex, "owners": [self.owner],
            "agent_card_url": self.peer.base + "/agent-card.json"}, token=admin, status=201)
        assert set(registered) == {"provider_name", "provider_bot_ref", "agent_name", "bot_id", "agent_card_url", "agent_card", "catalog_labels", "agent_id", "visibility", "status", "user_visibility"}
        assert registered["catalog_labels"] == {}
        assert registered["agent_id"] is None
        assert registered["status"] == "online"
        assert registered["agent_name"] == self.peer.card["name"]
        bot_id = registered["bot_id"]
        bindings = self.request("GET", prefix, token=admin)
        bot = next(item for item in bindings["items"] if item["bot_uuid"] == bot_id)
        self.bots.append((provider, bot))
        control = prefix + "/" + bot_id + "/a2a"
        record = self.request("GET", control, token=admin)
        assert record["agent_card_url"] == self.peer.base + "/agent-card.json"
        assert record["revision"] == 1
        card_path = self.a2a_prefix + "/agents/" + bot_id + "/agent-card"
        named = self.request("GET", card_path, token=admin)
        assert named["agent_card"] == record["agent_card"]
        assert not ({"provider_id", "bot_uuid", "revision"} & named.keys())
        self.request("GET", card_path, token="wrong-admin", status=401)
        self.request("GET", control, status=401)
        card = self.request("GET", "/bots/" + bot_id + "/agent-card")
        assert card["skills"][0]["description"] == "Full skill description"
        assert card["skills"][0]["futureField"] == {"keep": True}
        assert not self.peer.requests, "Registration must not submit a probe task"
        named_refresh = self.request("POST", card_path + ":refresh", {}, token=admin)
        assert named_refresh["agent_card"] == record["agent_card"]
        record = self.request("GET", control, token=admin)
        unchanged = self.request("POST", control + "/card:refresh", {}, token=admin)
        assert unchanged == record, "Unchanged refresh must preserve the admin revision"
        with self.peer.lock:
            self.peer.card["description"] = "Refreshed description"
        record = self.request("POST", control + "/card:refresh", {}, token=admin)
        assert record["agent_card"]["description"] == "Refreshed description"
        revision = record["revision"]
        inline = copy.deepcopy(record["agent_card"])
        inline["description"] = "Inline replacement"
        named = self.request("PUT", card_path, {"agent_card": inline}, token=admin)
        assert named["agent_card"] == inline and named["agent_card_url"] is None
        record = self.request("GET", control, token=admin)
        assert record["agent_card_url"] is None
        missing_url = self.request("POST", card_path + ":refresh", {}, token=admin, status=409)
        assert missing_url["error"]["code"] == "CARD_URL_REQUIRED"
        assert record["revision"] == revision + 1
        self.request("PUT", control, {"agent_card": inline, "expected_revision": revision}, token=admin, status=409)
        self.request("POST", control + "/card:refresh", {}, token=admin, status=400)
        # Label-only configure on the provider-id control path: replace with a
        # configured dictionary value, read back, reject unknown keys, clear.
        labeled = self.request("PUT", control, {"catalog_labels": {"lifecycle": ["trial"]}}, token=admin)
        assert labeled["catalog_labels"] == {"lifecycle": ["trial"]}
        assert labeled["revision"] > revision
        assert self.request("GET", control, token=admin)["catalog_labels"] == {"lifecycle": ["trial"]}
        self.request("PUT", control, {"catalog_labels": {"lifecycle": ["bogus"]}}, token=admin, status=400)
        assert self.request("GET", control, token=admin)["catalog_labels"] == {"lifecycle": ["trial"]}
        cleared = self.request("PUT", control, {"catalog_labels": {}}, token=admin)
        assert cleared["catalog_labels"] == {}
        assert self.request("GET", "/bots/" + bot_id + "/agent-card")["description"] == "Inline replacement"
        with self.peer.lock:
            reads = self.peer.card_reads
        alias = "Billing-" + uuid.uuid4().hex
        inline["name"] = alias
        inline_bot = self.request("POST", prefix, {"provider_bot_ref": "inline", "owners": [self.owner],
                                  "agent_card": inline}, token=admin)
        self.bots.append((provider, inline_bot))
        assert self.peer.card_reads == reads, "Inline registration must not fetch a Card"
        if os.environ.get("BCS_E2E_PRIVATE_BOT_DEFAULT") == "1":
            # Some deployments default new Bots to private for Human discovery.
            # Only the owner of this disposable fixture opts it into discovery.
            from group_session_ws_probe import _gateway_principal_token
            import urllib.request
            principal = _gateway_principal_token(
                user_id=self.owner, username="BCS E2E", tenant="bcs-e2e", issuer="gateway",
                signing_key=os.environ["AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE"])
            req = urllib.request.Request(
                self.base + "/openapi/v1/collaboration/bots/" + quote(inline_bot["bot_uuid"], safe=""),
                method="PATCH", headers={"X-Avernet-Principal": principal, "Content-Type": "application/json"},
                data=json.dumps({"user_visibility": "protected"}).encode())
            with self.http.open(req, timeout=15) as response:
                assert response.status == 200, response.status
        search = self.request("GET", "/bots/search?" + urlencode({"q": alias.lower(), "limit": 1}))
        assert search["total"] == 1 and search["items"][0]["bot_uuid"] == inline_bot["bot_uuid"]
        assert search["items"][0]["agent_card"] == inline
        for skill, expected in [("e2e", 1), ("absent-legacy-skill", 0)]:
            found = self.request("GET", "/bots/discover?" + urlencode({"q": alias.lower(), "skill": skill}))
            assert len(found["bots"]) == expected, f"Alias/Card skill {skill}: expected {expected}, received {len(found['bots'])}"
            if expected:
                assert found["bots"][0]["bot_uuid"] == inline_bot["bot_uuid"]
                assert found["bots"][0]["agent_card"] == inline
        assert not self.peer.requests, "Card administration must not submit work"

        # This server configures no BCS interfaces, so reconcile leaves every Card alone.
        reconciled = self.request("POST", "/admin/a2a/card-bcs-interfaces:reconcile", {"limit": 100})
        assert reconciled["rewritten"] == 0 and reconciled["conflicts"] == 0, reconciled
        policy = self.request("GET", "/admin/message-delivery/policy")
        self.original_policy = copy.deepcopy(policy["policy"])
        updated = copy.deepcopy(self.original_policy)
        updated["flow_enabled"].update(group=True, system=True)
        updated["bots"][bot_id] = {"mode": "enforce", "max_running": 1,
                                  "min_send_interval_ms": 1, "max_queued": 10}
        applied = self.request("PUT", "/admin/message-delivery/policy", {
            "expected_version": policy["version"], "policy": updated})
        self.policy_revision = applied["version"]
        group = self.group(bot_id, [bot_id, "human_" + self.owner])
        session = self.request("POST", "/groups/" + group + "/sessions", {}, status=201)["session_id"]
        self.request("POST", "/sessions/" + session + "/chat", {"message": "Group chat"})
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            history = self.history(session)
            if any("via webhook" in str(message.get("content")) for message in history):
                break
            time.sleep(0.1)
        else:
            raise AssertionError("Group reply did not arrive via webhook")
        poll_card = copy.deepcopy(record["agent_card"])
        poll_card["capabilities"]["streaming"] = False
        self.request("PUT", control, {"agent_card": poll_card}, token=admin)
        self.direct_run_rounds(provider, provider_name, poll_card)
        exercise_provider_config(self, provider, poll_card)
        exercise_management(self, provider, poll_card)
        assert len(self.peer.webhooks) >= 2
        assert not self.peer.requests, "Card endpoint received a delivery request"
        print(f"Card management, group and direct webhook delivery passed {self.checks} HTTP checks")

    def direct_run_rounds(self, provider, provider_name, card):
        card = copy.deepcopy(card)
        card["name"] = "订单助手-" + uuid.uuid4().hex[:8]
        reference = "story-" + uuid.uuid4().hex
        registration_body = {"provider_bot_ref": reference, "owners": [self.owner], "agent_card": card}
        admin = provider["provider_admin_token"]
        registration = self.request("POST", self.a2a_prefix + "/providers/" + provider_name + "/bots",
            registration_body, token=admin, status=201)
        assert registration["bot_name"] == card["name"]
        assert registration["provider_bot_ref"] == reference
        assert not ({"provider_id", "bot_uuid"} & registration.keys())
        bot_id = registration["bot_id"]
        bindings = self.request("GET", "/providers/" + provider["provider_id"] + "/bots", token=provider["provider_admin_token"])
        self.bots.append((provider, next(item for item in bindings["items"] if item["bot_uuid"] == bot_id)))
        policy = self.request("GET", "/admin/message-delivery/policy")
        updated = copy.deepcopy(policy["policy"])
        updated["flow_enabled"]["direct_a2a"] = True
        updated["bots"][bot_id] = {"mode": "enforce", "max_running": 1,
                                  "min_send_interval_ms": 1, "max_queued": 10}
        applied = self.request("PUT", "/admin/message-delivery/policy", {
            "expected_version": policy["version"], "policy": updated})
        self.policy_revision = applied["version"]
        token = registration["bot_runtime_token"]
        path = f"/bots/{bot_id}/chat-async"
        accepted = self.request("POST", path, {"message": "Direct chat"}, token=token, status=202)
        assert accepted["bot_uuid"] == bot_id
        run_path = "/a2a/chat/runs/" + accepted["run_id"]
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            result = self.request("GET", run_path + "?wait_ms=500", token=token)
            assert not ({"bot_uuid", "provider_id", "from_bot_id", "provider_bot_ref"} & result.keys())
            if result.get("is_terminal"):
                assert result["state"] == "completed"
                assert result["response"]["content"] == "via webhook"
                assert accepted["run_id"] in self.peer.webhooks
                break
            time.sleep(0.1)
        else:
            raise AssertionError("Direct chat did not complete via webhook")
        updated["pause_dispatch"] = True
        applied = self.request("PUT", "/admin/message-delivery/policy", {
            "expected_version": self.policy_revision, "policy": updated})
        self.policy_revision = applied["version"]
        pending = self.request("POST", path, {"message": "cancel queued chat"}, token=token, status=202)
        cancelled = self.request("POST", "/a2a/chat/runs/" + pending["run_id"] + "/cancel", {}, token=token)
        assert cancelled["cancelled"] and cancelled["state"] == "cancelled"
        assert pending["run_id"] not in self.peer.webhooks

    def history(self, session):
        history = self.request("GET", "/sessions/" + session + "/messages?limit=100")
        return history if isinstance(history, list) else history.get("messages", [])

    def cleanup(self):
        try:
            super().cleanup()
        finally:
            if self.policy_revision is not None:
                self.request("PUT", "/admin/message-delivery/policy", {
                    "expected_version": self.policy_revision, "policy": self.original_policy})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--a2a-prefix", default="/a2a",
                        choices=("/a2a", "/api/v1/collaboration/a2a"))
    args = parser.parse_args()
    for binding in ("HTTP+JSON", "JSONRPC"):
        peer = Peer(binding, bind_ip=os.environ.get("BCS_E2E_PEER_IPV4", "127.0.0.1"))
        peer.start()
        story = A2aStory(args.base_url, args.owner, peer, args.a2a_prefix)
        try:
            story.run()
            with story.http.open(args.base_url + "/metrics", timeout=15) as response:
                metrics = response.read().decode()
            assert "bcs_http_requests_total{" in metrics
            assert "bcs_message_delivery_total{" in metrics
        finally:
            try:
                story.cleanup()
            finally:
                peer.close()
