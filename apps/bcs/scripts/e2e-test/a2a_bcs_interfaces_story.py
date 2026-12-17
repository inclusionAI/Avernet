#!/usr/bin/env python3
"""BCS's own A2A interfaces on stored Cards, against a real restarted BCS."""
import argparse
import copy
from pathlib import Path
import sys
import tempfile
import uuid

from a2a_chat_gateway_story import run_gateway_story
from a2a_story import Peer
from a2a_server_env import bcs_server, fixture_config

ACTIVE = "https://bcs.example.test/a2a/agents/{bot_id}"
MESH = "grpc://bcs-mesh.example.test:9000"
RETIRED = "https://old-bcs.example.test/a2a/{bot_id}"
RECONCILE = "/admin/a2a/card-bcs-interfaces:reconcile"


def bcs_interfaces(bot_id):
    return [{"url": ACTIVE.format(bot_id=bot_id), "protocolBinding": "JSONRPC", "protocolVersion": "1.0"},
            {"url": MESH, "protocolBinding": "GRPC", "protocolVersion": "1.0", "tenant": bot_id}]


def run_story(binary, root):
    peer = Peer("JSONRPC")
    business = copy.deepcopy(peer.card["supportedInterfaces"][0])
    story, config, env = fixture_config(binary, root, "a2abcsinterfacesowner")
    peer.start()
    try:
        # Disabled policy: Cards are stored exactly as declared, including a
        # retired BCS address left over from an earlier deployment.
        with bcs_server(binary, story, root, config, env):
            story.request("POST", "/me/ensure-human", {})
            provider = story.request("POST", "/providers", {
                "slug": "bcs-interfaces-provider", "name": "A2A BCS interfaces",
                "webhook_url": peer.base + "/legacy-webhook-must-not-be-used",
                "auth": {"mode": "static_bearer"}, "protocol_version": "2.0",
            })
            peer.bearer = provider["bcs_to_provider_token"]
            admin = provider["provider_admin_token"]
            legacy = story.request("POST", "/a2a/agents", {
                "provider_bot_ref": "legacy", "owners": [story.owner], "agent_card": peer.card,
            }, token=admin, status=201)["bot_id"]
            control = "/a2a/agents/" + legacy + "/agent-card"
            stale = copy.deepcopy(peer.card)
            stale["supportedInterfaces"] = [business,
                {"url": RETIRED.format(bot_id=legacy), "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}]
            assert story.request("PUT", control, {"agent_card": stale}, token=admin)["agent_card"] == stale
            empty = story.request("POST", RECONCILE, {})
            assert empty["rewritten"] == 0 and empty["failed"] == [], empty

        config["a2a_card_bcs_interfaces"] = {
            "active": [{"url": ACTIVE, "protocol_binding": "JSONRPC", "protocol_version": "1.0"},
                       {"url": MESH, "protocol_binding": "GRPC", "protocol_version": "1.0", "tenant": "{bot_id}"}],
            "previous": [{"url": RETIRED, "protocol_binding": "JSONRPC", "protocol_version": "1.0"}],
        }
        with bcs_server(binary, story, root, config, env):
            # The stored Card keeps its revision until an explicit reconcile.
            assert story.request("GET", control, token=admin)["agent_card"] == stale
            page = story.request("POST", RECONCILE, {"after": None, "limit": 100})
            assert page["processed"] >= 1 and page["rewritten"] >= 1, page
            assert page["conflicts"] == 0 and page["failed"] == [], page
            stored = story.request("GET", control, token=admin)["agent_card"]
            assert stored["supportedInterfaces"] == bcs_interfaces(legacy) + [business], stored
            assert {key: value for key, value in stored.items() if key != "supportedInterfaces"} == \
                {key: value for key, value in stale.items() if key != "supportedInterfaces"}
            again = story.request("POST", RECONCILE, {})
            assert again["rewritten"] == 0 and again["unchanged"] >= 1 and again["failed"] == [], again

            # Card updates and new registrations store BCS's interfaces first.
            renamed = copy.deepcopy(stale)
            renamed["name"] = "Renamed BCS interfaces"
            updated = story.request("PUT", control, {"agent_card": renamed}, token=admin)["agent_card"]
            assert updated["name"] == renamed["name"]
            assert updated["supportedInterfaces"] == bcs_interfaces(legacy) + [business], updated
            only_bcs = copy.deepcopy(renamed)
            only_bcs["supportedInterfaces"] = bcs_interfaces(legacy)
            rejected = story.request("PUT", control, {"agent_card": only_bcs}, token=admin, status=422)
            # Admission finds no business route before normalize runs.
            assert rejected["error"]["code"] == "CARD_ADDRESS_REJECTED", rejected
            inline = story.request("POST", "/a2a/agents", {
                "provider_bot_ref": "inline", "owners": [story.owner], "agent_card": peer.card,
            }, token=admin, status=201)
            assert inline["agent_card"]["supportedInterfaces"] == bcs_interfaces(inline["bot_id"]) + [business]

            # A fetched Card listing a BCS address first is admitted through its
            # business interface; BCS never probes its own address.
            peer.card["supportedInterfaces"] = bcs_interfaces(legacy) + [business]
            fetched = story.request("POST", "/a2a/agents", {
                "provider_bot_ref": "fetched", "owners": [story.owner],
                "agent_card_url": peer.base + "/agent-card.json",
            }, token=admin, status=201)
            interfaces = fetched["agent_card"]["supportedInterfaces"]
            assert interfaces[:2] == bcs_interfaces(fetched["bot_id"]), interfaces
            assert business in interfaces
    finally:
        peer.close()
    print(f"A2A BCS interfaces E2E: {story.checks} live boundary checks passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="bcs-a2a-bcs-interfaces-") as directory:
        run_story(str(args.binary.resolve()), Path(directory))
    # The Linux TLS verifier accepts the fixture's process-local CA.
    if sys.platform.startswith("linux"):
        for storage in ("persistent", "memory"):
            with tempfile.TemporaryDirectory(prefix="bcs-a2a-chat-gateway-") as directory:
                run_gateway_story(str(args.binary.resolve()), Path(directory), storage)
