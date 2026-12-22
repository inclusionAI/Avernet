#!/usr/bin/env python3
"""Manage collaboration definitions and inspect live Runs through HTTP and bcs-cli."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
import uuid

from fixed_loop_story import bot_node, segment, workflow_history
from run_result_story import STORIES, IsolatedBcs, stop


def review_definition(name="Release checks", *, human=False):
    nodes = {"review": {**bot_node("Review"), "final_output": True}}
    if human:
        nodes["human"] = {
            "kind": "human_input", "display_name": "Human author", "instruction": "Submit a draft",
            "node_timeout_ms": 120000, "transitions": {"complete": {"targets": ["review"]}},
        }
    return {
        "name": name, "participants": {"owner": {"required": False}, "worker": {"required": True}},
        "runtime": {"kind": "state_machine", "state_machine": {"nodes": nodes}},
    }


def auth(bot):
    return {"Authorization": "Bearer " + bot["bot_runtime_token"]}


class CollaborationManagementStory(IsolatedBcs):
    def setUp(self):
        super().setUp()
        ready = self.work / "ready"
        mock = subprocess.Popen([sys.executable, "-B", STORIES / "http_provider_judge_mock.py", "--ready-file", ready],
                                cwd=self.work, stdout=subprocess.DEVNULL)
        self.addCleanup(stop, mock)
        self.story.args.mock_url = self.story.wait("local provider",
            lambda: ready.read_text().strip() if ready.exists() else "", bool)
        self.story.setup()
        self.driver = self.story.driver["bot_uuid"]
        self.worker = self.story.observer["bot_uuid"]
        self.bindings = ("--binding", "owner=" + self.driver, "--binding", "worker=" + self.worker)
        self.file = self.work / "review.yaml"
        self.file.write_text(json.dumps(review_definition()))

    def cli(self, *args, text=False, worker=False, error=""):
        caller = self.story.observer if worker else self.story.driver
        result = subprocess.run(
            [self.binary.with_name("bcs-cli"), "--url", self.story.args.base_url,
             "--no-json" if text else "--json", "collaboration", *args],
            cwd=self.work, env={**os.environ, "BCN_BOT_TOKEN": caller["bot_runtime_token"]},
            capture_output=True, text=True, timeout=30,
        )
        output = result.stdout + result.stderr
        self.assertFalse(any(bot["bot_runtime_token"] in output for bot in self.story.bots),
                         "CLI printed a Bot credential")
        self.assertEqual(result.returncode, 1 if error else 0, output)
        if error:
            self.assertIn(error, output)
            return
        return result.stdout if text else json.loads(result.stdout)

    def create_group(self):
        group = self.cli("create", self.file, "--driver", self.driver, *self.bindings, "--no-session")
        self.assertIsNone(group["session_id"])
        self.assertCountEqual(group["participants"], [self.driver, self.worker])
        self.group = "/groups/" + segment(group["id"])
        self.config_path = self.group + "/collaboration-definition"
        view = self.story.request(self.config_path)
        self.assertEqual(view["yaml_source"], "original")
        self.assertEqual(view["definition_yaml"], self.file.read_text())
        self.assertEqual(view["participant_bindings"]["worker"]["bot_ids"], [self.worker])
        self.assertEqual(view["default_definition"]["version"], 1)
        return view["default_definition"]

    def test_validate_bindings_create_list_and_delete(self):
        story = self.story
        self.file.write_text(json.dumps(dict(review_definition(), version=4)))
        self.cli("validate", self.file, text=True, error="FORBIDDEN_AUTHORING_FIELD $.version")
        self.cli("create", self.file, "--driver", self.driver, *self.bindings, error="FORBIDDEN_AUTHORING_FIELD")
        self.file.write_text(json.dumps(review_definition()))
        preview = self.cli("validate", self.file, text=True)
        for line in ("VALID", "Participants: 2", "Nodes: 1"):
            self.assertIn(line, preview)

        for args, reason in (
            (("--binding", "worker"), "expected ROLE=BOT_UUID"),
            (("--binding", "worker="), "role and bot UUID must not be empty"),
            (self.bindings * 2, "Duplicate --binding role"),
            ((*self.bindings, "--binding", "extra=" + self.driver), "undeclared participant role: extra"),
            (self.bindings[:2], "Missing --binding for participant role: worker"),
            (self.bindings[2:], "Driver bot must appear in at least one --binding"),
        ):
            with self.subTest(reason=reason):
                self.cli("create", self.file, "--driver", self.driver, *args, error=reason)
        self.assertEqual(story.request("/groups/my", headers=auth(story.driver))["total"], 0)
        created = self.cli("create", self.file, "--driver", self.driver, *self.bindings, text=True)
        [group] = story.request("/groups/my", headers=auth(story.driver))["items"]
        self.assertEqual(group["group_strategy"], "state_machine")
        path = "/groups/" + segment(group["group_id"])
        [session] = story.request(path + "/sessions")["items"]
        for value in (group["group_id"], self.driver, self.worker, session["session_id"]):
            self.assertIn(value, created)
        forbidden = story.request(path + "?bot_id=" + self.worker, method="DELETE",
                                  headers=auth(story.observer), status=403)
        self.assertEqual(forbidden["code"], "forbidden")
        deleted = story.request(path + "?bot_id=" + self.driver, method="DELETE", headers=auth(story.driver))
        self.assertTrue(deleted["deleted"])
        self.assertEqual(story.request("/groups/my", headers=auth(story.driver))["total"], 0)

    def test_invalid_edits_leave_the_current_version_and_bindings_intact(self):
        base = self.create_group()
        story = self.story
        before = story.request(self.config_path)
        edit = {"base_definition": base, "definition_yaml": self.file.read_text()}

        invalid_source = json.dumps(dict(review_definition(), version=7))
        response = story.request(self.config_path, {**edit, "definition_yaml": invalid_source},
                                 method="PATCH", status=400)
        self.assertEqual(response["code"], "bad_request")

        def binding(*ids, slot="worker", source="manual"):
            return {slot: {"source": source, "bot_ids": ids}}

        for bindings in (
            {}, binding(self.driver, slot="extra"), binding(self.worker, source="automatic"),
            binding(), binding(" "), binding(self.worker, self.worker), binding("outsider"),
            binding(self.driver, self.worker),
        ):
            with self.subTest(bindings=bindings):
                response = story.request(self.config_path, {**edit, "participant_bindings": bindings},
                                         method="PATCH", status=400)
                self.assertEqual(response["code"], "bad_request")
        for target, status, code in (
            (base, 400, "bad_request"),
            ({"id": "other", "version": 2}, 400, "bad_request"),
            (dict(base, version=2), 404, "not_found"),
        ):
            with self.subTest(target=target):
                response = story.post(self.config_path + "/upgrade", {
                    "base_definition": base, "target_definition": target,
                }, status=status)
                self.assertEqual(response["code"], code)
        self.assertEqual(story.request(self.config_path), before)

    def worker_send(self, session_id, index=0):
        def sends():
            return [row for row in self.story.captured() if row["body"].get("method") == "chat.send"
                    and row["body"].get("session_id") == session_id
                    and row["body"]["to_bot"]["provider_bot_ref"] == self.story.observer["provider_bot_ref"]]

        return self.story.wait("review assignment", sends, lambda rows: len(rows) > index)[index]

    def submit_draft(self, run_id, content):
        prompt = self.cli("query", "--run", run_id, "--pending", text=True)
        self.assertIn("Reply using --node human", prompt)
        self.assertIn("Submit a draft", prompt)
        reply = self.cli("respond", "--run", run_id, "--node", "human", "--content", content, text=True)
        self.assertIn("completed", reply)

    def wait_status(self, run_id, expected):
        self.story.wait(f"Run {run_id} to become {expected}",
                        lambda: self.story.request("/state-machine-runs/" + run_id)["run"]["status"],
                        lambda status: status == expected)

    def test_upgrade_json_definition_and_reopen_legacy_history(self):
        # A pre-migration Session has no persisted panel or output messages. Its
        # history must still use its own Run snapshot after a later group edit.
        stop(self.server)
        config = self.config.read_text()
        self.assertIn("persistence_enabled = true", config)
        self.config.write_text(config.replace("persistence_enabled = true", "persistence_enabled = false", 1))
        self.start_server()
        story = self.story
        base = self.create_group()
        target = dict(base, version=2)
        run = story.post(self.group + "/state-machine-runs", {
            "definition": {**review_definition("Author review", human=True), **target},
        }, status=202)["run"]
        rid, sid = run["run_id"], run["session_id"]
        path = "/state-machine-runs/" + rid
        story.request(path, headers={"X-Mock-User-Id": "002"}, status=403)
        self.assertEqual(story.request(self.config_path)["default_definition"], base)
        self.submit_draft(rid, "Release draft")
        story.callback(self.worker_send(sid), story.observer, "Editorial approval")
        self.wait_status(rid, "completed")

        # Publishing different content into an occupied version must fail.
        edit = {"base_definition": base, "definition_yaml": self.file.read_text()}
        conflict = story.request(self.config_path, edit, method="PATCH", status=409)
        self.assertEqual(conflict["code"], "conflict")
        upgrade = {"base_definition": base, "target_definition": target}
        view = story.post(self.config_path + "/upgrade", upgrade)
        self.assertEqual(view["default_definition"], target)
        self.assertEqual(view["yaml_source"], "generated_normalized")
        self.file.write_text(view["definition_yaml"])
        self.assertEqual(self.cli("validate", self.file)["summary"]["initial_nodes"], ["human"])
        stale = story.request(self.config_path, edit, method="PATCH", status=409)
        self.assertEqual(stale["code"], "conflict")
        edit["base_definition"] = target
        current = story.request(self.config_path, edit, method="PATCH")
        self.assertEqual(current["default_definition"], dict(base, version=3))
        self.assertEqual(current["definition_yaml"], edit["definition_yaml"])

        stop(self.server)
        self.start_server()
        self.assertEqual(story.request(self.config_path), current)
        self.assertEqual(story.request(path)["run"]["definition_version"], 2)
        messages = workflow_history(story.request("/sessions/" + segment(sid) + "/messages"), rid)
        events = [row["metadata"]["state_machine"]["event"] for row in messages]
        self.assertCountEqual(events, ["panel", "output", "output"])
        self.assertCountEqual([(row["role"], row["content"]) for row in messages
                               if row["metadata"]["state_machine"]["event"] == "output"],
                              [("user", "Release draft"), ("assistant", "Editorial approval")])

    def test_retry_failed_review_reuses_original_definition_and_session(self):
        story = self.story
        base = self.create_group()
        draft = review_definition("Manual review", human=True)
        run = story.post(self.group + "/state-machine-runs", {
            "definition": {**draft, "id": base["id"], "version": 2},
        }, status=202)["run"]
        rid, sid = run["run_id"], run["session_id"]
        path = "/state-machine-runs/" + rid
        self.submit_draft(rid, "First draft")
        request = self.worker_send(sid)
        response = story.wait("Provider failure", lambda: story.post("/bot/events", {
            "run_id": request["body"]["id"], "state": "error", "message": {"text": "review failed"},
        }, headers={"X-BCN-Provider-Id": story.provider["provider_id"], **auth(story.observer)}, status=(200, 409)),
            lambda body: body.get("error") != "transport_conflict")
        self.assertTrue(response["ok"])
        self.wait_status(rid, "failed")

        # The author can supply missing YAML for the exact JSON revision, then
        # change the group default without changing the already failed Run.
        source = "# Manual review\n" + json.dumps(draft)
        view = story.request(self.config_path, {
            "base_definition": base, "definition_yaml": source,
        }, method="PATCH")
        self.assertEqual(view["yaml_source"], "original")
        self.assertEqual(view["definition_yaml"], source)
        updated = story.request(self.config_path, {
            "base_definition": view["default_definition"], "definition_yaml": self.file.read_text(),
        }, method="PATCH")
        self.assertEqual(updated["default_definition"]["version"], 3)
        retry = path + "/reruns"
        story.post(retry, {}, status=400)
        created = story.request(retry, method="POST", status=201)
        self.assertFalse(created["idempotent_replay"])
        rerun = created["run"]
        self.assertEqual((rerun["rerun_of"], rerun["session_id"], rerun["definition_version"]), (rid, sid, 2))
        replay = story.request(retry, method="POST", status=200)
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replay["run"]["run_id"], rerun["run_id"])
        self.submit_draft(rerun["run_id"], "Revised draft")
        story.callback(self.worker_send(sid, 1), story.observer, "Accepted")
        self.wait_status(rerun["run_id"], "completed")
        self.assertEqual(story.request(path)["run"]["status"], "failed")

    def test_manager_can_verify_submission_and_read_private_cancellation(self):
        story = self.story
        group = story.post("/groups", {
            "driver_bot": self.driver, "group_strategy": "manager_worker",
            "participants": [{"bot_uuid": self.driver, "role": "manager"},
                             {"bot_uuid": self.worker, "role": "worker"}],
        })
        path = "/groups/" + segment(group["id"])
        view = story.request(path + "/collaboration-definition")
        self.assertEqual(view["yaml_source"], "no_definition")
        self.assertIsNone(view["default_definition"])
        sid = story.post(path + "/sessions", {"session_title": "Release review"})["session_id"]
        permission = ("permission", "--session", sid)
        self.assertIn("State-machine permission: ALLOWED", self.cli(*permission, text=True))
        denied = self.cli(*permission, worker=True)
        self.assertFalse(denied["allowed"])
        self.assertEqual(denied["reason_code"], "caller_not_group_owner")

        submission = str(uuid.uuid4())
        started = self.cli("run", self.file, "--session", sid, *self.bindings,
                           "--input", json.dumps({"submission_id": submission}),
                           "--panel-component", "test.review", "--panel-params", '{"name":"review"}',
                           "--panel-tab-id", "review", "--panel-tab-title", "Review",
                           "--panel-tab-closable", "true", text=True)
        active = self.cli(*permission)
        self.assertEqual(active["reason_code"], "state_machine_run_active")
        rid = active["active_run_id"]
        self.assertIn(rid, started)
        query = ("query", "--run", rid)
        receipt = json.loads(self.cli(*query, "--submission-id", submission, text=True))["run"]
        self.assertEqual((receipt["created_by"], receipt["run_id"], receipt["session_id"], receipt["group_id"]),
                         (self.driver, rid, sid, group["id"]))
        self.cli(*query, "--submission-id", submission, worker=True, error="403 Forbidden")
        self.cli(*query, "--submission-id", str(uuid.uuid4()), error="404 Not Found")
        self.assertIn("Node review · Review · running", self.cli(*query, "--graph", text=True))
        self.assertIn("Node review · - · running", self.cli(*query, "--node", "review", text=True))
        self.cli(*query, "--result", error="404 Not Found")
        cancelled = story.post("/state-machine-runs/" + rid + "/cancel",
                               {"reason": "private cancellation details"}, headers=auth(story.driver))
        self.assertEqual(cancelled["run"]["status"], "aborted")
        self.cli(*query, "--result", worker=True, error="403 Forbidden")
        result = json.loads(self.cli(*query, "--result", text=True))
        self.assertEqual((result["creator_bot_id"], result["run_id"], result["status"], result["reason"]),
                         (self.driver, rid, "aborted", "user_aborted"))
        self.assertNotIn("private cancellation details", json.dumps(result))
        self.assertTrue(self.cli(*permission)["allowed"])


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("BCS E2E assertions require Python without -O")
    unittest.main(verbosity=2)
