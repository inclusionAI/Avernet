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
import subprocess
import sys
import time
import unittest

from websockets.sync.client import connect

from run_result_story import IsolatedBcs
from reproduce import SKILL


HEADER = "[State Machine Run Result]"


class UndercoverRecovery(IsolatedBcs):
    def connect_bot(self, token=""):
        url = self.story.args.base_url.replace("http:", "ws:") + "/ws/bot"
        socket = self.enterContext(connect(url, proxy=None, open_timeout=5, close_timeout=2))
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

    def receive(self, bot):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            frame = json.loads(self.sockets[bot].recv(timeout=deadline - time.monotonic()))
            if frame.get("method") == "chat.send":
                self.assertEqual(frame["params"]["session_context"]["recipient"], bot)
                self.sockets[bot].send(json.dumps({"type": "res", "id": frame["id"],
                    "ok": True, "payload": {"run_id": frame["id"]}}))
                return frame
            self.assertNotIn(HEADER, json.dumps(frame))
        self.fail("no chat.send")

    def reply(self, frame, text):
        params = frame["params"]
        bot = params["session_context"]["recipient"]
        self.sockets[bot].send(json.dumps({"type": "event", "event": "chat", "payload": {
            "runId": frame["id"], "sessionId": params["bcs_session_id"],
            "seq": 1, "ts": int(time.time() * 1000), "state": "final", "content": text,
        }}))

    def uc(self, command, *args, error=None, lose_receipt=False, include_session=True):
        env = {"PATH": str(self.binary.parent) + os.pathsep + os.environ["PATH"],
               "HOME": str(self.work), "BOT_DATA_DIR": str(self.work),
               "BCN_BOT_TOKEN": self.tokens[self.manager],
               "BCN_BOT_UUID": self.manager,
               "BCS_API_BASE_URL": self.story.args.base_url, "NO_PROXY": "127.0.0.1"}
        if profile := os.environ.get("LLVM_PROFILE_FILE"):
            env["LLVM_PROFILE_FILE"] = profile
        if lose_receipt:
            # Run the actual CLI once. Only its submission response is lost.
            wrapper = self.work / "bcs-cli"
            wrapper.write_text(
                '#!/bin/sh\ncase " $* " in\n'
                '  *" collaborate run "*) echo submit >> "$HOME/submits"; exec "$REAL_CLI" "$@" >/dev/null ;;\n'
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
        if lose_receipt:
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

    def finish_stage(self, run, vote=False, attempt=1, first_done=False):
        # A 3:3 vote moves the game into PK. The regular vote must no longer
        # authorize a retry once that decision has been recorded.
        if vote:
            self.reply(self.node(run, "vote_start"), "ready")
        kind = "vote" if vote else "speak"
        outputs = {}
        voters = [self.bot_seats[0], *[i for i in range(1, 7) if i not in self.bot_seats[:2]][:2]]
        for seat in range(1, 7):
            target = self.bot_seats[1] if seat in voters else self.bot_seats[0]
            text = f"我投{target}号" if vote else f"常在身边{seat}"
            outputs[str(seat)] = text
            if first_done and seat == 1:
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
        summary = self.uc(command, "--round", "1", "--stage", "regular",
                          "--attempt", str(attempt), "--json", json.dumps(received))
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

    def notice(self, run, status, reason, node=None):
        frame = self.receive(self.manager)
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
        run = original["run_id"]
        before = self.runs()
        player = frame["params"]["session_context"]["recipient"]
        self.assertNotEqual(player, self.manager)
        started = time.monotonic()
        # Cut TCP without a WebSocket close frame, as on an abrupt process exit.
        self.sockets[player].socket.shutdown(socket.SHUT_RDWR)
        result, args = self.notice(run, "failed", "node_failed", node)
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

    def test_speech(self):
        original = self.uc("open-round")
        self.recover(original, "speak_1", self.node(original["run_id"], "speak_1"))
        self.assertEqual(self.uc("status")["phase"], "AWAIT_VOTE_START")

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
        self.finish_stage(run, first_done=True)
        self.assertEqual(self.uc("status")["phase"], "AWAIT_VOTE_START")
        self.assertFalse(self.db.execute("SELECT 1 FROM bcs_messages WHERE message_type='run_result'").fetchall())


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions for the fixture helpers")
    unittest.main(verbosity=2)
