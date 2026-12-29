#!/usr/bin/env python3
"""Exercise private abnormal Run results through real HTTP and delivery queues."""

from __future__ import annotations

import argparse
import json
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

from fixed_loop_story import bot_node, segment
from result_queue_story import ResultQueueStory


class RunFailureStory(ResultQueueStory):
    def result(self, run_id, bot=None, status=200):
        bot = bot or self.driver
        return self.request("/state-machine-runs/" + segment(run_id) + "/result",
                            headers={"Authorization": "Bearer " + bot["bot_runtime_token"]},
                            status=status)

    def node_requests(self, prefix="smnode-"):
        return [row for row in self.captured()
                if row["body"].get("method") == "chat.send"
                and row["body"]["session_id"] == self.session_id
                and row["body"].get("id", "").startswith(prefix)]

    def private_results(self):
        # The same Bot receives normal node tasks. Only parse the result envelope,
        # after any group context prefix, and check its actual Provider recipient.
        results = []
        for row in self.captured():
            body = row["body"]
            if body.get("method") not in ("chat.send", "chat.inject") or body["session_id"] != self.session_id:
                continue
            for block in body["message"]["content"]:
                _, header, payload = block.get("text", "").partition("[State Machine Run Result]\n")
                if not header:
                    continue
                assert body["method"] == "chat.send", "Private result was injected"
                assert body["to_bot"]["provider_id"] == self.provider["provider_id"]
                assert body["to_bot"]["provider_bot_ref"] == self.driver["provider_bot_ref"]
                results.append((json.loads(payload)["run_id"], row))
        return results

    def open_store(self):
        uri = self.args.sqlite.resolve().as_uri() + "?mode=ro"
        return closing(sqlite3.connect(uri, uri=True))

    def wait_for_ignored_final(self, child_id, request_id):
        # POST /bot/events may acknowledge a callback before it has been processed.
        with self.open_store() as db:
            def ignored():
                rows = db.execute(
                    "SELECT payload_json FROM bcs_collaboration_events "
                    "WHERE state_machine_run_id=? AND node_id='prepare' AND attempt=0 "
                    "AND event_type='state_machine.node.event_ignored'", (child_id,)
                )
                for (payload,) in rows:
                    event = json.loads(payload)
                    if event["bot_delivery_run_id"] == request_id and event["state"] == "final":
                        return True
                return False

            self.wait("ignored final for cancelled rerun", ignored, bool)

    def check_stored_results(self, parent_id, child_id):
        # HTTP history and delivery visibility can hide private rows. Include a
        # positive control so a wrong database or Session cannot pass this check.
        with self.open_store() as db:
            for run_id, expected in ((parent_id, 1), (child_id, 0)):
                key = (self.session_id, "run-result:" + run_id)
                messages = db.execute(
                    "SELECT count(*) FROM bcs_messages WHERE session_id=? AND message_id=?", key
                ).fetchone()[0]
                deliveries = db.execute(
                    "SELECT count(*) FROM bcs_message_deliveries WHERE session_id=? AND source_message_id=?", key
                ).fetchone()[0]
                assert (messages, deliveries) == (expected, expected), (run_id, messages, deliveries)

    def exercise_human_rerun(self, parent_id, parent_result):
        reruns = "/state-machine-runs/" + segment(parent_id) + "/reruns"
        # The rerun contract requires an empty body. Even {} is invalid.
        created = self.request(reruns, method="POST", status=201)
        child = created["run"]
        child_id = child["run_id"]
        assert created["idempotent_replay"] is False and child_id != parent_id
        assert child["session_id"] == self.session_id and child["rerun_of"] == parent_id
        assert child["created_by"] == "human_" + self.args.human
        requests = self.wait("human rerun dispatch", lambda: self.node_requests(f"smnode-{child_id}-prepare-"), bool)
        assert len(requests) == 1
        path = "/state-machine-runs/" + segment(child_id)
        reason = "private-cancel-" + uuid.uuid4().hex
        cancelled = self.post(path + "/cancel", {"reason": reason})
        assert cancelled["run"]["status"] == "aborted"
        self.callback(requests[0], self.driver, "late child output")
        if self.args.sqlite:
            self.wait_for_ignored_final(child_id, requests[0]["body"]["id"])
        replay = self.request(reruns, method="POST", status=200)
        assert replay["idempotent_replay"] is True and replay["run"]["run_id"] == child_id
        assert replay["run"]["status"] == "aborted" and replay["run"].get("output") is None
        summary = replay["terminal_result"]
        assert summary == cancelled["terminal_result"] and summary["completed_node_ids"] == []
        assert summary["run_id"] == child_id and summary["status"] == "aborted"
        assert summary["reason_category"] == "user_aborted" and reason not in json.dumps(summary)

        self.result(child_id, status=403)
        assert self.result(parent_id) == parent_result
        assert not self.deliveries("run-result:" + child_id)
        if self.args.sqlite:
            self.check_stored_results(parent_id, child_id)
        # The last capture reset was before the parent failed. Count every node
        # in this Session so even a dispatch under a fresh Run ID is detected.
        assert self.node_requests() == requests, "Late output or replay dispatched another node"
        assert [run_id for run_id, _ in self.private_results()] == [parent_id], "Unexpected private result"

    def exercise_failure(self, mode, queued):
        policy = self.test_policy.copy()
        policy["flow_enabled"] = {**policy["flow_enabled"], "group": queued, "system": queued}
        # Group creation sends a greeting in its initial session. Keep it out
        # of this scenario's single-slot delivery queue.
        self.replace_policy({**policy, "flow_enabled": {
            **policy["flow_enabled"], "group": False, "system": False}})
        self.post("/control/provider/clear", mock=True)
        group = self.post("/groups", {
            "driver_bot": self.args.driver, "label": f"Run {mode} queue={queued}",
            "participants": [{"bot_uuid": bot["bot_uuid"]} for bot in self.bots]
                            + [{"bot_uuid": "human_" + self.args.human}],
        })
        self.group_id = group["id"]
        self.groups.append(self.group_id)
        session = self.post(f"/groups/{segment(self.group_id)}/sessions", {"session_title": "Failure recovery"})
        self.session_id = session["session_id"]
        self.replace_policy(policy)
        private_input = "private-input-" + uuid.uuid4().hex
        reference = uuid.uuid4().hex
        first = {**bot_node("Prepare private state"), "transitions": {"complete": {"targets": ["fail"]}}}
        target = {**bot_node("Fail after preparation"), "max_attempts": 1}
        if mode == "timeout":
            target = {"kind": "human_input", "display_name": "Wait for author",
                      "instruction": "Provide the next input", "node_timeout_ms": 1000}
        target["transitions"] = {"complete": {"targets": ["finish"]}}
        doc = {"name": "Abnormal terminal E2E", "participants": {"worker": {"required": True}},
               "runtime": {"kind": "state_machine", "state_machine": {"nodes": {
                   "prepare": first, "fail": target, "finish": {**bot_node("Finish"), "final_output": True}}}}}
        run = self.post(f"/sessions/{segment(self.session_id)}/state-machine-runs", {
            "definition_yaml": json.dumps(doc), "input": {"private_input": private_input, "bcs_client_reference": reference},
            "participant_bindings": {"worker": {"source": "manual", "bot_ids": [self.args.driver]}},
        }, headers={"Authorization": "Bearer " + self.driver["bot_runtime_token"]})
        run_id = run["run"]["run_id"]
        path = "/state-machine-runs/" + segment(run_id)
        running = self.result(run_id)
        assert running["client_reference"] == reference and running.get("terminal_result") is None
        self.result(run_id, self.observer, status=403)
        self.result("missing-" + uuid.uuid4().hex, status=404)
        self.request(path + "/result", status=401)
        prepare = self.wait("preparation dispatch", lambda: self.node_requests(f"smnode-{run_id}-prepare-"), bool)
        prepare_request = prepare[0]
        self.post("/control/provider/clear", mock=True)
        self.callback(prepare_request, self.driver, private_input)
        if mode == "timeout":
            expected, reason = "failed", "human_timeout"
        else:
            rows = self.wait("second node dispatch", lambda: self.node_requests(f"smnode-{run_id}-fail-"), bool)
            node = rows[0]
            self.post("/control/provider/clear", mock=True)
            if mode == "scope_closed":
                self.request(f"/sessions/{segment(self.session_id)}?bot_id={segment(self.args.driver)}", method="DELETE",
                             headers={"Authorization": "Bearer " + self.driver["bot_runtime_token"]})
                self.wait("scope closure aborts active Run", lambda: self.request(path),
                          lambda value: value["run"]["status"] == "aborted")
                self.result(run_id, status=403)
                assert not any("[State Machine Run Result]" in json.dumps(row["body"].get("message"))
                               for row in self.captured()), "Closed scope delivered a private Send"
                print(f"Run scope closed, queue={queued}: active Run aborted, result access and Send suppressed", flush=True)
                return
            if mode == "abort":
                self.post(path + "/cancel", {"reason": private_input})
                expected, reason = "aborted", "user_aborted"
            else:
                # A final without visible output is a genuine node failure.
                self.callback(node, self.driver, "")
                expected, reason = "failed", "node_failed"
        result = self.wait("safe terminal result", lambda: self.result(run_id),
                           lambda value: value["status"] == expected)
        terminal = result["terminal_result"]
        assert terminal["status"] == expected and terminal["reason_category"] == reason, terminal
        assert terminal["completed_node_ids"] == ["prepare"], terminal
        if mode != "abort":
            assert terminal["failed_node_id"] == "fail" and terminal["attempt"] == 0, terminal
        assert private_input not in json.dumps(result), "Private input or diagnostic leaked into the result"
        message_id = "run-result:" + run_id
        rows = self.wait("private result admission", lambda: self.deliveries(message_id), bool)
        assert len(rows) == 1 and rows[0]["target_bot_id"] == self.args.driver and rows[0]["kind"] == "send", rows
        delivered = self.wait("private result Send", self.private_results, bool)
        assert len(delivered) == 1
        delivered_id, request = delivered[0]
        assert delivered_id == run_id and private_input not in json.dumps(request["body"])
        self.callback(request, self.driver, "Private failure result received")
        self.wait("completed private Send", lambda: self.deliveries(message_id),
                  lambda rows: len(rows) == 1 and rows[0]["status"] == "completed")
        for _ in range(2):
            assert self.result(run_id) == result
            history = self.request(f"/sessions/{segment(self.session_id)}/messages")
            assert not any(m.get("id") == message_id for m in history), "Private result entered public history"
        # Reading again and replaying cancellation must not create another result.
        if mode == "failure":
            self.exercise_human_rerun(run_id, result)
            print(f"Human rerun, queue={queued}: replay stable, parent result isolated", flush=True)
            if self.args.sqlite:
                print("SQLite confirmed late output ignored and no private child message or Send", flush=True)
        elif mode == "abort":
            self.post(path + "/cancel", {"reason": "duplicate cancellation"})
            assert self.result(run_id) == result
        print(f"Run {mode}, queue={queued}: creator-only result, typed reason, completed nodes and private Send verified", flush=True)


def main():
    parser = argparse.ArgumentParser()
    for name in ("base-url", "mock-url", "human"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--mock-sink-url")
    parser.add_argument("--sqlite", type=Path, help="Read-only message and delivery checks on an isolated local BCS database")
    story = RunFailureStory(parser.parse_args())
    try:
        story.setup()
        for queued in (False, True):
            for mode in ("failure", "timeout", "abort", "scope_closed"):
                story.exercise_failure(mode, queued)
    finally:
        story.cleanup()


if __name__ == "__main__":
    main()
