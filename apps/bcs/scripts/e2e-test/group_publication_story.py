#!/usr/bin/env python3
"""Verify group A2A publication through the real BCS, Gateway and Fuse routes."""
from __future__ import annotations
import argparse
import http.client
import json
import os
import shutil
import sqlite3
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from group_publication_fixture import (
    GroupPublicationFixture, StoryFailure, BCS_DIR, GATEWAY_DIR, U, Process, free_env, raw_http, urllib_json, STORY_SDK_MARKER,
)


class GroupPublicationStory(GroupPublicationFixture):
    def phase_switch(self) -> None:
        def provisioned_counts():
            return self.query("SELECT (SELECT COUNT(*) FROM bcs_groups), "
                              "(SELECT COUNT(*) FROM bcs_event_subscriptions)")

        before = provisioned_counts()
        refused = self.bcs_request("POST", "/groups", {
            "group_kind": "dm", "target_actor_id": self.bot, "supportA2A": True,
            "event_subscriptions": [{"name": "dm-events", "event_filters": ["group.*"],
                                     "sink": {"type": "webhook", "url": "https://sink.example.test/events"}}],
        }, status=400)
        self.step.that("support_a2a requires" in json.dumps(refused) and before == provisioned_counts(),
                       "DM opt-in with a subscription creates neither resource")
        self.create_group("a2a-story", label="公开协作群")
        refusal = self.patch_group("a2a-story", {"supportA2A": True}, status=400)
        self.step.that(
            "support_a2a requires a public normal collaboration group" in json.dumps(refusal),
            f"the private enablement refusal names the rule: {refusal}",
        )
        self.patch_group("a2a-story", {"visibility": "public"})
        status, _, card = urllib_json("GET", self.card_url("a2a-story"))
        self.step.that(
            status == 404 and card["error"]["details"][0]["reason"] == "GROUP_NOT_PUBLISHED",
            "public-but-unenabled keeps the Gateway card 404",
        )
        self.patch_group("a2a-story", {"supportA2A": True})
        status, _, card = urllib_json("GET", self.card_url("a2a-story"))
        self.step.that(status == 200, "a committed enable directly opens the public card")
        self.assert_public_card(card, "a2a-story")
        catalog = self.wait_for_catalog_card("a2a-story")
        business_card = dict(catalog["card"])
        self.step.that(business_card.pop("groupId") == "a2a-story" and business_card == card,
                       "the catalog and Gateway serve the same business card")
        self.step.that(
            catalog["resource_type"] == "group",
            f"the catalog entry is the Group resource: {catalog['resource_type']}",
        )
        self.step.that(
            catalog["card"]["supportedInterfaces"][0]["url"]
            == self.gateway_url + self.group_path("a2a-story"),
            f"the source card pairs with the public projection: {catalog['card']['supportedInterfaces']}",
        )
        self.step.that(
            "PUT" in self.fuse_methods("a2a-story"),
            "the existing queue PUT the group card to the catalog",
        )

    def phase_identity_separation(self) -> None:
        status, headers, card = urllib_json("GET", self.card_url("a2a-story"))
        self.step.that(status == 200, "anonymous clients read the Gateway card")
        self.assert_public_card(card, "a2a-story")
        self.step.that(
            headers.get("content-type") == "application/a2a+json"
            and headers.get("cache-control") == "no-store",
            f"the card GET honors Accept negotiation and is never stored: {headers}",
        )
        status, _, spoofed = urllib_json(
            "GET", self.card_url("a2a-story"), timeout=10, headers={"Accept": "application/json"}
        )
        self.step.that(status == 200, "a spoofed-Host request still reaches the real listener")
        status, _, spoofed = raw_http(
            "GET", "127.0.0.1", self.gateway_port,
            self.group_path("a2a-story", "/agent-card.json"),
            [("Host", "evil.example.test"), ("Accept", "application/json")],
        )
        spoofed = json.loads(spoofed)
        self.step.that(
            spoofed["supportedInterfaces"][0]["url"] == self.gateway_url + self.group_path("a2a-story"),
            "a tampered Host header cannot move the trusted public base",
        )
        for authorization in (None, "Bearer wrong-token"):
            headers_dict = {} if authorization is None else {"Authorization": authorization}
            status, _, payload = urllib_json(
                "GET",
                f"{self.fuse_url}/api/v2/agent-cards/a2a-story",
                headers=headers_dict,
            )
            self.step.that(
                status == 401,
                f"the catalog management interface refuses non-operator reads: {status} {payload}",
            )
        status, catalog = self.fuse_admin("GET", "a2a-story")
        self.step.that(status == 200, "the operator token reads the source card by the known ID")
        status, _, payload = urllib_json(
            "PATCH",
            f"{self.gateway_url}/openapi/v1/collaboration/groups/a2a-story",
            headers={"content-type": "application/json"},
            body={"supportA2A": False},
        )
        self.step.that(
            status in (401, 403),
            f"the V1 management plane still rejects anonymous writers: {status} {payload}",
        )

    def phase_zero_side_effects(self) -> None:
        baseline = self.sqlite_counts()
        status, headers, payload = self.call_send("a2a-story", "/message:send")
        self.step.that(
            status == 503
            and headers.get("content-type") in ("application/json", "application/a2a+json"),
            "the refused send answers JSON, never an opened SSE",
        )
        self.assert_error_contract(payload, 503, "GROUP_EXECUTION_NOT_CONFIGURED")
        for progress in (True, False):
            status, headers, payload = self.call_send("a2a-story", "/message:send", progress=progress)
            self.step.that(
                status == 503
                and headers.get("a2a-extensions", "").startswith("https://github.com/"),
                f"the explicit includeProgress={progress} arm answers the typed refusal",
            )
            self.assert_error_contract(payload, 503, "GROUP_EXECUTION_NOT_CONFIGURED")
        status, headers, payload = self.call_send("a2a-story", "/message:stream")
        self.step.that(
            status == 503 and headers.get("content-type") in ("application/json", "application/a2a+json"),
            "the stream family refuses before any SSE opens",
        )
        self.assert_error_contract(payload, 503, "GROUP_EXECUTION_NOT_CONFIGURED")
        rest_operations = [
            # (method, operation, query, body, header_carrier) - cancel rides
            # request-level metadata, its header copy would be a duplicate
            # carrier; the other three carry the caller in the single header.
            ("GET", "/tasks", "?pageSize=1", None, True),
            ("GET", "/tasks/story-task-1", "?historyLength=2", None, True),
            ("GET", "/tasks/task%3Asubscribe", "", None, True),
            ("POST", "/tasks/story-task-1:cancel", "", {
                "id": "story-task-1",
                "metadata": {U: {"caller": {"id": "order-service"}}},
            }, False),
            ("POST", "/tasks/story-task-1:subscribe", "", {"id": "story-task-1"}, True),
        ]
        for method, operation, query, body, header_carrier in rest_operations:
            status, headers, raw = self.call_with_header_params(
                "a2a-story", operation, method,
                query=query, body=body, header_carrier=header_carrier,
            )
            self.step.that(
                status == 503,
                f"{method} {operation}: HTTP {status}, expected 503: {raw[:400]!r}",
            )
            self.assert_error_contract(json.loads(raw), 503, "GROUP_EXECUTION_NOT_CONFIGURED")
        status, _, raw = self.call_with_header_params("a2a-story", "/tasks/task:subscribe", "GET")
        self.step.that(status == 400, "literal subscribe suffix is not part of a GetTask ID")
        self.assert_error_contract(json.loads(raw), 400, "INVALID_CALL_PARAMETERS")
        # Missing negotiation: never reaches the group entry.
        status, _, raw = self.call_with_header_params(
            "a2a-story", "/message:send", "POST",
            raw_headers=[
                ("Host", f"127.0.0.1:{self.gateway_port}"),
                ("a2a-version", "1.0"),
                ("content-type", "application/json"),
            ],
            body={"message": {"messageId": "story-unnegotiated", "role": "ROLE_USER", "parts": [{"text": "hello"}]},
                  "metadata": {U: {"caller": {"id": "order-service"}}}},
        )
        self.step.that(status == 400, f"a send without the extension negotiation answers 400: {raw[:200]}")
        self.assert_error_contract(json.loads(raw), 400, "EXTENSION_SUPPORT_REQUIRED")
        # Duplicate caller-parameter header lines: refused at the gateway
        # with typed body before any forwarding.
        status, _, raw = self.call_with_header_params(
            "a2a-story", "/message:send", "POST",
            raw_headers=[
                ("Host", f"127.0.0.1:{self.gateway_port}"),
                ("a2a-version", "1.0"),
                ("A2A-Extensions", U),
                ("content-type", "application/json"),
                ("BCS-Group-Caller-Params", '{"caller":{"id":"order-service"}}'),
                ("BCS-Group-Caller-Params", '{"caller":{"id":"order-service"}}'),
            ],
            body={"message": {"messageId": "story-duplicate", "role": "ROLE_USER", "parts": [{"text": "hello"}]},
                  "metadata": {U: {"caller": {"id": "order-service"}}}},
        )
        self.step.that(status == 400, f"duplicate caller headers answer 400: {raw[:200]}")
        self.assert_error_contract(json.loads(raw), 400, "INVALID_CALL_PARAMETERS")
        after = self.sqlite_counts()
        import re

        changed = {
            table: (baseline.get(table, 0), count)
            for table, count in after.items()
            if count != baseline.get(table, 0)
        }
        call_side = {
            table: delta for table, delta in changed.items()
            if re.search(r"session|task|inbox|dedup|message|queue|conversation|deliver", table)
        }
        self.step.that(
            not call_side,
            f"the typed refusals changed NO call-side tables (changed elsewhere: {sorted(changed)})",
        )

    def phase_protocol_contract(self) -> None:
        group = "a2a-story"
        for method, path in [("POST", "/tasks/sample/pushNotificationConfigs"),
                             ("GET", "/tasks/sample/pushNotificationConfigs"),
                             ("GET", "/tasks/sample/pushNotificationConfigs/config"),
                             ("DELETE", "/tasks/sample/pushNotificationConfigs/config")]:
            status, _, raw = self.call_with_header_params(group, path, method)
            self.step.that(status == 400, f"{method} {path} must return a capability error")
            self.assert_error_contract(json.loads(raw), status, "PUSH_NOTIFICATION_NOT_SUPPORTED")
        for query in ["?pageSize=oops", "?pageSize=0", "?pageSize=101", "?historyLength=-1",
                      "?includeArtifacts=later", "?status=UNKNOWN", "?statusTimestampAfter=yesterday",
                      "?pageToken=a&pageToken=b", "?%69ncludeProgress=false"]:
            status, _, raw = self.call_with_header_params(group, "/tasks", "GET", query=query)
            self.step.that(status == 400, f"invalid query accepted: {query}")
            self.assert_error_contract(json.loads(raw), status, "INVALID_CALL_PARAMETERS")
        base = self.gateway_url + self.group_path(group, "/message:send")
        headers = {"a2a-version": "1.0", "a2a-extensions": U, "content-type": "application/json"}
        for message_fields, config, reason in [
            ({"contextId": 22}, {}, "INVALID_CALL_PARAMETERS"),
            ({"taskId": {}}, {}, "INVALID_CALL_PARAMETERS"),
            ({"role": "OTHER"}, {}, "INVALID_CALL_PARAMETERS"),
            ({"parts": []}, {}, "INVALID_CALL_PARAMETERS"),
            ({"parts": [{"text": "a", "data": "b"}]}, {}, "INVALID_CALL_PARAMETERS"),
            ({}, {"historyLength": -1}, "INVALID_CALL_PARAMETERS"),
            ({}, {"returnImmediately": []}, "INVALID_CALL_PARAMETERS"),
            ({}, {"acceptedOutputModes": ["image/png"]}, "CONTENT_TYPE_NOT_SUPPORTED"),
            ({}, {"taskPushNotificationConfig": {}}, "PUSH_NOTIFICATION_NOT_SUPPORTED"),
        ]:
            message = {"messageId": "invalid", "role": "ROLE_USER", "parts": [{"text": "test"}], **message_fields}
            status, _, payload = urllib_json("POST", base, headers=headers, body={
                "message": message, "configuration": config, "metadata": {U: {"caller": {"id": "check"}}},
            })
            self.step.that(status == 400, f"invalid send returned {status}")
            self.assert_error_contract(payload, status, reason)

    def phase_accept_negotiation(self) -> None:
        excluded = "application/json;q=0, application/a2a+json;q=0, */*;q=1"
        body = {"message": {"messageId": "accept-probe", "role": "ROLE_USER", "parts": [{"text": "hi"}]},
                "metadata": {U: {"caller": {"id": "probe"}}}}
        for base in (self.bcs_url, self.gateway_url):
            group = base + self.group_path("a2a-story")
            for accept, media in [("application/json;q=0.1, application/*;q=1", "application/a2a+json"),
                                  ("application/a2a+json;q=0.1, application/*;q=1", "application/json"),
                                  ("application/*, application/a2a+json;q=0", "application/json"),
                                  (excluded, None), ("image/png", None)]:
                status, headers, payload = urllib_json("GET", group + "/agent-card.json", headers={"accept": accept})
                vary = {name.strip().lower() for name in headers.get("vary", "").split(",")}
                self.step.that("accept" in vary, f"Card varies by Accept: {vary}")
                if media is None:
                    self.step.that(status == 406, "Card refuses excluded types")
                    self.assert_error_contract(payload, 406, "CONTENT_TYPE_NOT_SUPPORTED")
                else:
                    self.step.that(status == 200 and headers["content-type"] == media, f"{accept} selects {media}")
            for op, accept, expected in [("send", excluded, 406), ("stream", excluded, 406),
                                         ("send", "image/png", 406), ("stream", excluded + ", text/event-stream", 503)]:
                status, _, payload = urllib_json("POST", group + "/message:" + op, body=body,
                    headers={"a2a-version": "1.0", "a2a-extensions": U, "content-type": "application/json", "accept": accept})
                self.step.that(status == expected, f"{op} with {accept} returned {status}")
                reason = "CONTENT_TYPE_NOT_SUPPORTED" if expected == 406 else "GROUP_EXECUTION_NOT_CONFIGURED"
                self.assert_error_contract(payload, expected, reason)

    def phase_fault_boundaries(self) -> None:
        # A corrupt snapshot is not a revoked card. The anonymous HTTP plane
        # distinguishes a dependency error from a legitimate withdrawal.
        group = "a2a-story"
        with sqlite3.connect(self.db_path) as db:
            for field, bad in [("status", "unknown"), ("record_status", "unknown"),
                               ("visibility", "unknown"), ("group_strategy", "unknown")]:
                (previous,) = db.execute(f"SELECT {field} FROM bcs_groups WHERE group_id=?", (group,)).fetchone()
                db.execute(f"UPDATE bcs_groups SET {field}=? WHERE group_id=?", (bad, group))
                db.commit()
                try:
                    status, _, body = urllib_json("GET", self.card_url(group))
                    self.step.that(status == 503, f"{field} corruption is not a 404")
                    self.assert_error_contract(body, 503, "PUBLICATION_UNAVAILABLE")
                    self.call_send_expect(group, "/message:send", 503, "PUBLICATION_UNAVAILABLE")
                finally:
                    db.execute(f"UPDATE bcs_groups SET {field}=? WHERE group_id=?", (previous, group))
                    db.commit()
        headers = {"a2a-version": "1.0", "a2a-extensions": U, "content-type": "application/json"}
        base = self.gateway_url + self.group_path(group)
        for caller in [{}, {"id": " "}, {"id": "x", "unknown": 2}, {"id": "x", "name": None}]:
            status, _, raw = self.call_with_header_params(group, "/tasks", "GET", raw_headers=[
                *headers.items(), ("bcs-group-caller-params", json.dumps({"caller": caller})),
            ])
            self.step.that(status == 400, "malformed caller rejected before task lookup")
            self.assert_error_contract(json.loads(raw), 400, "INVALID_CALL_PARAMETERS")
        for changes, expected, reason in [({"a2a-version": "0.3"}, 400, "VERSION_NOT_SUPPORTED"),
                                         ({"content-type": "text/html"}, 400, "CONTENT_TYPE_NOT_SUPPORTED"),
                                         ({"accept": "text/html"}, 406, "CONTENT_TYPE_NOT_SUPPORTED")]:
            status, _, body = urllib_json("POST", base + "/message:send", headers={**headers, **changes}, body={})
            self.step.that(status == expected, "transport rejection precedes the executor")
            self.assert_error_contract(body, expected, reason)
        status, _, body = urllib_json("GET", base + "/extendedAgentCard", headers=headers)
        self.step.that(status == 400, "unsupported extended card")
        self.assert_error_contract(body, 400, "UNSUPPORTED_OPERATION")

    def phase_disabled_entry_cleanup(self) -> None:
        # Same v2 target and base, but no HTTP publication surface after restart.
        config = json.loads(self.config_path.read_text())
        config["group_publication"]["enabled"] = False
        disabled = self.root / "bcs-config-disabled.json"
        disabled.write_text(json.dumps(config))
        group = "retire-after-restart"
        self.create_group(group, visibility="public")
        self.patch_group(group, {"supportA2A": True})
        self.wait_for_catalog_card(group)
        self.stop_bcs()
        self.start_bcs(disabled)
        self.bcs_request("DELETE", f"/groups/{group}?bot_id={self.bot}")
        self.wait_card_gone(group)
        self.step.that("DELETE" in self.fuse_methods(group), "a disabled entry still withdraws its own source")
        self.stop_bcs()
        self.start_bcs(self.config_path)

    def phase_toggles(self) -> None:
        receipt = self.patch_group("a2a-story", {"supportA2A": False})
        self.step.that(
            receipt.get("supportA2A") is False,
            f"the standalone withdrawal returns the bare receipt: {receipt}",
        )
        status, _, card = urllib_json("GET", self.card_url("a2a-story"))
        self.step.that(status == 404, "the card dies immediately after the withdrawal commit")
        self.call_send_expect("a2a-story", "/message:send", 404, "GROUP_NOT_PUBLISHED")
        self.wait_card_gone("a2a-story")
        self.step.that(
            "DELETE" in self.fuse_methods("a2a-story"),
            "the writer withdrew the owned card from the catalog",
        )
        self.patch_group("a2a-story", {"supportA2A": True})
        self.wait_for_catalog_card("a2a-story")
        status, _, card = urllib_json("GET", self.card_url("a2a-story"))
        self.step.that(status == 200, "the SAME id republishes after a fresh explicit enable")
        # public -> private with an explicit true is refused whole-write.
        self.patch_group("a2a-story", {"visibility": "private", "supportA2A": True}, status=400)
        self.patch_group("a2a-story", {"visibility": "private"})
        detail = self.bcs_request("GET", "/groups/a2a-story")
        self.step.that(
            detail.get("supportA2A") is False,
            f"turning private cleared the switch atomically: {detail.get('supportA2A')}",
        )
        status, _, card = urllib_json("GET", self.card_url("a2a-story"))
        self.step.that(status == 404, "a private group never answers its card URL")
        self.wait_card_gone("a2a-story")
        self.patch_group("a2a-story", {"visibility": "public"})
        status, _, card = urllib_json("GET", self.card_url("a2a-story"))
        self.step.that(
            status == 404,
            "going public again does NOT auto-enable: an explicit enable is required",
        )
        self.patch_group("a2a-story", {"supportA2A": True})
        self.wait_for_catalog_card("a2a-story")

        # Delete a published group, without disabling first. Its local row and
        # template are gone before the queue re-reads the ID and withdraws it.
        deleted_id = "delete-enabled"
        self.create_group(deleted_id, visibility="public")
        self.patch_group(deleted_id, {"supportA2A": True})
        self.wait_for_catalog_card(deleted_id)
        receipt = self.bcs_request("DELETE", f"/groups/{deleted_id}?bot_id={self.bot}")
        self.step.that(receipt["deleted"] is True, "management committed the group deletion")
        status, _, _ = urllib_json("GET", self.card_url(deleted_id))
        self.step.that(status == 404, "deleted group no longer has a Gateway card")
        self.wait_card_gone(deleted_id)
        self.step.that("DELETE" in self.fuse_methods(deleted_id), "Fuse withdrew the deleted group ID")

    def legacy_card_body(self, group_id: str, label: str) -> dict:
        return {
            "card": {
                "name": label,
                "groupId": group_id,
                "description": "旧的本地登记",
                "skills": [
                    {"id": "group.execute", "name": label, "description": "旧", "tags": ["chat"]}
                ],
                "supportedInterfaces": [
                    {
                        "url": f"local://groups/{group_id}",
                        "protocolBinding": "LOCAL",
                        "protocolVersion": "1.0",
                    }
                ],
                "capabilities": {
                    "streaming": False,
                    "extensions": [
                        {
                            "uri": "https://old.local/group",
                            "required": True,
                            "params": {"groupKind": {"kind": "legacy"}},
                        }
                    ],
                },
                "defaultInputModes": ["text/plain"],
                "defaultOutputModes": ["text/plain"],
                "params": {"groupKind": "chat"},
            },
            "resource_type": "group",
            "labels": {"visibility": ["public"], "status": ["legacy"]},
        }

    def phase_legacy_replacement(self) -> None:
        self.create_group("legacy-manager-worker", visibility="public", strategy="manager_worker",
                          label="旧经理工作群")
        state_machine_definition = f"""name: {self.owner} legacy group
participants:
  driver:
    bot_id: "{self.bot}"
    required: true
runtime:
  kind: state_machine
  state_machine:
    graph_mode: acyclic
    nodes:
      confirmation:
        display_name: Confirm
        kind: human_input
        node_timeout_ms: 600000
        instruction: Confirm the group card.
        transitions:
          complete:
            targets: [answer]
      answer:
        display_name: Answer
        kind: bot_task
        assignee:
          type: bot_binding
          binding: driver
        instruction: Return the answer.
        final_output: true
"""
        definitions = self.query("SELECT COUNT(*) FROM bcs_collaboration_definitions")
        for _ in range(2):
            rejected = self.bcs_request("POST", "/groups", {
                "id": "legacy.invalid", "visibility": "public", "supportA2A": True,
                "driver_bot": self.bot, "participants": [{"bot_uuid": self.bot}],
                "collaboration_definition_yaml": state_machine_definition,
            }, status=400)
            self.step.that("group_a2a_id_unsupported" in json.dumps(rejected), "explicit ID rejected")
        self.step.that(self.query("SELECT COUNT(*) FROM bcs_collaboration_definitions") == definitions,
                       "rejected FSM creates never persisted their generated definitions")
        self.create_group("legacy-state-machine", visibility="public", strategy="state_machine",
                          label="旧状态机群", definition_yaml=state_machine_definition)
        self.create_group("template-less-chat", visibility="public", strategy="chat", label="无模板群")
        for group_id, label in (
            ("legacy-manager-worker", "旧经理工作群"),
            ("legacy-state-machine", "旧状态机群"),
        ):
            code, seeded = self.fuse_admin("PUT", group_id, self.legacy_card_body(group_id, label))
            self.step.that(code == 202, f"seeded the old LOCAL card for {group_id}: {code} {seeded}")
            code, catalog = self.fuse_admin("GET", group_id)
            self.step.that(
                catalog["card"]["supportedInterfaces"][0]["protocolBinding"] == "LOCAL",
                f"the seeded card for {group_id} carries the legacy LOCAL binding",
            )
        self.patch_group("legacy-manager-worker", {"supportA2A": True})
        replaced = self.wait_for_catalog_card(
            "legacy-manager-worker",
            predicate=lambda catalog: catalog["card"]
            .get("supportedInterfaces", [{}])[0].get("protocolBinding") == "HTTP+JSON",
        )
        self.step.that(
            replaced["card"]["supportedInterfaces"][0]
            == {"url": self.gateway_url + self.group_path("legacy-manager-worker"),
                "protocolBinding": "HTTP+JSON", "protocolVersion": "1.0"},
            "the old ManagerWorker card was replaced under the SAME id with the HTTP binding",
        )
        self.step.that(
            replaced["card"].get("params") is None
            and replaced["card"].get("defaultInputModes") is not None,
            "the legacy residue fields are gone from the replaced card",
        )
        methods = self.fuse_methods("legacy-manager-worker")
        self.step.that(
            "DELETE" in methods and methods.count("PUT") >= 1,
            f"the residue replacement ran DELETE -> PUT on the target: {methods}",
        )
        self.patch_group("legacy-state-machine", {"supportA2A": True})
        state_card = self.wait_for_catalog_card(
            "legacy-state-machine",
            predicate=lambda catalog: catalog["card"]
            .get("supportedInterfaces", [{}])[0].get("protocolBinding") == "HTTP+JSON",
        )
        self.step.that(
            state_card["card"]["supportedInterfaces"][0]["protocolBinding"] == "HTTP+JSON",
            "the historical FSM card also ends on the HTTP binding",
        )
        status, _ = self.fuse_admin("GET", "template-less-chat")
        self.step.that(status == 404, "a template-less Chat group has no pre-existing card")
        self.patch_group("template-less-chat", {"supportA2A": True})
        chat_card = self.wait_for_catalog_card(
            "template-less-chat",
            predicate=lambda catalog: catalog["card"]
            .get("supportedInterfaces", [{}])[0].get("protocolBinding") == "HTTP+JSON",
        )
        self.step.that(
            chat_card["card"]["supportedInterfaces"][0]["url"]
            == self.gateway_url + self.group_path("template-less-chat"),
            "the template-less Chat group registered on the final binding",
        )
        self.step.that(
            "DELETE" not in self.fuse_methods("template-less-chat"),
            "a fresh registration never deleted anything",
        )
        # The admin-disabled switch pulls the owned historical FSM card.
        self.patch_group("legacy-state-machine", {"supportA2A": False})
        self.wait_card_gone("legacy-state-machine")
        self.step.that(
            "DELETE" in self.fuse_methods("legacy-state-machine"),
            "the admin-disabled switch withdrew the owned FSM card",
        )
        untouched = self.wait_for_catalog_card("legacy-manager-worker")
        self.step.that(
            untouched["labels"].get("visibility") == ["public"],
            "the labels of neighboring groups are unchanged",
        )

    def phase_two_direction_guard(self) -> None:
        """Group-vs-Agent ownership protection on the real writers."""
        self.create_group("collision-agent", visibility="public", strategy="chat")
        agent_card = {
            "card": {"name": "同名旧 Agent", "description": "another writer class's card"},
            "resource_type": "agent",
            "labels": {"status": ["online"], "visibility": ["public"]},
        }
        code, _ = self.fuse_admin("PUT", "collision-agent", agent_card)
        self.step.that(code == 202, "seeded the agent-class target card")
        self.patch_group("collision-agent", {"supportA2A": True})
        for _ in range(8):
            time.sleep(1.0)
        put_lines = [
            record for record in self.fuse_requests("collision-agent")
            if record["method"] == "PUT"
        ]
        self.step.that(
            len(put_lines) == 1,
            f"the group writer made ZERO additional PUTs against the agent-owned id: {put_lines}",
        )
        status, catalog = self.fuse_admin("GET", "collision-agent")
        self.step.that(
            status == 200 and catalog["card"] == agent_card["card"] and catalog["labels"] == agent_card["labels"],
            "the agent-class card is byte-identical after the group enablement attempts",
        )
        # Direction B: a group-owned id survives a late Bot cleanup notice.
        self.create_group("bot-collide-late", visibility="public", strategy="chat")
        self.patch_group("bot-collide-late", {"supportA2A": True})
        self.wait_for_catalog_card(
            "bot-collide-late",
            predicate=lambda catalog: catalog["card"]
            .get("supportedInterfaces", [{}])[0].get("protocolBinding") == "HTTP+JSON",
        )
        self.stop_bcs()
        clone = "bot-collide-late"
        connection = sqlite3.connect(self.db_path, timeout=15)
        try:
            columns = [row[1] for row in connection.execute("PRAGMA table_info(bcs_bots)").fetchall()]
            identity = [column for column in columns if column != "id" and column != "session_token"]
            connection.execute(
                f"INSERT INTO bcs_bots (bot_uuid, session_token, {', '.join(identity)}) "
                f"SELECT ?, ?, {', '.join(identity)} FROM bcs_bots WHERE bot_uuid = ?",
                (clone, f"late-cleanup-token-{uuid.uuid4().hex}", self.bot),
            )
            # Clone the creator ownership edges too, so the namesake Bot is a
            # legitimately owned record under the story's Human caller - the
            # deletion then travels the REAL authority + card-cleanup paths.
            connection.execute(
                "INSERT INTO bcs_actor_relations (from_id, to_id, env, kinds, allow, deny, is_creator) "
                "SELECT from_id, ?, env, kinds, allow, deny, is_creator "
                "FROM bcs_actor_relations WHERE to_id = ? AND is_creator = 1",
                (clone, self.bot),
            )
            connection.execute(
                "INSERT INTO bcs_actor_relations (from_id, to_id, env, kinds, allow, deny, is_creator) "
                "SELECT ?, to_id, env, kinds, allow, deny, 0 "
                "FROM bcs_actor_relations WHERE from_id = ? AND is_creator = 0",
                (clone, self.bot),
            )
            connection.execute(
                "INSERT INTO edge_grants (env, from_id, to_id, grant_kind, grant_ref_id, rules, "
                "status, originator_policy_type, originator_policy_data) "
                "SELECT env, from_id, ?, grant_kind, grant_ref_id, rules, status, "
                "originator_policy_type, originator_policy_data "
                "FROM edge_grants WHERE to_id = ? AND grant_kind = 'owner' AND status = 'approved'",
                (clone, self.bot),
            )
            connection.commit()
        except sqlite3.Error:
            connection.close()
            raise
        finally:
            connection.close()
        self.start_bcs(self.config_path)
        # Let the replacement registration settle, then let a late cleanup
        # notice for the id travel the real agent writer.
        time.sleep(2.0)
        self.bcs_request("DELETE", f"/bots/{clone}")
        time.sleep(4.0)
        methods = self.fuse_methods("bot-collide-late")
        self.step.that(
            "DELETE" not in methods[methods.index("PUT") + 1:],
            f"the late agent cleanup notice NEVER deleted the group-owned card: {methods}",
        )
        status, catalog = self.fuse_admin("GET", "bot-collide-late")
        self.step.that(
            status == 200
            and catalog["card"]["supportedInterfaces"][0]["protocolBinding"] == "HTTP+JSON",
            "the group-owned card is still serving after the late agent cleanup",
        )

    def phase_unsupported_id(self) -> None:
        self.create_group("legacy.old.id", visibility="public", strategy="chat")
        refusal = self.patch_group("legacy.old.id", {"supportA2A": True}, status=400)
        self.step.that(
            "group_a2a_id_unsupported" in json.dumps(refusal),
            f"the unqualified-ID enablement names group_a2a_id_unsupported: {refusal}",
        )
        time.sleep(1.5)
        self.step.that(
            not [
                record for record in self.fuse_requests("legacy.old.id")
                if record["method"] in ("PUT", "DELETE")
            ],
            "no catalog WRITE ever named the unqualified ID (read probes only)",
        )
        status, _, payload = urllib_json("GET", self.card_url("legacy.old.id"))
        self.step.that(status == 404, "an unqualified ID never serves a card URL")

    def phase_sdk_leg(self) -> None:
        env = free_env()
        env.update(
            {
                "GROUP_PUBLICATION_STORY_CARD_URL": self.card_url("a2a-story"),
                "GROUP_PUBLICATION_STORY_GROUP_ID": "a2a-story",
                "GROUP_PUBLICATION_STORY_GATEWAY_BASE": self.gateway_url,
            }
        )
        result = subprocess.run(
            [str(self.binary.with_name("bcs-caller-e2e")), "--group-publication-sdk"],
            cwd=BCS_DIR, env=env, capture_output=True, text=True, timeout=120,
        )
        self.step.that(
            result.returncode == 0,
            f"the story SDK leg failed:\n{result.stdout[-2500:]}\n{result.stderr[-3500:]}",
        )
        self.step.that(
            STORY_SDK_MARKER in result.stdout,
            "the story SDK leg printed its PASS marker",
        )

    def phase_gateway_py_leg(self) -> None:
        env = free_env()
        env.update(
            {
                "GROUP_PUBLICATION_STORY_GATEWAY": self.gateway_url,
                "GROUP_PUBLICATION_STORY_GROUP_ID": "a2a-story",
            }
        )
        result = subprocess.run(
            [
                "uv", "run", "pytest", "-q",
                "tests/integration/test_live_bcs_forwarding.py",
                "-k", "group_publication_story",
            ],
            cwd=GATEWAY_DIR, env=env, capture_output=True, text=True, timeout=300,
        )
        self.step.that(
            result.returncode == 0,
            f"the gateway story tests failed:\n{result.stdout[-2500:]}\n{result.stderr[-1500:]}",
        )
        self.step.that(
            "1 passed" in result.stdout or "passed" in result.stdout,
            f"the gateway story tests actually ran (not skipped): {result.stdout[-300:]}",
        )

    def phase_gateway_is_the_path(self) -> None:
        gateways = [process for process in self.processes if process.name == "gateway"]
        gateway = gateways[-1]
        gateway.stop()
        self.processes.remove(gateway)
        try:
            urllib_json("GET", self.card_url("a2a-story"), timeout=3)
            reached = True
        except (OSError, urllib.error.URLError):
            reached = False
        self.step.that(
            not reached,
            "killing the listener severs the card read while BCS itself stays healthy",
        )
        replacement = Process(
            "gateway", gateway.command, gateway.cwd, gateway.env, self.root / "gateway.log"
        )
        self.spawn(replacement)
        self.wait_http(f"{self.gateway_url}/health", 40)
        status, _, card = urllib_json("GET", self.card_url("a2a-story"))
        self.step.that(status == 200, "the restarted Gateway serves the published card again")

    def generate_tls_material(self) -> Path:
        directory = self.root / "tls"
        if not directory.exists():
            directory.mkdir()
        else:
            return directory

        def run(*arguments: str) -> None:
            subprocess.run(arguments, capture_output=True, text=True, check=True)

        # OpenSSL 1.1.1k's `req -x509` already writes
        # basicConstraints=CA:TRUE; adding it again via -addext duplicates
        # the extension and the anchor then fails chain verification.
        run(
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
            "-keyout", str(directory / "ca.key"), "-out", str(directory / "ca.crt"),
            "-subj", "/CN=group-a2a-story-ca",
        )
        run("openssl", "genrsa", "-out", str(directory / "gateway.key"), "2048")
        run(
            "openssl", "req", "-new", "-key", str(directory / "gateway.key"),
            "-out", str(directory / "gateway.csr"), "-subj", "/CN=127.0.0.1",
        )
        (directory / "ext.cnf").write_text("subjectAltName=IP:127.0.0.1\n")
        run(
            "openssl", "x509", "-req", "-in", str(directory / "gateway.csr"),
            "-CA", str(directory / "ca.crt"), "-CAkey", str(directory / "ca.key"),
            "-CAcreateserial", "-out", str(directory / "gateway.crt"), "-days", "2",
            "-extfile", str(directory / "ext.cnf"),
        )
        return directory

    def tls_context(self) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(str(self.tls_directory / "ca.crt"))
        return context

    def tls_request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        raw_headers: list[tuple[str, str]] | None = None,
    ):
        connection = http.client.HTTPSConnection(
            "127.0.0.1", self.tls_port, context=self.tls_context(), timeout=10
        )
        try:
            connection.putrequest(method, path)
            for name, value in raw_headers or []:
                connection.putheader(name, value)
            if body is not None:
                connection.putheader("Content-Length", str(len(body)))
            connection.endheaders(body)
            response = connection.getresponse()
            payload = response.read()
            return response.status, dict((k.lower(), v) for k, v in response.getheaders()), payload
        finally:
            connection.close()

    def phase_base_switch_and_tls(self) -> None:
        self.tls_directory = self.generate_tls_material()
        self.start_gateway(self.gateway_config_path, tls=True)
        stop = time.monotonic() + 15
        while time.monotonic() < stop:
            try:
                status, _, payload = self.tls_request("GET", "/health")
                self.step.that(status == 200, "the TLS Gateway answered /health")
                break
            except OSError:
                time.sleep(0.5)
        else:
            raise StoryFailure("the TLS Gateway never completed a verified handshake")
        # Drain the old card under its old public address before changing the base.
        self.patch_group("a2a-story", {"supportA2A": False})
        self.wait_card_gone("a2a-story")
        self.stop_bcs()
        config = json.loads(self.config_path.read_text())
        config["group_publication"]["public_base_url"] = self.tls_url
        self.config_path.write_text(json.dumps(config))
        self.start_bcs(self.config_path)
        self.patch_group("a2a-story", {"supportA2A": True})
        deadline = time.monotonic() + 25
        card = None
        while time.monotonic() < deadline:
            status, _, card = urllib_json("GET", self.card_url("a2a-story"))
            if status == 200 and card["supportedInterfaces"][0]["url"] == self.tls_url + self.group_path("a2a-story"):
                break
            time.sleep(0.4)
        else:
            raise StoryFailure(
                f"the public base never switched: {card and card.get('supportedInterfaces')}"
            )
        self.assert_public_card(card, "a2a-story", base=self.tls_url)
        # The anonymous CA-trusting client reads the card through the
        # TLS-terminated Gateway listener.
        status, _, payload = self.tls_request(
            "GET", self.group_path("a2a-story", "/agent-card.json"),
            raw_headers=[("Accept", "application/json")],
        )
        self.step.that(status == 200, f"the TLS listener serves the card: {payload[:200]}")
        self.assert_public_card(json.loads(payload), "a2a-story", base=self.tls_url)
        metadata = {U: {"caller": {"id": "order-service", "name": "订单服务"}}}
        status, _, payload = self.tls_request(
            "POST", self.group_path("a2a-story", "/message:send"),
            body=json.dumps(
                {
                    "message": {"messageId": "story-tls-round", "role": "ROLE_USER",
                                "parts": [{"text": "下单"}]},
                    "metadata": metadata,
                }
            ).encode(),
            raw_headers=[
                ("Content-Type", "application/json"),
                ("A2A-Version", "1.0"),
                ("A2A-Extensions", U),
            ],
        )
        self.step.that(status == 503, "the typed refusal travels the TLS-terminated path")
        self.assert_error_contract(json.loads(payload), 503, "GROUP_EXECUTION_NOT_CONFIGURED")
        self.wait_for_catalog_card("a2a-story", predicate=lambda source:
            source["card"]["supportedInterfaces"][0]["url"] == self.tls_url + self.group_path("a2a-story"))

    def phase_production_profile_rejections(self) -> None:
        config = json.loads(self.config_path.read_text())
        config["group_publication"]["documentation_url"] = "https://gateway.example.test/docs/group-a2a"
        for base, message in [
            (self.gateway_url, "must be https outside local/development"),
            ("https://127.0.0.1:9443", "external address outside local/development"),
        ]:
            production = json.loads(json.dumps(config))
            production["group_publication"]["public_base_url"] = base
            path = self.root / f"bcs-config-prod-{len(message)}.json"
            path.write_text(json.dumps(production))
            env = free_env()
            env["SERVER_ENV"] = "prod"
            result = subprocess.run(
                [str(self.binary), "-c", str(path)],
                cwd=self.root, env=env, capture_output=True, text=True, timeout=90,
            )
            output = result.stdout + result.stderr
            self.step.that(
                result.returncode != 0 and "group_publication.public_base_url" in output,
                f"the production profile rejects {base} at startup: {output[-400:]}",
            )

    # ------------------------------------------------------------------
    # full run
    # ------------------------------------------------------------------

    def run(self) -> None:
        print("== group A2A publication story ==", flush=True)
        self.step.that(self.binary.exists(), f"BCS binary exists: {self.binary}")

        self.spawn(self.fuse_fixture_process())
        self.wait_http(f"{self.fuse_url}/health", 60)
        self.gateway_config_path = self.write_gateway_config()
        self.config_path = self.write_bcs_config(self.gateway_url)
        self.start_gateway(self.gateway_config_path, tls=False)
        self.wait_http(f"{self.gateway_url}/health", 90)
        self.start_bcs(self.config_path)

        self.ensure_identity()
        self.phase_switch()
        print(f"[ok] switch + catalog notification ({self.step.checks} checks)", flush=True)
        self.phase_identity_separation()
        print(f"[ok] identity separation ({self.step.checks} checks)", flush=True)
        self.phase_zero_side_effects()
        print(f"[ok] zero-side-effect typed refusals ({self.step.checks} checks)", flush=True)
        self.phase_protocol_contract()
        self.phase_accept_negotiation()
        self.phase_fault_boundaries()
        self.phase_disabled_entry_cleanup()
        self.phase_toggles()
        print(f"[ok] independent toggles ({self.step.checks} checks)", flush=True)
        self.phase_legacy_replacement()
        print(f"[ok] legacy swap + template-less registration ({self.step.checks} checks)", flush=True)
        self.phase_two_direction_guard()
        print(f"[ok] cross-class ownership guard ({self.step.checks} checks)", flush=True)
        self.phase_unsupported_id()
        print(f"[ok] unqualified-ID enablement refused ({self.step.checks} checks)", flush=True)
        self.phase_sdk_leg()
        print(f"[ok] SDK legs through the real Gateway ({self.step.checks} checks)", flush=True)
        self.phase_gateway_py_leg()
        print(f"[ok] gateway test legs ({self.step.checks} checks)", flush=True)
        self.phase_gateway_is_the_path()
        print(f"[ok] gateway-is-the-path proof ({self.step.checks} checks)", flush=True)
        self.phase_base_switch_and_tls()
        print(f"[ok] base switch + TLS-terminated leg ({self.step.checks} checks)", flush=True)
        self.phase_production_profile_rejections()
        print(f"[ok] production profile base rejections ({self.step.checks} checks)", flush=True)

        print(f"GROUP_PUBLICATION_STORY=PASS checks={self.step.checks}", flush=True)

    def cleanup(self) -> None:
        self.stop_all()
        if self.keep or os.environ.get("GROUP_PUBLICATION_STORY_KEEP"):
            print(f"story workdir kept: {self.root}", file=sys.stderr)
        else:
            shutil.rmtree(self.root, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default=str(BCS_DIR / "target/debug/bcs"))
    parser.add_argument("--keep", action="store_true", help="keep the temp workdir")
    arguments = parser.parse_args()
    # Resolve both binaries to absolute paths: the story spawns BCS with a
    # temporary working directory, and a relative executable would be
    # resolved against that directory instead of the harness's.
    story = GroupPublicationStory(
        Path(arguments.binary).resolve(), arguments.keep
    )
    try:
        story.run()
    except BaseException:
        for name in ("bcs.log", "gateway.log", "gateway-tls.log", "fuse-fixture.log"):
            path = story.root / name
            if path.exists():
                print(f"---- {name} tail ----", file=sys.stderr)
                print(path.read_text().splitlines()[-50:], file=sys.stderr)
        raise
    finally:
        story.cleanup()


if __name__ == "__main__":
    main()
