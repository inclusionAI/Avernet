#!/usr/bin/env python3
"""Run ten random player process failures against isolated local BCS instances.

The player owns its WebSocket in a child process. The referee harness runs the
real skill and CLI in response to the private Send. No model service is used.
"""

import multiprocessing
import secrets
import signal
import sys
import time
import unittest

from websockets.sync.client import connect

from undercover_recovery_story import UndercoverRecovery


def player_process(url, link):
    with link, connect(url, proxy=None, open_timeout=5) as ws:
        while True:
            method, value = link.recv()
            if method == "send":
                ws.send(value)
                link.send(None)
            else:
                link.send(ws.recv(timeout=value))


class PlayerSocket:
    """Forward the fixture's WS operations to the player that owns the connection."""

    def __init__(self, url):
        ctx = multiprocessing.get_context("spawn")
        self.link, child = ctx.Pipe()
        self.process = ctx.Process(target=player_process, args=(url, child))
        self.process.start()
        child.close()

    def send(self, data):
        self.link.send(("send", data))
        if not self.link.poll(10):
            raise TimeoutError("player did not send the frame")
        self.link.recv()  # Confirm the write before the harness can kill the player.

    def recv(self, timeout):
        self.link.send(("recv", timeout))
        if not self.link.poll(timeout + 1):
            raise TimeoutError("player did not receive the frame")
        return self.link.recv()

    def close(self):
        if self.process.is_alive():
            self.process.kill()
            self.process.join(5)
        self.link.close()


class PlayerDisconnect(UndercoverRecovery):
    def open_socket(self, url):
        # The manager connects first. Reconnects use the ordinary fixture.
        if len(self.sockets) != self.draw + 1:
            return super().open_socket(url)
        self.player = PlayerSocket(url)
        self.addCleanup(self.player.close)
        return self.player

    def runTest(self):
        target, = [bot for bot, ws in self.sockets.items() if ws is self.player]
        self.assertNotEqual(target, self.manager)
        if self.vote:
            self.finish_stage(self.uc("open-round")["run_id"])
        original = self.uc("open-vote" if self.vote else "open-round")
        run = original["run_id"]
        if self.vote:
            self.reply(self.node(run, "vote_start"), "ready")
        kind = "vote" if self.vote else "speak"
        text = "我弃权" if self.vote else "经常见到"
        accepted = None
        for seat in range(1, 7):
            node = f"{kind}_{seat}"
            if seat == self.human:
                self.human_input(run, node, text)
                continue
            frame = self.node(run, node)
            if frame["params"]["session_context"]["recipient"] == target:
                accepted = node, frame
                if not self.vote:
                    break  # Speeches are serial. Ballots arrive in parallel.
            else:
                self.reply(frame, text)
        self.assertIsNotNone(accepted)
        node, frame = accepted
        self.assertEqual(self.db.execute(
            "SELECT delivery_request_id FROM bcs_state_machine_node_runs WHERE run_id=? AND node_id=? "
            "AND assignee_bot_id=? AND runtime_phase='waiting_provider' AND artifact_text IS NULL",
            (run, node, target)).fetchall(), [(frame["id"],)])
        started = time.monotonic()
        self.player.close()
        self.assertEqual(self.player.process.exitcode, -signal.SIGKILL)
        self.recover_disconnected(original, node, target, started, frame, vote=self.vote)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions for the fixture helpers")
    draws = [secrets.randbelow(5) for _ in range(10)]
    print("Draws:", [f"P{i+1}" for i in draws], flush=True)
    suite = unittest.TestSuite()
    for index, draw in enumerate(draws):
        case = PlayerDisconnect()
        case.draw, case.vote = draw, bool(index % 2)
        suite.addTest(case)
    result = unittest.TextTestRunner(verbosity=2, failfast=True).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
