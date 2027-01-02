#!/usr/bin/env python3
"""Exercise Agent admission through the five live V1 write routes and SQLite."""
import argparse
from pathlib import Path
import tempfile
import uuid

from a2a_server_env import bcs_server, fixture_config
from a2a_story import Peer

API = "/api/v1/collaboration/a2a"
NAMED = "/providers/agent-save/bots"


def hook_calls(root, expected):
    """Check the attempts, including writes that deliberately bypass admission."""
    calls = []
    ids = []
    for line in (root / "server.log").read_text().splitlines():
        if line.startswith("agent-save-e2e "):
            _, trigger, base, candidate, request_id = line.split()
            assert int(candidate) == int(base) + 1
            calls.append((trigger, int(base)))
            ids.append(str(uuid.UUID(request_id)))
    assert calls == expected, (calls, expected)
    assert len(ids) == len(set(ids)), "independent submissions must have distinct IDs"
    return ids


def run_story(binary, root, peer):
    story, config, env = fixture_config(binary, root, "agentsaveowner")

    def server(mode):
        # Keep the same DB and provider across restarts, changing only the hook.
        return bcs_server(binary, story, root, config, env,
                          extra_args=("--agent-save-fixture", mode))

    def request(method, path, body=None, status=200):
        value = story.request(method, API + path, body, token=admin, status=status)
        assert value["code"] == status * 100 and value["request_id"]
        return value["data"] if status < 400 else value

    with server("allow"):
        story.request("POST", "/me/ensure-human", {})
        provider = story.request("POST", "/providers", {
            "slug": "agent-save", "name": "Agent save",
            "webhook_url": peer.base + "/webhook",
            "auth": {"mode": "static_bearer"}, "protocol_version": "2.0",
            "a2a": {"default_owner": story.owner},
        })
        admin = provider["provider_admin_token"]
        source = {"owners": [story.owner], "agent_card_url": peer.base + "/agent-card.json"}
        registered = request("POST", "/agents", dict(source, provider_bot_ref="card"), 201)
        bot = registered["bot_id"]
        card = f"/agents/{bot}/agent-card"
        control = f"/providers/{provider['provider_id']}/bots/{bot}/a2a"
        named = request("POST", NAMED, {
            "provider_bot_ref": "named", "owners": [story.owner], "agent_card": peer.card,
        }, 201)
        assert named["bot_id"] != bot and named["provider_bot_ref"] == "named"

        with peer.lock:
            peer.card["description"] = "Refreshed by URL"
        refreshed = request("POST", card + ":refresh", {})
        assert refreshed["agent_card"] == peer.card
        updated = request("PUT", card, {"visibility": "private"})
        assert updated["visibility"] == "private" and updated["agent_card"] == peer.card
        hidden = request("PATCH", card + "/metadata", {"status": "hidden"})
        assert hidden["status"] == "hidden"
        hook_calls(root, [("REGISTER", 0), ("REGISTER", 0), ("UPDATE", 1), ("UPDATE", 2)])
        online = request("PATCH", card + "/metadata", {"status": "online"})
        assert online["status"] == "online" and request("GET", card) == online
        hook_calls(root, [("REGISTER", 0), ("REGISTER", 0), ("UPDATE", 1),
                          ("UPDATE", 2), ("UPDATE", 4)])

    with server("reject"):
        invalid = dict(source, provider_bot_ref="bad-source", agent_card=peer.card)
        assert request("POST", "/agents", invalid, 422)["data"]["error_code"] == "CARD_SOURCE_INVALID"
        hook_calls(root, [])
        before = story.request("GET", control, token=admin)
        assert before["revision"] == 5
        with peer.lock:
            peer.card["description"] = "Must not be saved"
        errors = []
        for route, ref in (("/agents", "denied"), (NAMED, "denied-named")):
            body = {"provider_bot_ref": ref, "owners": [story.owner], "agent_card": peer.card}
            errors.append(request("POST", route, body, 422))
            assert not request("GET", "/agents?provider_bot_ref=" + ref)["items"]
        for method, path, body in (
            ("PUT", card, {"agent_card": peer.card}),
            ("PATCH", card + "/metadata", {"visibility": "protected"}),
            ("POST", card + ":refresh", {}),
        ):
            errors.append(request(method, path, body, 422))
            assert request("GET", card) == online
            assert story.request("GET", control, token=admin) == before
        ids = hook_calls(root, [("REGISTER", 0)] * 2 + [("UPDATE", 5)] * 3)
        for error, request_id in zip(errors, ids):
            assert error["data"]["error_code"] == "AGENT_REGISTRATION_RISK"
            assert request_id in error["message"]

    for revision, mode in enumerate(("timeout", "panic", "invalid-response"), start=5):
        with server(mode):
            changed = dict(peer.card, description="Persist after " + mode)
            saved = request("PUT", card, {"agent_card": changed})
            assert saved["agent_card"] == changed and request("GET", card) == saved
            assert story.request("GET", control, token=admin)["revision"] == revision + 1
            hook_calls(root, [("UPDATE", revision)])

    print(f"Agent before-save E2E: {story.checks} live HTTP checks passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    args = parser.parse_args()
    peer = Peer("JSONRPC")
    peer.start()
    try:
        with tempfile.TemporaryDirectory(prefix="bcs-agent-save-") as directory:
            run_story(str(args.binary.resolve()), Path(directory), peer)
    finally:
        peer.close()
