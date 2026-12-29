#!/usr/bin/env python3
"""Exercise full-queue RunResult admission through HTTP and a recording Provider."""

from __future__ import annotations

import argparse
import copy
import json

from fixed_loop_story import bot_node, segment
from run_failure_story import RunFailureStory


class RunResultCapacityStory(RunFailureStory):
    def setup(self):
        super().setup()
        # Keep the initial group greeting out of the managed queue.
        self.disabled = {**self.test_policy, "flow_enabled": {
            **self.test_policy["flow_enabled"], "group": False, "system": False}}
        self.replace_policy(self.disabled)
        group = self.post("/groups", {
            "driver_bot": self.args.driver, "label": "Run result capacity",
            "participants": [{"bot_uuid": bot["bot_uuid"]} for bot in self.bots]
                            + [{"bot_uuid": "human_" + self.args.human}],
        })
        self.group_id = group["id"]
        self.groups.append(self.group_id)
        self.full = copy.deepcopy(self.test_policy)
        self.full["pause_dispatch"] = True
        self.full["queue_ttl_ms"] = None
        self.full["bots"][self.args.driver]["max_queued"] = 1

    def session(self, title):
        path = f"/groups/{segment(self.group_id)}/sessions"
        return self.post(path, {"session_title": title})["session_id"]

    def chat(self, session, text):
        response = self.post(f"/sessions/{segment(session)}/chat", {"message": text})
        rows = response["queue_admission"]["deliveries"]
        return {row["target_bot_id"]: row for row in rows}

    def status(self, session, delivery):
        path = "/openapi/v1/collaboration/messages/" + segment(delivery["message_id"])
        rows = self.request(path + "/deliveries?session_id=" + segment(session))
        row, = [d for d in rows if d["delivery_id"] == delivery["delivery_id"]]
        return row["status"]

    def cancel(self, session, delivery, expected=200):
        path = ("/openapi/v1/collaboration/messages/" + segment(delivery["message_id"])
                + "/deliveries/" + segment(delivery["delivery_id"]) + "/cancel")
        response = self.post(path, {"session_id": session}, status=expected)
        if expected == 200:
            result, = response
            assert result["error"] is None and result["delivery"]["status"] == "cancelled"

    def terminate(self, session, abort=False):
        worker = {**bot_node("Fail once"), "max_attempts": 1,
                  "transitions": {"complete": {"targets": ["finish"]}}}
        doc = {"name": "Full queue", "participants": {"worker": {"required": True}},
               "runtime": {"kind": "state_machine", "state_machine": {"nodes": {
                   "work": worker, "finish": {**bot_node("Finish"), "final_output": True}}}}}
        run = self.post(f"/sessions/{segment(session)}/state-machine-runs", {
            "definition_yaml": json.dumps(doc), "input": {},
            "participant_bindings": {"worker": {"source": "manual", "bot_ids": [self.args.driver]}},
        }, headers={"Authorization": "Bearer " + self.driver["bot_runtime_token"]})
        run_id = run["run"]["run_id"]
        prefix = f"smnode-{run_id}-work-"
        node, = self.wait("worker dispatch", lambda: [
            row for row in self.captured() if row["body"].get("id", "").startswith(prefix)
            and row["body"].get("method") == "chat.send"], bool)
        if abort:
            self.post(f"/state-machine-runs/{segment(run_id)}/cancel", {"reason": "stop this run"})
        else:
            self.callback(node, self.driver, "")
        result = self.wait("Run terminal result", lambda: self.result(run_id),
                           lambda value: value["status"] == ("aborted" if abort else "failed"))
        assert result["terminal_result"]["reason_category"] == ("user_aborted" if abort else "node_failed")
        return run_id, result

    def private_sends(self):
        sends = []
        for row in self.captured():
            body = row["body"]
            if body.get("method") not in ("chat.send", "chat.inject"):
                continue
            for block in body["message"]["content"]:
                _, header, payload = block.get("text", "").partition("[State Machine Run Result]\n")
                if header:
                    assert body["method"] == "chat.send" and body["session_id"] == self.session_id
                    assert body["to_bot"]["provider_id"] == self.provider["provider_id"]
                    assert body["to_bot"]["provider_bot_ref"] == self.driver["provider_bot_ref"]
                    sends.append((json.loads(payload)["run_id"], row))
        return sends

    def occupy(self, label, *, overflow=False):
        self.post("/control/provider/clear", mock=True)
        # Creating a Session also sends a greeting to its driver.
        self.replace_policy(self.disabled)
        self.other = self.session("Occupy one queue slot")
        self.session_id = self.session(label)
        if overflow:
            self.overflow_session = self.session("Waiting budget exhausted")
        assert self.other != self.session_id
        self.replace_policy(self.full)
        self.blocker = self.chat(self.other, "Hold this slot")[self.args.driver]
        assert self.blocker["kind"] == "send" and self.status(self.other, self.blocker) == "queued"

    def delivery(self):
        row, = self.deliveries(self.key)
        assert row["target_bot_id"] == self.args.driver and row["kind"] == "send"
        assert row["message_id"] == self.key and row["flow_kind"] == "system"
        return row

    def enter_wait(self, *, abort=False):
        self.run_id, self.summary = self.terminate(self.session_id, abort)
        self.result(self.run_id, self.observer, status=403)
        self.key = "run-result:" + self.run_id
        self.waiting = self.delivery()
        self.request("/openapi/v1/collaboration/messages/" + segment(self.key)
                     + "/deliveries?session_id=" + segment(self.session_id),
                     headers={"Authorization": "Bearer " + self.observer["bot_runtime_token"]}, status=403)
        assert self.waiting["status"] == "waiting_capacity", self.waiting["status"]
        assert self.waiting["wait_reason"] == "bot_capacity" and self.waiting["run_id"]
        assert self.status(self.other, self.blocker) == "queued" and not self.private_sends()
        # Ownership of the target Bot does not authorize cancelling a System message.
        self.cancel(self.session_id, self.waiting, expected=403)

    def expect_status(self, expected):
        row = self.wait(expected, self.delivery, lambda row: row["status"] == expected)
        assert row["delivery_id"] == self.waiting["delivery_id"] and row["run_id"] == self.waiting["run_id"]
        assert row["state_version"] > self.waiting["state_version"]
        if expected != "completed":
            assert not self.private_sends(), "Unexpected private result delivery"

    def verify(self, expected, *, closed=False):
        self.expect_status(expected)
        if closed:
            self.result(self.run_id, status=403)
        else:
            assert self.result(self.run_id) == self.summary
        history = self.request(f"/sessions/{segment(self.session_id)}/messages")
        assert not any(message.get("id") == self.key for message in history)
        ids = [rid for rid, _ in self.private_sends()]
        assert ids == ([self.run_id] if expected == "completed" else [])
        print(f"RunResult {self.summary['status']} under full queue: waiting_capacity -> {expected}, "
              f"private Send count {len(ids)}", flush=True)

    def dispatch(self, policy):
        self.replace_policy({**policy, "pause_dispatch": False})
        (received_id, received), = self.wait("private Send", self.private_sends, bool)
        assert received_id == self.run_id
        self.callback(received, self.driver, "Private notification handled")
        self.expect_status("completed")
        return received["body"]["message"]

    def exercise_full_queue(self):
        self.occupy("Failed Run", overflow=True)
        context = self.chat(self.session_id, "@Result queue observer earlier context")
        self.cancel(self.session_id, context[self.observer["bot_uuid"]])
        inject = context[self.args.driver]
        assert inject["kind"] == "inject" and self.status(self.session_id, inject) == "pending_context"
        self.enter_wait()
        assert self.status(self.session_id, inject) == "pending_context"
        overflow_id, _ = self.terminate(self.overflow_session)
        overflow_key = "run-result:" + overflow_id
        overflow, = self.request("/openapi/v1/collaboration/messages/" + segment(overflow_key)
                                 + "/deliveries?session_id=" + segment(self.overflow_session))
        assert overflow["status"] == "rejected_capacity"
        # Observe one persisted full-queue check before racing release with new admission.
        deferred = self.wait("full-queue recheck", self.delivery,
                             lambda row: row["state_version"] > self.waiting["state_version"])
        assert deferred["status"] == "waiting_capacity" and deferred["wait_reason"] == "bot_capacity"
        assert self.status(self.other, self.blocker) == "queued" and not self.private_sends()
        self.cancel(self.other, self.blocker)
        later = self.chat(self.session_id, "A later ordinary message")[self.args.driver]
        assert later["status"] == "rejected_capacity"
        self.expect_status("queued")
        assert self.status(self.session_id, inject) == "bound"
        message = self.dispatch(self.full)
        assert "earlier context" in json.dumps(message)
        assert self.status(self.session_id, inject) == "consumed"
        assert self.status(self.overflow_session, overflow) == "rejected_capacity"
        assert self.status(self.session_id, later) == "rejected_capacity"
        self.verify("completed")

    def exercise_abort(self):
        self.occupy("User abort")
        self.enter_wait(abort=True)
        # Expanding the queue drains existing work even after admission is disabled.
        policy = copy.deepcopy(self.full)
        policy["bots"][self.args.driver]["max_queued"] = 2
        policy["flow_enabled"].update(group=False, system=False)
        self.replace_policy(policy)
        self.expect_status("queued")
        assert self.status(self.other, self.blocker) == "queued"
        self.cancel(self.other, self.blocker)
        self.dispatch(policy)
        self.post(f"/state-machine-runs/{segment(self.run_id)}/cancel", {"reason": "duplicate"})
        self.verify("completed")

    def exercise_expiry(self):
        self.occupy("Expiring notification")
        # The blocker has no TTL. Restoring policy cannot extend an existing deadline.
        self.replace_policy({**self.full, "queue_ttl_ms": 2000})
        self.enter_wait()
        self.replace_policy(self.full)
        self.expect_status("expired")
        assert self.status(self.other, self.blocker) == "queued"
        self.cancel(self.other, self.blocker)
        self.replace_policy({**self.full, "pause_dispatch": False})
        self.verify("expired")

    def exercise_scope(self, *, promoted):
        self.occupy("Complete Session " + ("after" if promoted else "before") + " promotion")
        self.enter_wait()
        if promoted:
            self.cancel(self.other, self.blocker)
            self.expect_status("queued")
        completed = self.post(f"/sessions/{segment(self.session_id)}/complete", {"output": {}})
        assert completed["status"] == "completed"
        if not promoted:
            self.cancel(self.other, self.blocker)
            self.expect_status("failed")
        self.replace_policy({**self.full, "pause_dispatch": False})
        self.verify("failed", closed=True)


def main():
    parser = argparse.ArgumentParser()
    for name in ("base-url", "mock-url", "human"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--mock-sink-url")
    story = RunResultCapacityStory(parser.parse_args())
    try:
        story.setup()
        story.exercise_full_queue()
        story.exercise_abort()
        story.exercise_expiry()
        story.exercise_scope(promoted=False)
        story.exercise_scope(promoted=True)
    finally:
        story.cleanup()


if __name__ == "__main__":
    main()
