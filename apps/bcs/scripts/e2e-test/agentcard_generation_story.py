#!/usr/bin/env python3
"""AgentCard generation and Provider backfill through a production BCS process.

The story deliberately drives the two existing Backend Bot-profile routes plus
the Provider-scoped Bot backfill route. It never calls BCS domain code or the
database for mutations while BCS is running. Historical affiliation fixtures
are prepared in the isolated SQLite database between process starts; subsequent
read-only assertions inspect the real REST writes and asynchronous Fuse output.
"""
from __future__ import annotations

import argparse
import json
import os
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from local_principal_env import isolated_principal_env  # noqa: E402


BACKFILL_LIMIT = 1000
BACKFILL_PATH = "/providers/{provider_id}/bots:backfill"
MANAGEMENT_PREFIX = "/api/v1/collaboration/a2a/agents"
RPC_PATH = "/a2a/rpc"
REMOTE_CARD_PATH = "/agent-card.json"


def eventually(check, description, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.025)
    raise AssertionError(f"Timed out: {description}")


def expected_template_card(bot_uuid, name, summary, runtime_base_url, rpc_url):
    """Public fixture mirroring the committed AgentCard schema."""
    return {
        "name": name,
        "description": summary,
        "version": "1.0.0",
        "supportedInterfaces": [{
            "url": f"{runtime_base_url}/a2a/agents/{urllib.parse.quote(bot_uuid, safe=':').replace('.', '%2E')}",
            "protocolBinding": "JSONRPC",
            "protocolVersion": "1.0",
        }, {
            "url": rpc_url,
            "protocolBinding": "JSONRPC",
            "protocolVersion": "1.0",
            "tenant": bot_uuid,
        }],
        "capabilities": {"streaming": True},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [],
    }


def explicit_source_card(name, url):
    """A valid inline Card distinct from the generated template."""
    return {
        "name": name,
        "description": "Explicit provider declaration",
        "version": "2.0.0",
        "supportedInterfaces": [{
            "url": url,
            "protocolBinding": "HTTP+JSON",
            "protocolVersion": "1.0",
            "tenant": "explicit-source",
        }],
        "capabilities": {"streaming": False},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [],
    }


def backfill_body(bot_ids):
    if not isinstance(bot_ids, list) or not bot_ids:
        raise ValueError("backfill bot_ids must be a non-empty ordered list")
    if len(bot_ids) > BACKFILL_LIMIT:
        raise ValueError(f"backfill accepts at most {BACKFILL_LIMIT} bot_ids")
    if any(not isinstance(bot_id, str) or not bot_id or bot_id != bot_id.strip()
           or any(character.isspace() and ord(character) < 32 for character in bot_id)
           for bot_id in bot_ids):
        raise ValueError("backfill bot_ids must be non-empty trimmed strings")
    return {"bot_ids": list(bot_ids)}


def envelope_data(response):
    return response.get("data", {})


def envelope_error_code(response):
    return envelope_data(response).get("error_code")


class CatalogAndPeer:
    """Mock Fuse v2 and the public remote AgentCard endpoint."""

    def __init__(self):
        self.lock = threading.Lock()
        self.calls = []
        self.cards = {}
        self.card_reads = 0
        self.remote_card = None
        self.runtime_base_url = None
        self.rpc_url = None
        self.credential = uuid.uuid4().hex

    def wait_card(self, identity, predicate, description, timeout=20):
        def current():
            with self.lock:
                card = self.cards.get(identity)
            return card if card and predicate(card) else None
        return eventually(current, description, timeout)

    def card(self, identity):
        with self.lock:
            return self.cards.get(identity)

    @contextmanager
    def serve(self):
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass

            def json_response(self, status, body):
                payload = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def handle_request(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length else b""
                body = json.loads(raw) if raw else {}
                path = urllib.parse.unquote(self.path)
                if path == REMOTE_CARD_PATH and self.command == "GET":
                    with fixture.lock:
                        fixture.card_reads += 1
                        card = fixture.remote_card
                    self.json_response(200, card)
                    return
                if self.headers.get("Authorization") != "Bearer " + fixture.credential:
                    self.json_response(401, {"detail": "invalid Fuse credential"})
                    return
                with fixture.lock:
                    fixture.calls.append((self.command, path, body))
                if path.startswith("/api/v2/agent-cards/") and self.command == "PUT":
                    identity = path.removeprefix("/api/v2/agent-cards/")
                    with fixture.lock:
                        fixture.cards[identity] = body
                    self.json_response(202, {"saved": True, "card_version": 1})
                    return
                self.json_response(404, {"detail": "unexpected resource"})

            do_PUT = do_POST = do_GET = handle_request

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            with fixture.lock:
                fixture.runtime_base_url = base
                fixture.rpc_url = base + RPC_PATH
                fixture.remote_card = explicit_source_card("Remote source Card", base + "/a2a/remote")
            try:
                yield base
            finally:
                server.shutdown()
                thread.join()


class Story:
    def __init__(self, base, owner, peer, database, provider=None):
        self.base, self.owner, self.peer, self.database = base, owner, peer, database
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.checks = 0
        self.provider = provider
        self.references = []

    @property
    def admin_token(self):
        return self.provider["provider_admin_token"]

    def request(self, method, path, body=None, *, bearer=None, bot_token=None, status=200, owner=None):
        headers = {"Content-Type": "application/json", "X-Mock-User-Id": owner or self.owner}
        if bot_token:
            headers["X-BCS-Bot-Token"] = bot_token
        if bearer:
            headers["Authorization"] = "Bearer " + bearer
        request = urllib.request.Request(self.base + path, method=method, headers=headers,
            data=None if body is None else json.dumps(body).encode())
        try:
            response = self.http.open(request, timeout=15)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            code, raw = response.code, response.read()
        try:
            result = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            result = {}
        assert code == status, f"{method} {path}: expected {status}, received {code}: {result}"
        self.checks += 1
        return result

    def create_provider(self):
        if self.provider is not None:
            return self.provider
        self.request("POST", "/me/ensure-human", {})
        self.provider = self.request("POST", "/providers", {
            "name": "AgentCard generation story",
            "slug": "agentcards" + uuid.uuid4().hex,
            "auth": {"mode": "static_bearer"},
            "webhook_url": "https://provider.example.test/agentcard-generation",
        })
        return self.provider

    def provider_bot(self, reference, *, name, summary, **values):
        payload = {"name": name, "summary": summary, "owners": [self.owner],
                   "provider_bot_ref": reference, **values}
        result = self.request("POST", "/providers/" + self.provider["provider_id"] + "/bots",
            payload, bearer=self.admin_token)
        self.references.append(reference)
        return result["bot_uuid"]

    def onboard(self, bot, *, name, summary, **values):
        result = self.request("POST", "/admin/bots/onboard", {
            "bot_id": bot, "name": name, "summary": summary, **values})
        assert result["onboarded"] is True

    def card_fixture(self, reference, **values):
        bot = self.provider_bot(reference, **values)
        return bot

    def card(self, bot):
        path = f"{MANAGEMENT_PREFIX}/{urllib.parse.quote(bot, safe='')}/agent-card"
        return envelope_data(self.request("GET", path, bearer=self.admin_token))

    def assert_no_card(self, bot, operation):
        path = f"{MANAGEMENT_PREFIX}/{urllib.parse.quote(bot, safe='')}/agent-card"
        response = self.request("GET", path, bearer=self.admin_token, status=404)
        assert envelope_error_code(response) in ("NOT_FOUND", "BOT_NOT_FOUND"), f"{operation}: {response}"
        self.checks += 1

    def assert_generated_card(self, bot, name, summary, operation):
        remote_card = self.card(bot)
        assert remote_card["agent_card"] == expected_template_card(
            bot, name, summary, self.peer.runtime_base_url, self.peer.rpc_url), operation
        assert remote_card["agent_card_url"] is None
        assert remote_card["bot_id"] == bot
        self.checks += 1
        return remote_card

    def backfill(self, bot_ids, *, bearer=None, status=200):
        return self.request("POST", BACKFILL_PATH.format(provider_id=self.provider["provider_id"]), backfill_body(bot_ids),
            bearer=bearer or self.admin_token, status=status)

    def assert_no_gateway_binding(self, bot, operation):
        path = "/providers/" + self.provider["provider_id"] + "/bots"
        response = self.request("GET", path, bearer=self.admin_token)
        matches = [item for item in response["items"] if item["bot_uuid"] == bot]
        assert not matches, f"{operation}: Plugin Bot unexpectedly has gateway binding {matches}"
        with sqlite3.connect(self.database) as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM bcs_provider_bot_bindings WHERE env='local' AND bot_uuid = ?",
                (bot,)).fetchone()
        assert count and count[0] == 0, f"{operation}: DB unexpectedly contains gateway binding {count}"
        self.checks += 1

    def revision(self, bot):
        with sqlite3.connect(self.database) as connection:
            row = connection.execute(
                "SELECT agent_card_revision FROM bcs_bots WHERE env='local' AND bot_uuid=?",
                (bot,)).fetchone()
        assert row is not None, f"missing Bot row {bot}"
        self.checks += 1
        return int(row[0])

    def legacy_binding_backfill(self, targets, before):
        data = envelope_data(self.backfill([bot for bot, _ in targets]))
        assert (data["total"], data["succeeded"], data["failed"]) == (3, 2, 1), data
        for item, (bot, accepted) in zip(data["items"], targets, strict=True):
            assert item["bot_id"] == bot and item["success"] is accepted, item
            after = legacy_affiliation_snapshot(self.database, bot)
            assert after == before[bot], "Card backfill must preserve raw affiliation/profile/binding"
            with sqlite3.connect(self.database) as connection:
                saved = connection.execute(
                    "SELECT agent_card,agent_card_revision FROM bcs_bots WHERE env='local' AND bot_uuid=?",
                    (bot,)).fetchone()
            if accepted:
                assert saved[1] == 1, saved
                expected = expected_template_card(bot, before[bot]["profile"]["name"],
                    "Historical binding", self.peer.runtime_base_url, self.peer.rpc_url)
                assert json.loads(saved[0]) == expected
                self.peer.wait_card(bot, lambda body: body["card"] == expected,
                    "Fuse v2 publication after binding-only backfill")
                if before[bot]["profile"]["provider_id"] is None:
                    self.ordinary_updates_preserve_card(bot, expected)
                    assert legacy_affiliation_snapshot(self.database, bot)["binding"] == before[bot]["binding"]
            else:
                assert item["code"] == "BOT_NOT_ACCESSIBLE", item
                assert saved == (None, 0), saved
            self.checks += 1

    def ordinary_updates_preserve_card(self, bot, expected, bot_token=None):
        with sqlite3.connect(self.database) as connection:
            before = connection.execute(
                "SELECT agent_card,agent_card_revision,provider_id,provider_bot_ref,connection_mode "
                "FROM bcs_bots WHERE env='local' AND bot_uuid=?", (bot,)).fetchone()
        assert before[2:4] == (None, None), before
        for flag in ({}, {"a2a_supported": False}):
            self.onboard(bot, name=expected["name"], summary="ordinary profile update", **flag)
        if bot_token:
            self.request("POST", "/bots/onboard", {
                "name": expected["name"], "summary": "ordinary Bot onboarding"}, bot_token=bot_token)
        with sqlite3.connect(self.database) as connection:
            after = connection.execute(
                "SELECT agent_card,agent_card_revision,provider_id,provider_bot_ref,connection_mode "
                "FROM bcs_bots WHERE env='local' AND bot_uuid=?", (bot,)).fetchone()
            info = connection.execute("SELECT bot_info FROM bcs_bots WHERE env='local' AND bot_uuid=?",
                (bot,)).fetchone()[0]
        assert after == before, "ordinary updates must not rewrite Card/revision or repair affiliation"
        assert json.loads(info)["summary"].startswith("ordinary"), info
        self.peer.wait_card(bot, lambda body: body["card"] == expected,
            "complete generated Card remains publishable after ordinary updates")
        self.checks += 1

    def unbound_bot_profile_updates(self):
        token = self.request("GET", "/register/token")["token"]
        query = urllib.parse.urlencode({"token": token, "bot-name": "Unbound Card Bot"})
        registered = self.request("POST", "/register?" + query, {})
        bot = registered["bot_uuid"]
        self.onboard(bot, name="Unbound Card Bot", summary="generated description", a2a_supported=True)
        expected = expected_template_card(bot, "Unbound Card Bot", "generated description",
            self.peer.runtime_base_url, self.peer.rpc_url)
        self.ordinary_updates_preserve_card(bot, expected, registered["bot_token"])

    def generated_registration_replays(self):
        # W-before-P: attach a real pre-existing Bot through the allow-listed
        # Provider path, keeping its runtime token and initialized authority.
        token = self.request("GET", "/register/token")["token"]
        query = urllib.parse.urlencode({"token": token, "bot-name": "Before Provider"})
        registered = self.request("POST", "/register?" + query, {})
        bot = registered["bot_uuid"]
        with sqlite3.connect(self.database) as connection:
            authority = connection.execute(
                "SELECT created_by,ownership_version FROM bcs_bots WHERE env='local' AND bot_uuid=?", (bot,)).fetchone()
        assert authority[1] > 0, "W-before-P fixture must already have authority"
        # The allow-listed HTTP contract derives bot_uuid from provider_bot_ref;
        # it does not accept a separate bot_uuid field.
        attached = self.provider_bot(bot, name="Attached Plugin",
            summary="First attachment", connection_mode="plugin", a2a_supported=True)
        assert attached == bot
        with sqlite3.connect(self.database) as connection:
            saved = connection.execute(
                "SELECT provider_id,connection_mode,created_by,ownership_version,agent_card FROM bcs_bots "
                "WHERE env='local' AND bot_uuid=?", (bot,)).fetchone()
        assert saved[:2] == (self.provider["provider_id"], "plugin"), saved
        assert saved[2:4] == authority, "attachment must not replace authority"
        assert json.loads(saved[4])["name"] == "Attached Plugin"
        self.assert_no_gateway_binding(bot, "W-before-P Plugin attachment")
        self.request("POST", "/bots/onboard", {"name": "Attached Plugin", "summary": "Token preserved"},
            bot_token=registered["bot_token"])
        self.peer.wait_card(bot, lambda body: body["card"]["name"] == "Attached Plugin",
            "Fuse v2 publication after first Plugin attachment")
        self.checks += 1

        for mode in ("gateway", "plugin"):
            reference = "replay-" + uuid.uuid4().hex
            name = mode + " replay original"
            shared = mode + " replay shared"
            bot = self.provider_bot(reference, name=name, summary="Original",
                connection_mode=mode, a2a_supported=True)
            peer = self.provider_bot("peer-" + uuid.uuid4().hex, name=shared, summary="Peer",
                connection_mode=mode, a2a_supported=True)
            assert self.provider_bot(reference, name=name, summary="Same name",
                connection_mode=mode, a2a_supported=True) == bot
            with sqlite3.connect(self.database) as connection:
                before = connection.execute(
                    "SELECT agent_card_revision FROM bcs_bots WHERE env='local' AND bot_uuid=?", (bot,)).fetchone()[0]
                peer_before = connection.execute(
                    "SELECT name,bot_info,agent_card,agent_card_revision FROM bcs_bots WHERE env='local' AND bot_uuid=?", (peer,)).fetchone()
            # Card generation updates the requested identity without adding a
            # display-name uniqueness check against another registered Bot.
            assert self.provider_bot(reference, name=shared, summary="Updated target",
                connection_mode=mode, a2a_supported=True) == bot
            expected = expected_template_card(bot, shared, "Updated target", self.peer.runtime_base_url, self.peer.rpc_url)
            with sqlite3.connect(self.database) as connection:
                after = connection.execute(
                    "SELECT name,agent_card,agent_card_revision FROM bcs_bots WHERE env='local' AND bot_uuid=?", (bot,)).fetchone()
                peer_after = connection.execute(
                    "SELECT name,bot_info,agent_card,agent_card_revision FROM bcs_bots WHERE env='local' AND bot_uuid=?", (peer,)).fetchone()
            assert after[0] == shared and json.loads(after[1]) == expected
            assert after[2] == before + 1
            assert peer_after == peer_before, "generated replay must not modify the same-named peer"
            self.peer.wait_card(bot, lambda body: body["card"] == expected,
                "Fuse v2 publication for the renamed target")
            peer_expected = expected_template_card(peer, shared, "Peer", self.peer.runtime_base_url, self.peer.rpc_url)
            self.peer.wait_card(peer, lambda body: body["card"] == peer_expected,
                "Fuse v2 keeps the same-named peer under its own identity")
            self.checks += 1

    def run(self, peer_base, legacy_targets, legacy_before):
        self.create_provider()
        self.legacy_binding_backfill(legacy_targets, legacy_before)
        self.unbound_bot_profile_updates()
        self.generated_registration_replays()

        # Old Provider profile route: false/omitted does not generate, true does.
        omitted = self.card_fixture("omitted-" + uuid.uuid4().hex,
            name="Omitted profile", summary="No explicit opt-in")
        self.onboard(omitted, name="Omitted profile", summary="No explicit opt-in")
        self.assert_no_card(omitted, "omitted flag must not generate a Card")

        false_bot = self.card_fixture("false-" + uuid.uuid4().hex,
            name="False profile", summary="Explicit false")
        self.onboard(false_bot, name="False profile", summary="Explicit false", a2a_supported=False)
        self.assert_no_card(false_bot, "false flag must not generate a Card")

        generated = self.card_fixture("generated-" + uuid.uuid4().hex,
            name="Generated profile", summary="", a2a_supported=True)
        self.assert_generated_card(generated, "Generated profile", "", "provider true generation")
        self.onboard(generated, name="Generated updated", summary="", a2a_supported=True)
        self.assert_generated_card(generated, "Generated updated", "", "onboard true update")

        # Explicit sources take priority even when the opt-in flag is true.
        inline_card = explicit_source_card("Inline source Card", peer_base + "/a2a/inline")
        inline = self.provider_bot("inline-" + uuid.uuid4().hex, name="Inline profile",
            summary="Ignored summary", a2a_supported=True, agent_card=inline_card)
        card = self.card(inline)
        assert card["agent_card"] == inline_card, "inline Card source must win over generation"
        assert card["agent_card_url"] is None
        self.checks += 1

        remote = self.provider_bot("remote-" + uuid.uuid4().hex, name="Remote profile",
            summary="Ignored remote summary", a2a_supported=True,
            agent_card_url=peer_base + REMOTE_CARD_PATH)
        card = self.card(remote)
        assert card["agent_card"] == self.peer.remote_card, "remote Card source must win over generation"
        assert card["agent_card_url"] == peer_base + REMOTE_CARD_PATH
        with self.peer.lock:
            assert self.peer.card_reads >= 1, "BCS must fetch agent_card_url"
        self.checks += 1

        # Provider-admin token is mandatory; reject an invalid bearer credential.
        self.request("POST", BACKFILL_PATH.format(provider_id=self.provider["provider_id"]), backfill_body([omitted]),
            bearer=uuid.uuid4().hex, status=401)

        # A valid admin token cannot select a different Provider via the path.
        before = self.revision(omitted)
        denied = self.request("POST", BACKFILL_PATH.format(provider_id="foreign-" + uuid.uuid4().hex),
            backfill_body([omitted]), bearer=self.admin_token, status=403)
        assert envelope_error_code(denied) == "PERMISSION_DENIED"
        assert self.revision(omitted) == before, "Provider mismatch must reject before writes"
        self.request("POST", "/api/v1/collaboration/a2a/agents/agent-card:backfill",
            backfill_body([omitted]), bearer=self.admin_token, status=404)

        # Backfill is Provider-admin only and commits visible public state.
        self.backfill([omitted], status=200)
        first_revision = self.revision(omitted)
        assert first_revision >= 1, "backfill must write the generated Card"
        self.assert_generated_card(omitted, "Omitted profile", "No explicit opt-in", "backfill generation")

        mixed_missing = "missing-" + uuid.uuid4().hex
        data = envelope_data(self.backfill([omitted, mixed_missing]))
        # The public HTTP response has no Fuse acknowledgement; DB is consecutive.
        assert data["total"] == 2 and data["succeeded"] == 1 and data["failed"] == 1
        assert [(item["bot_id"], item["success"], item.get("code"))
                for item in data["items"]] == [(omitted, True, None), (mixed_missing, False, "BOT_NOT_ACCESSIBLE")]
        second_revision = self.revision(omitted)
        assert second_revision > first_revision, "repeat backfill must revision every item"
        self.checks += 1

        invalid_ids = [omitted] + [f"oversize-{index}" for index in range(BACKFILL_LIMIT)]
        invalid = self.request("POST", BACKFILL_PATH.format(provider_id=self.provider["provider_id"]), {"bot_ids": invalid_ids},
            bearer=self.admin_token, status=400)
        assert envelope_error_code(invalid) == "INVALID_REQUEST"
        assert self.revision(omitted) == second_revision, "oversize batch must reject before writes"

        # A real Plugin registration over an allow-listed Provider has no gateway
        # binding.  Backfill must generate its Card without a store fixture.
        plugin = self.provider_bot("plugin-" + uuid.uuid4().hex,
            name="Allowlisted Plugin", summary="Backfilled Plugin profile",
            a2a_supported=False, connection_mode="plugin")
        self.assert_no_gateway_binding(plugin, "allow-listed Plugin registration")
        self.assert_no_card(plugin, "plugin registration without opt-in")
        data = envelope_data(self.backfill([plugin], status=200))
        assert data == {"total": 1, "succeeded": 1, "failed": 0,
            "items": [{"bot_id": plugin, "success": True}]}, \
            f"Plugin backfill response must report success: {data}"
        assert self.revision(plugin) >= 1, "Plugin backfill must write the generated Card"
        # Native single-Card management remains Gateway-only. Backfill must
        # not relax that admission just to make the generated document readable.
        path = f"{MANAGEMENT_PREFIX}/{urllib.parse.quote(plugin, safe='')}/agent-card"
        denied = self.request("GET", path,
            bearer=self.admin_token, status=404)
        assert envelope_error_code(denied) == "BOT_NOT_FOUND"
        expected_plugin_card = expected_template_card(plugin, "Allowlisted Plugin",
            "Backfilled Plugin profile", self.peer.runtime_base_url, self.peer.rpc_url)
        with sqlite3.connect(self.database) as connection:
            saved = connection.execute(
                "SELECT agent_card,connection_mode FROM bcs_bots WHERE env='local' AND bot_uuid=?",
                (plugin,)).fetchone()
        assert saved is not None and json.loads(saved[0]) == expected_plugin_card
        assert saved[1] == "plugin", "Backfill must not change Plugin delivery mode"
        self.checks += 1
        self.peer.wait_card(plugin, lambda body: body["card"] == expected_plugin_card,
            "Fuse v2 publish for backfilled Plugin Card")

        # The v2-only catalog receives the latest committed public Card.
        self.peer.wait_card(generated, lambda body: body["card"]["name"] == "Generated updated",
            "Fuse v2 publish for generated Card")

        # Standalone visibility/user-visibility/status changes must still republish.
        metadata_path = f"{MANAGEMENT_PREFIX}/{urllib.parse.quote(generated, safe='')}/agent-card/metadata"
        metadata = envelope_data(self.request("PATCH", metadata_path, {
            "status": "hidden", "visibility": "private", "user_visibility": "private",
        }, bearer=self.admin_token))
        assert [metadata["status"], metadata["visibility"], metadata["user_visibility"]] == [
            "hidden", "private", "private"]
        self.peer.wait_card(generated, lambda body: body["labels"] == {
            "status": ["hidden"], "visibility": ["private"], "user_visibility": ["private"],
        }, "Fuse v2 publish for standalone status changes")
        self.checks += 1
        with self.peer.lock:
            assert all(path.startswith("/api/v2/") for _, path, _ in self.peer.calls)

        print(f"AgentCard generation story: {self.checks} live HTTP assertions passed", flush=True)


def legacy_affiliation_snapshot(database, bot):
    fields = ("provider_id", "provider_bot_ref", "connection_mode", "name", "bot_info",
              "agent_card_url", "catalog_labels", "visibility", "status", "user_visibility")
    with sqlite3.connect(database) as connection:
        row = connection.execute(
            f"SELECT {','.join(fields)} FROM bcs_bots WHERE env='local' AND bot_uuid=?",
            (bot,)).fetchone()
        binding = connection.execute(
            "SELECT provider_id,provider_bot_ref,disabled FROM bcs_provider_bot_bindings "
            "WHERE env='local' AND bot_uuid=?", (bot,)).fetchone()
    assert row is not None and binding is not None
    return {"profile": dict(zip(fields, row, strict=True)), "binding": binding}


def prepare_legacy_affiliations(database, values):
    """Offline fixture only: preserve valid registrations' historical bindings."""
    with sqlite3.connect(database) as connection:
        for bot, blank in values:
            cursor = connection.execute(
                "UPDATE bcs_bots SET provider_id=?,provider_bot_ref=?,connection_mode=NULL "
                "WHERE env='local' AND bot_uuid=?", (blank, blank, bot))
            assert cursor.rowcount == 1, bot
    return {bot: legacy_affiliation_snapshot(database, bot) for bot, _ in values}


@contextmanager
def bcs_process(binary, root, config, peer, principal_key):
    path = root / "bcs-config.json"
    (root / "catalog-labels.toml").write_bytes(
        (Path(__file__).resolve().parents[2] / "configs/catalog-labels.toml").read_bytes())
    (root / "agent-card-template-local.toml").write_text(
        f'runtime_base_url = "{peer.runtime_base_url}"\nrpc_url = "{peer.rpc_url}"\n')
    path.write_text(json.dumps(config))
    env = {key: value for key, value in os.environ.items()
           if key.lower() not in {"http_proxy", "https_proxy", "all_proxy"}
           and key not in {"REAL_SERVER_ENV", "ALIPAY_APP_ENV"}}
    env.update(SERVER_ENV="local", BCS_DEBUG=env.get("BCS_DEBUG", "false"),
        NO_PROXY="127.0.0.1,localhost,::1",
        BCS_SECRET_BCN_GROUP_SESSION_WS_JWT=uuid.uuid4().hex,
        BCS_SECRET_FUSE_CATALOG=peer.credential)
    env = isolated_principal_env(env, key=principal_key)
    with (root / "server.log").open("w") as log:
        process = subprocess.Popen([binary, "-c", str(path)], cwd=root, env=env, stdout=log, stderr=log)
        try:
            def ready():
                assert process.poll() is None, "BCS exited during startup"
                try:
                    with urllib.request.urlopen(config["bcs_endpoint"] + "/health", timeout=2) as response:
                        return response.status == 200
                except (OSError, urllib.error.URLError):
                    return False
            eventually(ready, "BCS startup", timeout=30)
            yield
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGTERM)
                try:
                    process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    raise AssertionError("BCS shutdown timed out; coverage profile incomplete")
            assert process.returncode == 0, f"BCS exited with {process.returncode}"
            copy_endpoint_hits(root / "server.log")


def copy_endpoint_hits(source_log):
    """Expose only request-start/debug lines so isolated hits count in E2E coverage."""
    shared_log = os.environ.get("BCS_LOG")
    if not shared_log:
        return
    target = Path(shared_log)
    if not target.is_absolute():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with source_log.open("r", errors="replace") as source, target.open("a") as destination:
        for line in source:
            if "bcs_http_access:" in line or "[→BCS]" in line:
                destination.write(line)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True)
    args = parser.parse_args()
    binary = str(Path(args.binary).resolve())
    peer = CatalogAndPeer()
    with tempfile.TemporaryDirectory(prefix="bcs-agentcard-generation-") as directory, peer.serve() as peer_base:
        root = Path(directory)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        config = tomllib.loads((Path(__file__).resolve().parents[2] / "configs/bcs-config-local.toml").read_text())
        config.update(bind="127.0.0.1", port=port,
            bcs_endpoint=f"http://127.0.0.1:{port}", strict_container_validation=False,
            auth={"chain": ["local"], "allow_mock_headers": True},
            database={"type": "sqlite", "sqlite": {"path": str(root / "bcs.db")}}, llm={"type": "none"},
            bcsfuse={"enabled": True, "api_version": "v2", "url": peer_base,
                     "authorization_ref": "fuse-catalog", "sync_timeout_ms": 1000,
                     "sync_retry_base_ms": 10},
            allowed_switch_provider_ids=[])
        config["manifest"]["bundles"] = []
        config["secret"] = {"provider": "env", "providers": {"env": {"prefix": "BCS_SECRET_"}}}
        config["bots_base_dir"] = str(root / "bots")
        config["session_files"]["backend"] = {"data_dir": str(root / "files")}
        config["collaboration"]["templates"]["base_dir"] = str(root / "templates")
        config["security"]["outbound_url"]["allow_loopback"] = True
        principal_key = uuid.uuid4().hex
        owner = "agentcards" + uuid.uuid4().hex
        # Provider ids are generated by BCS.  Create one over real HTTP, then
        # restart the same isolated database with that id allow-listed so the
        # Plugin branch exercises the production admission gate without a fixture.
        with bcs_process(binary, root, config, peer, principal_key):
            initial = Story(config["bcs_endpoint"], owner, peer, root / "bcs.db")
            provider = initial.create_provider()
            legacy_null = initial.provider_bot("legacy-null-" + uuid.uuid4().hex,
                name="Legacy null affiliation", summary="Historical binding")
            legacy_empty = initial.provider_bot("legacy-empty-" + uuid.uuid4().hex,
                name="Legacy empty affiliation", summary="Historical binding")
            foreign = Story(config["bcs_endpoint"], owner, peer, root / "bcs.db")
            foreign.create_provider()
            legacy_foreign = foreign.provider_bot("legacy-foreign-" + uuid.uuid4().hex,
                name="Other Provider legacy affiliation", summary="Historical binding")
        # Only this stopped, temporary test database is altered to reproduce rows
        # written before canonical Bot Provider metadata existed.
        legacy_before = prepare_legacy_affiliations(root / "bcs.db",
            [(legacy_null, None), (legacy_empty, ""), (legacy_foreign, None)])
        legacy_targets = [(legacy_null, True), (legacy_empty, True), (legacy_foreign, False)]
        config["allowed_switch_provider_ids"] = [provider["provider_id"]]
        with bcs_process(binary, root, config, peer, principal_key):
            Story(config["bcs_endpoint"], owner, peer, root / "bcs.db",
                provider=provider).run(peer_base, legacy_targets, legacy_before)


if __name__ == "__main__":
    main()
