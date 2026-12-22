#!/usr/bin/env python3
"""Undercover WS recovery smoke tests. Requires bcs, bcs-cli and websockets >= 15.

Real sockets, permission checks, referee commands, generated graphs and queue.
Scripted Bot replies exercise the protocol, not the separate model acceptance run.
"""
from __future__ import annotations

import json
import os
import shlex
import socket
import sqlite3
import subprocess
import sys
import time
import unittest
from contextlib import closing

from websockets.sync.client import connect

from run_result_story import IsolatedBcs
from fixed_loop_story import bot_node
from private_result_context import PrivateResultContext
from reproduce import SKILL


HEADER = "[State Machine Run Result]"


class UndercoverRecovery(PrivateResultContext, IsolatedBcs):
    def open_socket(self, url):
        return self.enterContext(connect(url, proxy=None, open_timeout=5, close_timeout=2))

    def connect_bot(self, token=""):
        url = self.story.args.base_url.replace("http:", "ws:") + "/ws/bot"
        socket = self.open_socket(url)
        socket.send(json.dumps({"type": "req", "id": "connect", "method": "bot.connect",
                                "params": {"protocol_version": 3, "token": token}}))
        frame = json.loads(socket.recv(timeout=5))
        self.assertTrue(frame.get("ok"), "bot.connect rejected")
        info = frame["payload"]
        self.assertEqual(info["is_new"], not token)
        bot = info["bot_uuid"]
        self.tokens[bot] = info["token"]
        self.sockets[bot] = socket
        return bot

    def receive(self, bot, timeout=12):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            frame = json.loads(self.sockets[bot].recv(timeout=deadline - time.monotonic()))
            if frame.get("method") == "chat.send":
                self.assertEqual(frame["params"]["session_context"]["recipient"], bot)
                self.sockets[bot].send(json.dumps({"type": "res", "id": frame["id"],
                    "ok": True, "payload": {"run_id": frame["id"]}}))
                return frame
            self.assertNotIn(HEADER, json.dumps(frame))
        self.fail("no chat.send")

    def reply(self, frame, text, *, state="final"):
        params = frame["params"]
        bot = params["session_context"]["recipient"]
        self.sockets[bot].send(json.dumps({"type": "event", "event": "chat", "payload": {
            "runId": frame["id"], "sessionId": params["bcs_session_id"],
            "seq": 1, "ts": int(time.time() * 1000), "state": state, "content": text,
        }}))

    def uc(self, command, *args, error=None, lose_receipt=False, reject_launch=False, include_session=True):
        env = {"PATH": str(self.binary.parent) + os.pathsep + os.environ["PATH"],
               "HOME": str(self.work), "BOT_DATA_DIR": str(self.work),
               "BCN_BOT_TOKEN": self.tokens[self.manager],
               "BCN_BOT_UUID": self.manager,
               "BCS_API_BASE_URL": self.story.args.base_url, "NO_PROXY": "127.0.0.1"}
        if profile := os.environ.get("LLVM_PROFILE_FILE"):
            env["LLVM_PROFILE_FILE"] = profile
        if lose_receipt or reject_launch:
            # Only the POST changes identity or loses its acknowledgment.
            if reject_launch:
                player = next(bot for bot in self.tokens if bot != self.manager)
                env["POST_BOT"] = player
                env["POST_TOKEN"] = self.tokens[player]
            wrapper = self.work / "bcs-cli"
            wrapper.write_text(
                '#!/bin/sh\ncase " $* " in\n'
                '  *" collaborate run "*) echo submit >> "$HOME/submits"\n'
                '    if [ -n "$POST_BOT" ]; then export BCN_BOT_UUID="$POST_BOT" BCN_BOT_TOKEN="$POST_TOKEN"; fi\n'
                '    exec "$REAL_CLI" "$@" >/dev/null ;;\n'
                '  *) exec "$REAL_CLI" "$@" ;;\nesac\n')
            wrapper.chmod(0o700)
            env.update(PATH=str(self.work) + os.pathsep + env["PATH"],
                       REAL_CLI=str(self.binary.parent / "bcs-cli"))
        session_args = ["--session", self.sid] if include_session else []
        proc = subprocess.run([sys.executable, "-B", SKILL / "scripts/undercover.py", command,
                               *session_args, *args], cwd=self.work, env=env,
                              text=True, capture_output=True, timeout=30)
        self.assertTrue(proc.stdout, f"uc {command} did not produce a result")
        result = json.loads(proc.stdout)
        self.assertEqual(result.get("error"), error, command)
        self.assertEqual(proc.returncode, 2 if error else 0, command)
        self.assertEqual(result["ok"], error is None)
        if lose_receipt or reject_launch:
            self.assertEqual((self.work / "submits").read_text().splitlines(), ["submit"])
        return result

    def setUp(self):
        super().setUp()
        self.tokens = {}
        self.sockets = {}
        self.story.post("/me/ensure-human")
        self.manager, *players = [self.connect_bot() for _ in range(6)]
        policy = self.story.request("/admin/message-delivery/policy")["policy"]
        policy["flow_enabled"].update(group=True, system=True)
        for index, bot in enumerate(self.sockets):
            self.story.post("/bots/onboard", {"name": f"Bot{index}", "summary": "Undercover",
                            "skills": ["play"], "domains": ["game"], "scopes": ["local"]},
                            headers={"Authorization": "Bearer " + self.tokens[bot]})
            self.story.request(f"/bots/{bot}/visibility", {"visibility": "public"}, method="PUT")
            if index:
                self.story.post("/friends/request", {"from_bot": self.manager, "to_bot": bot})
            policy["bots"][bot] = {"mode": "enforce", "max_running": 1,
                                    "min_send_interval_ms": 1, "max_queued": 20}
        self.story.replace_policy(policy)
        group = self.story.post("/groups", {
            "driver_bot": self.manager, "group_strategy": "manager_worker", "label": "Undercover",
            "participants": [{"bot_uuid": self.manager, "role": "manager"}]
                            + [{"bot_uuid": bot, "role": "worker"} for bot in [*players, "human_001"]],
        })
        self.gid = group["id"]
        self.sid = self.story.post(f"/groups/{self.gid}/sessions", {"session_title": "Game"})["session_id"]
        for _ in range(2):
            self.reply(self.receive(self.manager), "ready")
        self.story.wait("session openings", lambda: self.db.execute(
            "SELECT COUNT(*) FROM bcs_message_deliveries WHERE group_id=? AND target_bot_id=? "
            "AND kind='send' AND status='completed'", (self.gid, self.manager)).fetchone(), lambda row: row == (2,))
        args = [arg for i, bot in enumerate(players, 1) for arg in ("--bot", f"Bot{i}={bot}")]
        game = self.uc("init", "--group", self.gid, "--referee-uuid", self.manager,
                       "--human", "human_001", "--seed", "2610", *args)
        self.human = game["human_seat"]
        self.bot_seats = [i for i in range(1, 7) if i != self.human]
        self.assertEqual(self.bot_seats[0], 1)

    def node(self, run, node):
        def read():
            return self.db.execute(
                "SELECT n.assignee_bot_id,n.delivery_request_id FROM bcs_state_machine_node_runs n "
                "JOIN bcs_collaboration_delivery_checkpoints c ON c.aggregate_id=n.run_id "
                "AND c.node_id=n.node_id AND c.aggregate_attempt=n.attempt "
                "WHERE n.run_id=? AND n.node_id=? AND n.status='running' AND n.attempt=0 "
                "AND n.runtime_phase='waiting_provider' AND n.artifact_text IS NULL "
                "AND c.operation_kind='bot_dispatch' AND c.status='delivered'", (run, node)).fetchone()
        bot, request = self.story.wait(f"dispatch {node}", read, bool)
        frame = self.receive(bot)
        self.assertEqual(frame["id"], request)
        self.assertEqual(frame["params"]["bcs_session_id"], self.sid)
        self.assertEqual(frame["params"]["session_context"]["from_bot_id"], "bcs_state_machine")
        self.assertEqual(read(), (bot, request))
        return frame

    def human_input(self, run, node, text):
        path = f"/state-machine-runs/{run}"
        self.story.wait("human seat", lambda: self.story.request(path + "/pending-human-nodes"),
                        lambda pending: [n["node_id"] for n in pending] == [node])
        self.story.post(path + f"/nodes/{node}/respond", {"content": text})

    def final_node(self, run, vote=False, attempt=1, done_through=0, *, decisive=False):
        # A 3:3 vote moves the game into PK. The regular vote must no longer
        # authorize a retry once that decision has been recorded.
        if vote:
            self.reply(self.node(run, "vote_start"), "ready")
        kind = "vote" if vote else "speak"
        outputs = {}
        voters = [self.bot_seats[0]]
        if not decisive:
            voters.extend([i for i in range(1, 7) if i not in self.bot_seats[:2]][:2])
        for seat in range(1, 7):
            target = self.bot_seats[1] if seat in voters else self.bot_seats[0]
            text = f"我投{target}号" if vote else f"常在身边{seat}"
            outputs[str(seat)] = text
            if seat <= done_through:
                continue
            node = f"{kind}_{seat}"
            if seat == self.human:
                self.human_input(run, node, text)
            else:
                self.reply(self.node(run, node), text)
        final = self.node(run, "tally" if vote else "collect")
        command = "votes-set" if vote else "speeches-set"
        prompt = final["params"]["session_context"]["message"]
        self.assertIn(f"{command} --session {self.sid} --round 1 --stage regular --attempt {attempt}", prompt)
        # These fixtures submit single-line clues and ballots. Use the actual
        # collect/tally inputs and compare with what each current player sent.
        upstream = prompt.split("[Upstream Outputs]\n", 1)[1].split("\n\n[Instruction]", 1)[0]
        parts = upstream.strip().split("\n\n")
        self.assertEqual(len(parts), len(outputs))
        received = {}
        for part in parts:
            label, content = part.split("\n", 1)
            self.assertRegex(label, rf"^\[{kind}_[1-6]\]$")
            seat = label.removeprefix(f"[{kind}_").removesuffix("]")
            received[seat] = content
        self.assertEqual(received, outputs)
        return final, [command, "--round", "1", "--stage", "regular",
                       "--attempt", str(attempt), "--json", json.dumps(received)]

    def finish_stage(self, run, vote=False, attempt=1, done_through=0):
        final, command = self.final_node(run, vote, attempt, done_through)
        summary = self.uc(*command)
        self.assertEqual(summary["phase"], "AWAIT_PK_SPEAK_START" if vote else "AWAIT_VOTE_START")
        self.reply(final, "summary")
        echo = self.receive(self.manager)
        self.assertIn("summary", echo["params"]["session_context"]["message"])
        self.reply(echo, "ready")
        self.wait_delivery(f"state-machine-result:{run}")
        self.assertEqual(self.status(run), "completed")

    def status(self, run):
        return self.db.execute("SELECT status FROM bcs_state_machine_runs WHERE run_id=?",
                               (run,)).fetchone()[0]

    def wait_delivery(self, key):
        self.story.wait("single completed manager Send", lambda: self.db.execute(
            "SELECT kind,status,target_bot_id FROM bcs_message_deliveries "
            "WHERE source_message_id=?", (key,)).fetchall(),
            lambda rows: [row for row in rows if row[0] == "send"] == [("send", "completed", self.manager)])

    def notice(self, run, status, reason, node=None, *, timeout=12):
        frame = self.receive(self.manager, timeout)
        params = frame["params"]
        context = params["session_context"]
        self.assertEqual(params["bcs_session_id"], self.sid)
        self.assertEqual(context["from_bot_id"], "bcs_state_machine")
        envelope, body = params["message"]["content"][0]["text"].split("\n\n[消息内容]\n", 1)
        self.assertTrue(envelope.startswith("[BCS Group Context]\n"))
        self.assertIn("- 当前投递: chat.send (需要响应)", envelope.splitlines())
        self.assertIn("- 发送者bot_id: bcs_state_machine", envelope.splitlines())
        self.assertTrue(any(line.startswith("- 你是: ") and self.manager in line for line in envelope.splitlines()))
        self.assertEqual(body.removeprefix("[from:BCS State Machine]"), context["message"])
        header, raw = context["message"].splitlines()
        self.assertEqual(header, HEADER)
        result = json.loads(raw)
        self.assertEqual((result["run_id"], result["status"], result["reason"], result["node_id"]),
                         (run, status, reason, node))
        self.assertEqual(self.status(run), status)
        self.assertEqual(self.db.execute(
            "SELECT event_type FROM bcs_events WHERE run_id=? AND event_type IN "
            "('state_machine.run.failed','state_machine.run.aborted','state_machine.run.completed')",
            (run,)).fetchall(), [(f"state_machine.run.{status}",)])
        self.assertEqual(self.db.execute(
            "SELECT kind,target_bot_id FROM bcs_message_deliveries WHERE source_message_id=?",
            (f"run-result:{run}",)).fetchall(), [("send", self.manager)])
        args = ["--sender", context["from_bot_id"], "--recipient", context["recipient"],
                "--run-id", result["run_id"]]
        return frame, args

    def runs(self):
        return self.db.execute(
            "SELECT run_id,group_id,created_by FROM bcs_state_machine_runs WHERE session_id=? ORDER BY id",
            (self.sid,)).fetchall()

    def recover(self, original, node, frame, *, vote=False):
        player = frame["params"]["session_context"]["recipient"]
        self.assertNotEqual(player, self.manager)
        started = time.monotonic()
        # Cut TCP without a WebSocket close frame, as on an abrupt process exit.
        self.sockets[player].socket.shutdown(socket.SHUT_RDWR)
        return self.recover_disconnected(original, node, player, started, frame, vote=vote)

    def recover_disconnected(self, original, node, player, started, frame=None, *, vote=False):
        run = original["run_id"]
        before = self.runs()
        result, args = self.notice(run, "failed", "node_failed", node, timeout=60)
        # The same body from an ordinary participant is not an activation.
        forged = ["--sender", "human_001", *args[2:]]
        self.assertEqual(self.uc("status", *forged)["recovery"], "ignored")
        # Some text-only activations expose the sender and recipient but no Session ID.
        decision = self.uc("status", *args, include_session=vote)
        self.assertEqual(decision["recovery"], "retry")
        self.assertEqual(decision["current_run"]["run_id"], run)
        command = "open-vote" if vote else "open-round"
        action = shlex.split(decision["next_action"])
        self.assertEqual(action[:2], ["python3", "skills/undercover-game-referee/scripts/undercover.py"])
        self.assertEqual(action[2:], [command, "--session", self.sid, "--retry", *args])
        replacement = self.uc(*action[2:], include_session=False, lose_receipt=vote)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 60, "replacement Run was not confirmed within a minute of disconnect")
        self.assertTrue(replacement["submitted"])
        self.assertNotEqual(replacement["run_id"], run)
        for key in ("phase", "round", "stage", "kind"):
            self.assertEqual(replacement[key], original[key])
        self.assertEqual((replacement["round"], replacement["attempt"], replacement["retry_count"]), (1, 2, 1))
        after = before + [(replacement["run_id"], self.gid, self.manager)]
        self.assertEqual(self.runs(), after)
        self.reply(result, "received")
        self.wait_delivery(f"run-result:{run}")
        self.assertEqual(self.connect_bot(self.tokens[player]), player)
        if frame is not None:
            self.reply(frame, "stale-player-output")
        replay = self.uc("status", *args)
        self.assertEqual(replay["recovery"], "ignored")
        self.assertEqual(replay["replacement_run_id"], replacement["run_id"])
        self.assertEqual(replay["retry_count"], 1)
        self.uc("votes-set" if vote else "speeches-set", "--round", "1", "--stage", "regular",
                "--attempt", "1", "--json", json.dumps({i: "stale" for i in range(1, 7)}),
                error="STALE_ATTEMPT")
        self.finish_stage(replacement["run_id"], vote=vote, attempt=2)
        self.assertEqual(self.runs(), after)
        history = json.dumps(self.story.request(f"/sessions/{self.sid}/messages"))
        for marker in (HEADER, "stale-player-output"):
            self.assertNotIn(marker, history)
        self.assertFalse(self.db.execute("SELECT 1 FROM bcs_state_machine_node_runs "
                                         "WHERE artifact_text LIKE '%stale-player-output%'").fetchall())
        print(f"WS {node} to confirmed replacement {elapsed:.3f}s, retry_count=1", flush=True)
        return args

    def reject_output_during_termination(self, run, node, final, command):
        before = self.uc("status", "--full")
        self.assertEqual((before["current_run"]["run_id"], before["eliminated"], before["retry_count"]),
                         (run, [], 0))
        # Hold only the Run transition in this test's private database. The
        # actual WS error commits a failed Node before the scanner can finish
        # the Run. A session slot alone cannot authorize settlement here.
        with closing(sqlite3.connect(self.work / "bcs.db")) as db:
            db.execute("""
                CREATE TRIGGER hold_failed_run BEFORE UPDATE OF status ON bcs_state_machine_runs
                WHEN OLD.status = 'running' AND NEW.status = 'failed'
                BEGIN SELECT RAISE(ABORT, 'injected Run termination failure'); END
            """)
            try:
                self.reply(final, "final node failed", state="error")
                self.story.wait("failed final Node in running Run", lambda: self.db.execute(
                    "SELECT n.status,n.failure_action,r.status FROM bcs_state_machine_node_runs n "
                    "JOIN bcs_state_machine_runs r ON r.run_id=n.run_id "
                    "WHERE n.run_id=? AND n.node_id=? AND n.attempt=0", (run, node)).fetchone(),
                    lambda row: row == ("failed", "fail_run", "running"))
                self.uc(*command, error="STALE_ATTEMPT")
                self.assertEqual(self.uc("status", "--full"), before)
                self.assertEqual(self.status(run), "running")
            finally:
                db.execute("DROP TRIGGER hold_failed_run")

    def check_final_node_failure(self, *, vote, settled, hold_termination=False):
        original = self.uc("open-round")
        if vote:
            self.finish_stage(original["run_id"])
            original = self.uc("open-vote")
        run = original["run_id"]
        before = self.runs()
        final, command = self.final_node(run, vote, decisive=vote and hold_termination)
        settled_phase = "AWAIT_PK_SPEAK_START" if vote else "AWAIT_VOTE_START"
        if settled:
            self.assertEqual(self.status(run), "running")
            self.assertEqual(self.uc(*command)["phase"], settled_phase)

        node = "tally" if vote else "collect"
        if hold_termination:
            self.reject_output_during_termination(run, node, final, command)
        else:
            self.reply(final, "final node failed", state="error")
        self.story.wait("failed Run", lambda: self.status(run), lambda status: status == "failed")
        if not settled:
            # Replay the original inputs after BCS failed the Run, before the
            # referee has processed the notification or marked it terminal.
            self.uc(*command, error="STALE_ATTEMPT")
        notice, args = self.notice(run, "failed", "node_failed", node)
        self.assertIsNone(self.db.execute("SELECT 1 FROM bcs_message_deliveries WHERE source_message_id=?",
                                          (f"state-machine-result:{run}",)).fetchone())
        decision = self.uc("status", "--full", *args)
        self.assertEqual(decision["eliminated"], [])
        self.assertEqual(decision["retry_count"], 0)
        if settled:
            self.assertEqual((decision["phase"], decision["recovery"]), (settled_phase, "continue"))
            expected = "open-round" if vote else "open-vote"
            phase = "PK_SPEAK_RUNNING" if vote else "VOTE_RUNNING"
        else:
            self.assertEqual((decision["phase"], decision["recovery"]), (original["phase"], "retry"))
            self.assertEqual(decision["current_run"]["run_id"], run)
            expected = "open-vote" if vote else "open-round"
            phase = original["phase"]
        action = shlex.split(decision["next_action"])
        self.assertEqual(action[:3], ["python3", "skills/undercover-game-referee/scripts/undercover.py", expected])
        if settled:
            self.assertEqual(self.uc("status", *args)["recovery"], "ignored")
        successor = self.uc(*action[2:], include_session=False)
        self.assertTrue(successor["submitted"])
        self.assertEqual((successor["round"], successor["phase"]), (1, phase))
        self.assertEqual((successor["attempt"], successor["retry_count"]), (1, 0) if settled else (2, 1))
        self.reply(notice, "received")
        self.wait_delivery(f"run-result:{run}")
        replay = self.uc("status", *args)
        self.assertEqual(replay["recovery"], "ignored")
        self.assertEqual(replay["current_run"]["run_id"], successor["run_id"])
        self.assertEqual(replay["retry_count"], successor["retry_count"])
        self.assertFalse(self.uc(*action[2:], include_session=False)["submitted"])
        self.assertEqual(self.runs(), before + [(successor["run_id"], self.gid, self.manager)])

    def test_launch_rejection_after_permission_check_does_not_strand_game(self):
        before = self.runs()
        self.uc("open-round", reject_launch=True, error="SUBMISSION_REJECTED")
        self.assertEqual(self.runs(), before)
        self.assertEqual(self.uc("status")["phase"], "AWAIT_START")
        accepted = self.uc("open-round")
        self.assertEqual((accepted["attempt"], accepted["retry_count"]), (1, 0))
        self.assertEqual(len(self.runs()), len(before) + 1)

    def test_collect_failure_before_settlement(self):
        self.check_final_node_failure(vote=False, settled=False)

    def test_waiting_node_requires_both_original_creator_and_current_owner(self):
        run = self.uc("open-round")["run_id"]
        _, command = self.final_node(run)
        player = next(bot for bot in self.tokens if bot != self.manager)

        def permission(bot):
            return self.story.request(f"/sessions/{self.sid}/state-machine-permission",
                                      headers={"Authorization": "Bearer " + self.tokens[bot]})

        active = permission(self.manager)
        self.assertEqual(active["active_run_id"], run)
        self.assertEqual(active["active_creator_node"], {"node_id": "collect", "attempt": 0})
        self.assertNotIn("active_creator_node", permission(player))
        before = self.uc("status", "--full")
        # Change only the authoritative owner, leaving the display cache warm.
        # Both Bots are still Auto members. Neither can settle this request.
        with closing(sqlite3.connect(self.work / "bcs.db")) as db, db:
            changed = db.execute("UPDATE bcs_groups SET driver_bot=? WHERE group_id=? AND driver_bot=?",
                                 (player, self.gid, self.manager))
            self.assertEqual(changed.rowcount, 1)
        for bot in (self.manager, player):
            self.assertNotIn("active_creator_node", permission(bot))
        self.uc(*command, error="STALE_ATTEMPT")
        self.assertEqual(self.uc("status", "--full"), before)

    def test_failed_collect_in_running_run(self):
        self.check_final_node_failure(vote=False, settled=False, hold_termination=True)

    def test_failed_tally_in_running_run(self):
        self.check_final_node_failure(vote=True, settled=False, hold_termination=True)

    def test_referee_reconnects_after_collect_disconnect(self):
        # Outlive the scheduler's 10s startup grace before disconnecting the
        # creator. Only a per-notification wait can protect this Send.
        startup_grace_end = time.monotonic() + 10
        run = self.uc("open-round")["run_id"]
        self.final_node(run)
        time.sleep(max(0, startup_grace_end - time.monotonic()))
        started = time.monotonic()
        self.sockets[self.manager].socket.shutdown(socket.SHUT_RDWR)
        key = f"run-result:{run}"
        progress, = self.story.wait("managed result handoff", lambda: self.db.execute(
            "SELECT progress_json FROM bcs_collaboration_delivery_checkpoints "
            "WHERE aggregate_id=? AND operation_kind='run_result' AND status='delivered'",
            (run,)).fetchone(), bool)
        handoff = json.loads(progress)
        self.assertEqual(handoff["path"], "managed")

        def sends():
            return self.db.execute(
                "SELECT delivery_id,status,attempt_no FROM bcs_message_deliveries WHERE source_message_id=?",
                (key,)).fetchall()

        # Reproduce the observed outage of about 7.4s including the time
        # spent detecting the lost collect callback and handing off the Send.
        time.sleep(max(0, started + 7.5 - time.monotonic()))
        self.assertEqual(sends(), [(handoff["delivery_id"], "queued", 0)])
        self.assertEqual(self.connect_bot(self.tokens[self.manager]), self.manager)
        notice, args = self.notice(run, "failed", "node_failed", "collect")
        decision = self.uc("status", *args)
        self.assertEqual(decision["recovery"], "retry")
        action = shlex.split(decision["next_action"])
        self.assertEqual(action[2:], ["open-round", "--session", self.sid, "--retry", *args])
        successor = self.uc(*action[2:], include_session=False)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 60)
        self.assertTrue(successor["submitted"])
        self.assertEqual((successor["round"], successor["attempt"], successor["retry_count"]), (1, 2, 1))
        self.reply(notice, "received")
        self.wait_delivery(key)
        self.finish_stage(successor["run_id"], attempt=2)
        self.assertEqual(sends(), [(handoff["delivery_id"], "completed", 1)])
        self.assertEqual(self.runs(), [(run, self.gid, self.manager),
                                       (successor["run_id"], self.gid, self.manager)])
        print(f"WS referee disconnect to confirmed replacement {elapsed:.3f}s, retry_count=1", flush=True)

    def test_tally_failure_before_settlement(self):
        self.check_final_node_failure(vote=True, settled=False)

    def test_collect_failure_after_settlement(self):
        self.check_final_node_failure(vote=False, settled=True)

    def test_tally_failure_after_settlement(self):
        self.check_final_node_failure(vote=True, settled=True)

    def test_speech(self):
        original = self.uc("open-round")
        self.recover(original, "speak_1", self.node(original["run_id"], "speak_1"))
        self.assertEqual(self.uc("status")["phase"], "AWAIT_VOTE_START")

    def test_ordinary_workflow_accepts_original_callback_after_disconnect_grace(self):
        player = next(bot for bot in self.tokens if bot != self.manager)
        definition = {
            "name": "Review", "participants": {"worker": {"required": True}},
            "runtime": {"kind": "state_machine", "state_machine": {
                "defaults": {"max_attempts": 2, "node_timeout_ms": 60000},
                "nodes": {"review": {**bot_node("Review"), "final_output": True}},
            }},
        }
        response = self.story.post(f"/sessions/{self.sid}/state-machine-runs", {
            "definition_yaml": json.dumps(definition), "input": {"question": "Review this release"},
            "participant_bindings": {"worker": {"source": "manual", "bot_ids": [player]}},
        }, headers={"Authorization": "Bearer " + self.tokens[self.manager]})
        run = response["run"]["run_id"]
        frame = self.node(run, "review")
        self.sockets[player].close()
        self.assertEqual(self.connect_bot(self.tokens[player]), player)
        # An ordinary workflow keeps its original callback beyond the
        # two-second grace used for opted-in requests.
        time.sleep(2.5)
        self.reply(frame, "original review")
        self.story.wait("original callback accepted", lambda: self.status(run), lambda status: status == "completed")
        self.assertEqual(self.db.execute(
            "SELECT attempt,delivery_request_id FROM bcs_state_machine_node_runs "
            "WHERE run_id=? AND node_id='review'", (run,)).fetchone(), (0, frame["id"]))
        self.assertFalse(self.db.execute("SELECT 1 FROM bcs_messages WHERE message_type='run_result'").fetchall())

    def test_disconnect_retries_transient_node_failure_write(self):
        original = self.uc("open-round")
        run, node = original["run_id"], "speak_1"
        frame = self.node(run, node)
        player = frame["params"]["session_context"]["recipient"]
        self.assertNotEqual(player, self.manager)
        self.assertEqual(self.db.execute(
            "SELECT json_extract(snapshot_json, '$.runtime.state_machine.extensions.bcs_ws_worker_wait_ms') "
            "FROM bcs_state_machine_definition_snapshots WHERE run_id=?", (run,)).fetchone(), (15000,))
        # SQLite executes this Node CAS as a single autocommit statement.
        # RAISE(FAIL) keeps the marker inserted by the BEFORE trigger but
        # prevents the Node update. The next attempt can proceed immediately.
        with closing(sqlite3.connect(self.work / "bcs.db")) as db:
            db.execute("CREATE TABLE disconnect_fault (request_id TEXT PRIMARY KEY)")
            db.execute("""
                CREATE TRIGGER fail_first_disconnect BEFORE UPDATE OF status ON bcs_state_machine_node_runs
                WHEN OLD.node_id = 'speak_1' AND OLD.attempt = 0 AND OLD.status = 'running'
                  AND OLD.runtime_phase = 'waiting_provider' AND OLD.artifact_text IS NULL
                  AND NEW.status = 'failed' AND NEW.failure_action = 'fail_run'
                  AND NOT EXISTS (SELECT 1 FROM disconnect_fault)
                BEGIN
                    INSERT INTO disconnect_fault VALUES (OLD.delivery_request_id);
                    SELECT RAISE(FAIL, 'injected transient disconnect write failure');
                END
            """)
            try:
                started = time.monotonic()
                self.sockets[player].socket.shutdown(socket.SHUT_RDWR)
                self.story.wait("injected disconnect CAS failure", lambda: self.db.execute(
                    "SELECT request_id FROM disconnect_fault").fetchall(), lambda rows: rows == [(frame["id"],)])
            finally:
                db.execute("DROP TRIGGER fail_first_disconnect")
                db.execute("DROP TABLE disconnect_fault")
        self.recover_disconnected(original, node, player, started, frame)
        self.assertEqual(self.db.execute(
            "SELECT target_bot_id,status,attempt_no FROM bcs_message_deliveries WHERE source_message_id=?",
            (f"run-result:{run}",)).fetchall(), [(self.manager, "completed", 1)])

    def test_third_failure_stops_manual_and_automatic_retries(self):
        current = self.uc("open-round")
        for count in range(3):
            run = current["run_id"]
            first = self.node(run, "speak_1")
            player = first["params"]["session_context"]["recipient"]
            self.sockets[player].socket.shutdown(socket.SHUT_RDWR)
            result, args = self.notice(run, "failed", "node_failed", "speak_1")
            self.assertEqual(self.connect_bot(self.tokens[player]), player)
            status = self.uc("status", *args)
            self.assertEqual(status["retry_count"], count)
            if count == 2:
                self.assertEqual(status["recovery"], "exhausted")
                for source in (args, []):
                    stopped = self.uc("open-round", "--retry", *source)
                    self.assertFalse(stopped["submitted"])
                    self.assertEqual(stopped["recovery"], "exhausted")
            else:
                self.assertEqual(status["recovery"], "retry")
                # An operator retry and a subsequent notification share one budget.
                current = self.uc("open-round", "--retry", *(args if count else []))
                self.assertTrue(current["submitted"])
                self.assertEqual(current["retry_count"], count + 1)
                self.assertEqual(current["attempt"], count + 2)
            self.reply(result, "received")
            self.wait_delivery(f"run-result:{run}")
        self.assertEqual(len(self.runs()), 3)
        self.assertEqual(self.uc("status")["recovery"], "exhausted")

    def test_vote_lost_receipt_then_pk_cancel(self):
        self.finish_stage(self.uc("open-round")["run_id"])
        original = self.uc("open-vote")
        run = original["run_id"]
        self.reply(self.node(run, "vote_start"), "ready")
        for seat in self.bot_seats[:-1]:
            self.reply(self.node(run, f"vote_{seat}"), "我弃权")
        self.human_input(run, f"vote_{self.human}", "我弃权")
        node = f"vote_{self.bot_seats[-1]}"
        args = self.recover(original, node, self.node(run, node), vote=True)
        replay = self.uc("status", *args)
        self.assertEqual((replay["phase"], replay["recovery"]), ("AWAIT_PK_SPEAK_START", "ignored"))
        # The two PK speakers are Bots. This Run contains no protected HumanInput.
        pk = self.uc("open-round")
        self.assertEqual((pk["stage"], pk["kind"], pk["retry_count"]), ("pk", "speak", 1))
        self.node(pk["run_id"], f"speak_{self.bot_seats[0]}")
        before = self.runs()
        self.story.post(f"/state-machine-runs/{pk['run_id']}/cancel", {"reason": "private-cancellation"},
                        headers={"Authorization": "Bearer " + self.tokens[self.manager]})
        frame, args = self.notice(pk["run_id"], "aborted", "user_aborted")
        status = self.uc("status", *args)
        self.assertEqual((status["recovery"], status["retry_count"]), ("cancelled", 1))
        self.reply(frame, "cancelled")
        self.wait_delivery("run-result:" + pk["run_id"])
        self.assertEqual(self.runs(), before)

    def start_server(self):
        if getattr(self, self._testMethodName, None) not in (
                self.test_cancelled_tally_blocks_reveal_before_notice,
                self.test_active_tally_allows_reveal,
                self.test_completed_tally_allows_reveal):
            return super().start_server()
        # The file API builds absolute upload URLs from configuration.
        # Point them at this test's loopback server, never a developer stack.
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            config = self.config.read_text()
            self.assertTrue("port = 0\n" in config)
            self.assertTrue("127.0.0.1:21000/api/v1/collaboration" in config)
            config = config.replace("port = 0\n", f"port = {port}\n", 1)
            self.config.write_text(config.replace("127.0.0.1:21000", f"127.0.0.1:{port}"))
        super().start_server()
        self.assertEqual(self.story.args.base_url, f"http://127.0.0.1:{port}")

    def settle_regular_stage(self, round_no, outputs, *, vote=False):
        run = self.uc("open-vote" if vote else "open-round")["run_id"]
        if vote:
            self.reply(self.node(run, "vote_start"), "ready")
        kind = "vote" if vote else "speak"
        for seat, text in outputs.items():
            node = f"{kind}_{seat}"
            if seat == self.human:
                self.human_input(run, node, text)
            else:
                self.reply(self.node(run, node), text)
        final = self.node(run, "tally" if vote else "collect")
        prompt = final["params"]["session_context"]["message"]
        for seat, text in outputs.items():
            self.assertTrue(f"[{kind}_{seat}]\n{text}" in prompt, "missing player output")
        verdict = self.uc("votes-set" if vote else "speeches-set", "--round", str(round_no),
                          "--stage", "regular", "--attempt", "1", "--json", json.dumps(outputs))
        return run, final, verdict

    def complete_settled_stage(self, run, final):
        self.reply(final, "summary")
        echo = self.receive(self.manager)
        self.assertTrue("summary" in echo["params"]["session_context"]["message"])
        self.reply(echo, "received")
        self.wait_delivery(f"state-machine-result:{run}")
        self.assertEqual(self.status(run), "completed")

    def settle_deciding_bot_vote(self):
        # Eliminate the human in round one. Round two has no HumanInput
        # nodes, so the creator can cancel even while tally is still active.
        self.finish_stage(self.uc("open-round")["run_id"])
        ballots = {seat: f"我投{self.human}号" for seat in self.bot_seats}
        ballots[self.human] = "我弃权"
        run, final, result = self.settle_regular_stage(1, ballots, vote=True)
        self.assertEqual((result["phase"], result["eliminated"]["seat"]), ("AWAIT_NEXT_ROUND", self.human))
        self.complete_settled_stage(run, final)
        run, final, result = self.settle_regular_stage(2, {seat: f"偶尔遇到{seat}" for seat in self.bot_seats})
        self.assertEqual(result["phase"], "AWAIT_VOTE_START")
        self.complete_settled_stage(run, final)
        ballots = {seat: "我投1号" if seat != 1 else "我弃权" for seat in self.bot_seats}
        run, final, result = self.settle_regular_stage(2, ballots, vote=True)
        self.assertEqual((result["phase"], self.status(run)), ("FINISHED", "running"))
        return run, final

    def result_files(self):
        return self.db.execute(
            "SELECT owner_actor_id=? AS owned_by_referee,status FROM bcs_session_files WHERE session_id=? "
            "AND file_name LIKE 'undercover-result-%'", (self.manager, self.sid)).fetchall()

    def test_cancelled_tally_blocks_reveal_before_notice(self):
        run, _ = self.settle_deciding_bot_vote()
        self.story.post(f"/state-machine-runs/{run}/cancel", {"reason": "private-cancellation"},
                        headers={"Authorization": "Bearer " + self.tokens[self.manager]})
        self.assertEqual(self.status(run), "aborted")
        # The original tally activation has no notification args and has
        # not called status since BCS accepted the cancellation.
        result = self.uc("reveal")
        self.assertEqual(result.get("recovery"), "cancelled")
        self.assertFalse({"words", "seats", "finale_header"} & result.keys())
        self.assertEqual(self.result_files(), [])
        notice, _ = self.notice(run, "aborted", "user_aborted")
        self.reply(notice, "received")
        self.wait_delivery(f"run-result:{run}")

    def test_active_tally_allows_reveal(self):
        run, final = self.settle_deciding_bot_vote()
        self.assertTrue(self.uc("reveal").get("finale_header"))
        self.assertEqual(self.result_files(), [(1, "Ready")])
        self.complete_settled_stage(run, final)

    def test_completed_tally_allows_reveal(self):
        run, final = self.settle_deciding_bot_vote()
        self.complete_settled_stage(run, final)
        self.assertTrue(self.uc("reveal").get("finale_header"))
        self.assertEqual(self.result_files(), [(1, "Ready")])

    def disconnect_next_speaker(self, run):
        first = self.node(run, "speak_1")
        node = f"speak_{self.bot_seats[1]}"
        player, = self.db.execute(
            "SELECT assignee_bot_id FROM bcs_state_machine_node_runs WHERE run_id=? AND node_id=?",
            (run, node)).fetchone()
        self.assertNotIn(player, (self.manager, first["params"]["session_context"]["recipient"]))
        started = time.monotonic()
        self.sockets[player].socket.shutdown(socket.SHUT_RDWR)
        time.sleep(0.5)
        self.reply(first, "常在身边1")
        if self.human == 2:
            self.human_input(run, "speak_2", "常在身边2")
        self.story.wait("offline speaker pending", lambda: self.db.execute(
            "SELECT n.status,n.node_timeout_ms,c.status FROM bcs_state_machine_node_runs n "
            "JOIN bcs_collaboration_delivery_checkpoints c ON c.aggregate_id=n.run_id "
            "AND c.node_id=n.node_id AND c.aggregate_attempt=n.attempt "
            "WHERE n.run_id=? AND n.node_id=? AND c.operation_kind='bot_dispatch'",
            (run, node)).fetchone(), lambda row: row == ("running", 420000, "pending"))
        print(f"WS {node} pending {time.monotonic() - started:.3f}s after disconnect", flush=True)
        return node, player, started

    def test_next_speaker_stays_offline_until_replacement(self):
        original = self.uc("open-round")
        node, player, started = self.disconnect_next_speaker(original["run_id"])
        self.recover_disconnected(original, node, player, started)

    def test_next_speaker_reconnects_while_pending(self):
        run = self.uc("open-round")["run_id"]
        _, player, _ = self.disconnect_next_speaker(run)
        time.sleep(3)
        self.assertEqual(self.connect_bot(self.tokens[player]), player)
        self.finish_stage(run, done_through=self.bot_seats[1] - 1)
        self.assertEqual(self.runs(), [(run, self.gid, self.manager)])
        self.assertFalse(self.db.execute("SELECT 1 FROM bcs_messages WHERE message_type='run_result'").fetchall())

    def test_grace_and_undispatched_player(self):
        result = self.uc("open-round")
        run = result["run_id"]
        first = self.node(run, "speak_1")
        player = first["params"]["session_context"]["recipient"]
        # A different seat has no accepted request. Its disconnect cannot fail this Run.
        idle = next(b for b in self.sockets if b not in (player, self.manager))
        self.sockets[idle].close()
        start = time.monotonic()
        self.sockets[player].close()
        self.assertEqual(self.connect_bot(self.tokens[player]), player)
        self.reply(first, "常在身边1")
        self.assertLess(time.monotonic() - start, 2, "missed the callback grace period")
        self.assertEqual(self.connect_bot(self.tokens[idle]), idle)
        time.sleep(2.2)
        self.assertEqual(self.status(run), "running", self.db.execute(
            "SELECT node_id,status,runtime_phase FROM bcs_state_machine_node_runs WHERE run_id=?",
            (run,)).fetchall())
        self.finish_stage(run, done_through=1)
        self.assertEqual(self.uc("status")["phase"], "AWAIT_VOTE_START")
        # No failure checkpoint exists for a completed Run.
        stale = self.uc("status", "--sender", "bcs_state_machine", "--recipient", self.manager, "--run-id", run)
        self.assertEqual(stale["recovery"], "ignored")
        self.assertFalse(self.db.execute("SELECT 1 FROM bcs_messages WHERE message_type='run_result'").fetchall())

    def check_private_context(self, *, rebind):
        run = self.uc("open-round")["run_id"]
        player = self.node(run, "speak_1")["params"]["session_context"]["recipient"]
        other = next(bot for bot in self.sockets if bot not in (self.manager, player))
        self.queue_private_result(self.gid, other, run,
                                  lambda: self.sockets[player].socket.shutdown(socket.SHUT_RDWR), rebind)
        notice = self.receive(self.manager)
        params = notice["params"]
        self.assertEqual(params["session_context"]["message"], self.check_private_body(params, run))
        self.reply(notice, "received")
        ordinary = self.receive(self.manager)
        self.check_ordinary_body(ordinary["params"])
        self.reply(ordinary, "done")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions for the fixture helpers")
    unittest.main(verbosity=2)
