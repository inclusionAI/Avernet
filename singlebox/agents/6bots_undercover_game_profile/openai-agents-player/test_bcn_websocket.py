"""Exercise the player's actual WebSocket entry point with a local BCN peer."""

import asyncio
import json
import time
import unittest
from unittest.mock import patch

from websockets.asyncio.server import serve
from websockets.datastructures import Headers
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response

from main import Settings, run
from test_player import BOT, SESSION, VOTE, abort_task, pk_task, send_task


class WebSocketTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        gate = patch("main.membership", return_value=(SESSION.partition(":")[0], {BOT: "worker"}))
        self.membership = gate.start()
        self.addCleanup(gate.stop)
        self.sockets = asyncio.Queue()
        self.server = await serve(self.accept, "127.0.0.1", 0)
        self.addAsyncCleanup(self.close_server)

    async def accept(self, socket):
        await self.sockets.put(socket)
        await socket.wait_closed()

    async def close_server(self):
        self.server.close()
        await self.server.wait_closed()

    async def start_player(self, decide, scope=None):
        port = self.server.sockets[0].getsockname()[1]
        config = Settings(f"ws://127.0.0.1:{port}", BOT, "fixture", "fixture", None, "fixture", scope=scope)
        model = patch("main.AgentsPlayer", return_value=decide)
        model.start()
        self.addCleanup(model.stop)
        player = asyncio.create_task(run(config))
        self.addAsyncCleanup(self.stop_player, player)

    async def stop_player(self, player):
        player.cancel()
        await asyncio.gather(player, return_exceptions=True)

    async def read_frame(self, socket):
        return json.loads(await asyncio.wait_for(socket.recv(), 5))

    async def connect_player(self):
        socket = await asyncio.wait_for(self.sockets.get(), 5)
        hello = await self.read_frame(socket)
        self.assertEqual(hello["method"], "bot.connect")
        self.assertEqual(hello["params"]["protocol_version"], 3)
        self.assertEqual(hello["params"]["token"], "fixture")
        await socket.send(json.dumps({
            "type": "res",
            "id": hello["id"],
            "ok": True,
            "payload": {
                "bot_uuid": BOT,
                "protocol_version": 3,
                "capabilities": {"unified_run_events": True, "canonical_session_id": True},
            },
        }))
        return socket

    async def send_vote(self, socket, run_id, request_id, text=VOTE, **overrides):
        frame = send_task(run_id, text, **overrides)
        frame["id"] = request_id
        await socket.send(json.dumps(frame))
        self.assertEqual(await self.read_frame(socket), {
            "type": "res",
            "id": request_id,
            "ok": True,
            "payload": {"run_id": run_id},
        })

    async def assert_vote(self, socket, run_id):
        event = await self.read_frame(socket)
        self.assertEqual((event["type"], event["event"]), ("event", "chat"))
        payload = event["payload"]
        self.assertEqual(
            (payload["runId"], payload["sessionId"], payload["state"], payload["content"]),
            (run_id, SESSION, "final", "我投2号"),
        )

    async def test_room_and_exercise_scope_precede_idempotency(self):
        calls = []

        async def decide(task, session, audit):
            calls.append(session)
            return "我投2号"

        await self.start_player(decide, SESSION)
        socket = await self.connect_player()
        for sid in ("foreign:room", SESSION + "-other", SESSION + ":another"):
            for method in ("chat.send", "chat.abort", "chat.inject", "chat.history"):
                message = send_task("same-key", VOTE, session_key=sid, bcs_session_id=sid)
                await socket.send(json.dumps(dict(message, method=method)))
                self.assertEqual((await self.read_frame(socket))["error"]["code"], "SCOPE_MISMATCH")
        self.assertFalse(calls)
        await socket.send(json.dumps(send_task("same-key", VOTE)))
        self.assertTrue((await self.read_frame(socket))["ok"])
        self.assertEqual((await self.read_frame(socket))["payload"]["state"], "final")
        self.assertEqual(calls, [SESSION])

    async def test_socket_override_cannot_replace_the_identity_registry(self):
        config = Settings("ws://proxy", BOT, "fixture", "fixture", None, "fixture", registry="ws://localhost")
        self.membership.side_effect = ValueError("shared")
        with patch("main.connect") as connect, self.assertRaisesRegex(ValueError, "shared"):
            await run(config)
        self.membership.assert_called_once_with(config.registry, BOT, "fixture")
        connect.assert_not_called()

    async def test_reconnect_rechecks_membership_before_next_socket(self):
        config = Settings("ws://localhost", BOT, "fixture", "fixture", None, "fixture")
        self.membership.side_effect = [("g", {}), ("different", {})]
        with patch("main.connect", side_effect=OSError) as connect, patch("main.asyncio.sleep"):
            with self.assertRaisesRegex(RuntimeError, "独占"):
                await run(config)
            connect.assert_called_once()

    async def test_retry_temporary_upgrade_failure_but_stop_on_auth_rejection(self):
        config = Settings("ws://127.0.0.1", BOT, "fixture", "fixture", None, "fixture")
        errors = [InvalidStatus(Response(code, "fixture", Headers())) for code in (503, 401)]
        with patch("main.connect", side_effect=errors) as connect, patch("main.asyncio.sleep") as sleep:
            with self.assertRaises(InvalidStatus) as exc:
                await run(config)
        self.assertEqual(exc.exception.response.status_code, 401)
        self.assertEqual(connect.call_count, 2)
        sleep.assert_awaited_once_with(1)

    async def test_unfinished_vote_can_resume_with_original_deadline(self):
        await self.interrupt_vote("resume")

    async def test_abort_before_redelivery_prevents_a_second_model_call(self):
        await self.interrupt_vote("abort")

    async def test_redelivery_cannot_renew_a_lost_deadline(self):
        await self.interrupt_vote("expired")

    async def interrupt_vote(self, action):
        deadlines = []
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def decide(task, session, audit):
            deadlines.append(task.deadline)
            if len(deadlines) == 1:
                started.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    cancelled.set()
                    return "我投1号"
            return "我投2号"

        # Use one real reconnect per case. Confirm the old model is cancelled first.
        await self.start_player(decide)
        first = await self.connect_player()
        await self.send_vote(first, action, "first", timeout_ms=30000)
        await asyncio.wait_for(started.wait(), 2)
        await first.close()
        second = await self.connect_player()
        await asyncio.wait_for(cancelled.wait(), 2)
        other = "grp:other"
        await second.send(json.dumps(send_task(action, VOTE, session_key=other, bcs_session_id=other)))
        self.assertEqual((await self.read_frame(second))["error"]["code"], "SCOPE_MISMATCH")
        if action == "abort":
            await second.send(json.dumps(abort_task(action)))
            self.assertEqual((await self.read_frame(second))["payload"]["state"], "aborted")
            self.assertTrue((await self.read_frame(second))["payload"]["aborted"])
            await self.send_vote(second, action, "after-abort")
        elif action == "expired":
            with patch("bcn.time", wraps=time) as clock:
                clock.monotonic.return_value = deadlines[0] + 1
                for _ in range(2):
                    await second.send(json.dumps(send_task(action, VOTE)))
                    self.assertEqual((await self.read_frame(second))["error"]["code"], "TIMEOUT")
                await second.send(json.dumps(abort_task(action)))
                self.assertFalse((await self.read_frame(second))["payload"]["aborted"])
        else:
            await second.send(json.dumps(send_task(action, pk_task())))
            self.assertFalse((await self.read_frame(second))["ok"])
            await self.send_vote(second, action, "same", timeout_ms=60000)
            await self.assert_vote(second, action)
            self.assertLessEqual(deadlines[1], deadlines[0])
            await self.send_vote(second, action, "already-final")
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(second.recv(), .1)
        self.assertEqual(len(deadlines), 2 if action == "resume" else 1)

    async def test_replayed_run_after_reconnect_does_not_produce_a_vote(self):
        calls = []

        async def decide(task, session, audit):
            calls.append((task.node, session))
            return "我投2号"

        await self.start_player(decide)
        first = await self.connect_player()
        await self.send_vote(first, "original", "send-first")
        await self.assert_vote(first, "original")
        await first.close()

        second = await self.connect_player()
        await self.send_vote(second, "original", "send-replayed")
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(second.recv(), 0.2)

        await second.send(json.dumps(abort_task("original")))
        reply = await self.read_frame(second)
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["payload"], {"aborted": False, "aborted_run_ids": []})

        await self.send_vote(second, "next", "send-next")
        await self.assert_vote(second, "next")
        self.assertEqual(calls, [("vote_4", SESSION), ("vote_4", SESSION)])

    async def test_structured_task_precedes_display_context(self):
        inputs = []

        async def decide(task, session, audit):
            inputs.append(task.text)
            return "我投2号"

        await self.start_player(decide)
        socket = await self.connect_player()
        display = "〔群上下文〕\n上一轮投票已经结束。"
        frame = send_task("structured", display, session_context={"recipient": BOT, "message": VOTE})
        await socket.send(json.dumps(frame))
        reply = await self.read_frame(socket)
        self.assertTrue(reply["ok"], reply)
        await self.assert_vote(socket, "structured")
        self.assertEqual(inputs, [VOTE])

    async def test_wrong_group_cannot_consume_a_run_id_or_send_a_word_to_the_model(self):
        seen = []

        async def decide(task, session, audit):
            seen.append((session, task.word))
            return "我投2号"

        await self.start_player(decide)
        socket = await self.connect_player()
        foreign = VOTE.replace("手电筒", "隔壁桌的假词")
        await socket.send(json.dumps(send_task("retry", foreign, bcs_group_id="grp-other")))
        self.assertEqual((await self.read_frame(socket)).get("error", {}).get("code"), "INVALID_REQUEST")
        await socket.send(json.dumps(send_task("retry", VOTE, bcs_group_id="grp-test")))
        self.assertTrue((await self.read_frame(socket))["ok"])
        await self.assert_vote(socket, "retry")
        self.assertEqual(seen, [(SESSION, "手电筒")])

    async def test_dispatched_eulogy_uses_session_as_group_and_channel_as_thread(self):
        seen = []

        async def decide(task, session, audit):
            seen.append((task.kind, session))
            return "我怀疑一号。"

        await self.start_player(decide)
        socket = await self.connect_player()
        # build_task_dispatch_frame uses the task ID when idempotency_key is null.
        frame = send_task("farewell", "", bcs_group_id=SESSION, idempotency_key=None,
                          session_context={"session_id": SESSION, "recipient": BOT,
                                           "message": "你在第 1 轮被投出局了。"},
                          channel={"thread_id": "grp-test"})
        for part, key, wrong in (("channel", "thread_id", "grp-other"),
                                 ("channel", "thread_id", None),
                                 ("session_context", "session_id", "grp-test:another")):
            fields = frame["params"][part]
            original, fields[key] = fields[key], wrong
            await socket.send(json.dumps(frame))
            self.assertEqual((await self.read_frame(socket))["error"]["code"], "INVALID_REQUEST")
            fields[key] = original
        await socket.send(json.dumps(frame))
        reply = await self.read_frame(socket)
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(reply["payload"]["run_id"], frame["id"])
        result = (await self.read_frame(socket))["payload"]
        self.assertEqual((result["sessionId"], result["state"], result["content"]), (SESSION, "final", "我怀疑一号。"))
        self.assertEqual(seen, [("eulogy", SESSION)])

    async def test_wire_timestamp_rejects_expired_and_shortens_remaining_budget(self):
        budgets = []

        async def decide(task, session, audit):
            budgets.append(task.deadline - time.monotonic())
            return "我投2号"

        await self.start_player(decide)
        socket = await self.connect_player()

        def dated_vote(run_id, age_ms):
            frame = send_task(run_id, VOTE, timeout_ms=3000)
            frame["params"]["message"]["timestamp"] = time.time_ns() // 1_000_000 - age_ms
            return frame

        await socket.send(json.dumps(dated_vote("expired", 3800)))
        error = await self.read_frame(socket)
        self.assertFalse(error["ok"])
        self.assertEqual(error["error"]["code"], "TIMEOUT")
        self.assertEqual(budgets, [])

        for malformed in (None, True, "1700000000000", -1):
            with self.subTest(timestamp=malformed):
                frame = dated_vote("malformed", 0)
                frame["params"]["message"]["timestamp"] = malformed
                await socket.send(json.dumps(frame))
                rejected = await self.read_frame(socket)
                self.assertFalse(rejected["ok"])
                self.assertEqual(rejected["error"]["code"], "INVALID_REQUEST")
        self.assertEqual(budgets, [])

        for run_id, age in (("part-spent", 1900), ("ahead-of-clock", -5000)):
            await socket.send(json.dumps(dated_vote(run_id, age)))
            self.assertTrue((await self.read_frame(socket))["ok"])
            await self.assert_vote(socket, run_id)
        self.assertGreater(budgets[0], 0)
        self.assertLessEqual(budgets[0], 1.11)
        self.assertLessEqual(budgets[1], 3.0)

        await socket.send(json.dumps(dated_vote("part-spent", 4000)))
        self.assertEqual((await self.read_frame(socket))["payload"], {"run_id": "part-spent"})
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(socket.recv(), 0.1)
        self.assertEqual(len(budgets), 2)

    async def test_manager_dispatch_uses_epoch_seconds_and_default_budget(self):
        calls = []

        async def decide(task, session, audit):
            calls.append(task.node)
            return "我投2号"

        await self.start_player(decide)
        socket = await self.connect_player()
        for run_id, age in (("old-dispatch", 181), ("fresh-dispatch", 1)):
            frame = send_task(run_id, VOTE)
            frame["params"]["timeout_ms"] = None
            frame["params"]["message"]["timestamp"] = int(time.time()) - age
            await socket.send(json.dumps(frame))
            receipt = await self.read_frame(socket)
            if age > 180:
                self.assertFalse(receipt["ok"])
                self.assertEqual(receipt["error"]["code"], "TIMEOUT")
                self.assertEqual(calls, [])
            else:
                self.assertTrue(receipt["ok"])
                await self.assert_vote(socket, run_id)
        self.assertEqual(calls, ["vote_4"])

    async def test_vote_deadline_abstains_only_when_the_referee_allows_it(self):
        cancelled = asyncio.Event()
        release = asyncio.Event()
        late = asyncio.Event()

        async def decide(task, session, audit):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
                late.set()
                return "我投2号"

        await self.start_player(decide)
        socket = await self.connect_player()
        pk = VOTE.replace("第 1 轮投票", "第 1 轮 PK 投票")
        heard = VOTE.replace('{"round": 1}', '{"round": 1,"history":[{"speeches":{"2":"要装两节。"}}]}')
        for run_id, text, state in (("normal", VOTE, "final"), ("heard", heard, "final"), ("pk", pk, "error")):
            with self.subTest(run_id=run_id):
                cancelled.clear()
                release.clear()
                late.clear()
                await self.send_vote(socket, run_id, f"send-{run_id}", text, timeout_ms=600)
                try:
                    packet = (await self.read_frame(socket))["payload"]
                    self.assertEqual((packet["runId"], packet["sessionId"], packet["state"]), (run_id, SESSION, state))
                    if state == "final":
                        self.assertEqual(packet["content"], "我投2号" if run_id == "heard" else "我弃权")
                    else:
                        self.assertEqual(packet["errorCode"], "TIMEOUT")
                    await asyncio.wait_for(cancelled.wait(), 2)
                finally:
                    release.set()
                    await asyncio.wait_for(late.wait(), 2)
                with self.assertRaises(asyncio.TimeoutError):
                    await asyncio.wait_for(socket.recv(), 0.1)

    async def test_reserved_pk_vote_loses_to_abort_and_cannot_be_overwritten(self):
        entered, cancelled, release, returned = (asyncio.Event() for _ in range(4))

        async def slow(task, session, audit):
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
                audit("vote_evidence", seat=2, basis="card", refs=["C2"])
                returned.set()
                return "我投2号"

        await self.start_player(slow)
        socket = await self.connect_player()
        for run_id in ("cancel-pk", "timeout-pk"):
            for signal in (entered, cancelled, release, returned):
                signal.clear()
            await self.send_vote(socket, run_id, "send-" + run_id, pk_task(), timeout_ms=700)
            try:
                await asyncio.wait_for(entered.wait(), 2)
                if run_id == "cancel-pk":
                    await socket.send(json.dumps(abort_task(run_id)))
                payload = (await self.read_frame(socket))["payload"]
                self.assertEqual(payload["runId"], run_id)
                if run_id == "cancel-pk":
                    self.assertEqual(payload["state"], "aborted")
                    self.assertNotIn("content", payload)
                    self.assertTrue((await self.read_frame(socket))["payload"]["aborted"])
                else:
                    self.assertEqual(payload["state"], "final")
                    self.assertIn(payload["content"], ("我投1号", "我投2号"))
                await asyncio.wait_for(cancelled.wait(), 2)
            finally:
                release.set()
            with self.assertLogs("bcn", level="INFO") as captured:
                await asyncio.wait_for(returned.wait(), 2)
                await self.send_vote(socket, run_id, "replay-" + run_id, pk_task())
                with self.assertRaises(asyncio.TimeoutError):
                    await asyncio.wait_for(socket.recv(), 0.2)
            self.assertEqual([json.loads(r.getMessage())["event"] for r in captured.records],
                             ["late_result_discarded"])

    async def test_abort_discards_late_vote_on_the_wire(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()
        release = asyncio.Event()
        finished = asyncio.Event()

        async def decide(task, session, audit):
            if started.is_set():
                return "我投2号"
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
            finished.set()
            return "我投1号"

        await self.start_player(decide)
        try:
            socket = await self.connect_player()
            await self.send_vote(socket, "cancelled", "send-slow")
            await asyncio.wait_for(started.wait(), 5)

            await socket.send(json.dumps(abort_task("cancelled", "grp-test:deadbeef")))
            rejected = await self.read_frame(socket)
            self.assertEqual(rejected["error"]["code"], "SCOPE_MISMATCH")
            self.assertFalse(cancelled.is_set())

            await socket.send(json.dumps(abort_task("cancelled")))
            event = await self.read_frame(socket)
            self.assertEqual(event["event"], "chat")
            self.assertEqual(
                (event["payload"]["state"], event["payload"]["runId"], event["payload"]["sessionId"]),
                ("aborted", "cancelled", SESSION),
            )
            response = await self.read_frame(socket)
            self.assertEqual(response["payload"], {"aborted": True, "aborted_run_ids": ["cancelled"]})
            await asyncio.wait_for(cancelled.wait(), 5)

            await self.send_vote(socket, "new", "send-new")
            await self.assert_vote(socket, "new")
            release.set()
            await asyncio.wait_for(finished.wait(), 5)
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(socket.recv(), 0.2)
        finally:
            release.set()
