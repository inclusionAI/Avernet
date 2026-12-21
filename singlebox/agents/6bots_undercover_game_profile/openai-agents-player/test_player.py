import asyncio
from collections import OrderedDict
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from bcn import BotConnection, request
from player import InvalidOutput, parse_task, validate_output
from prepare_profile import prepare

SESSION = "grp-test:a1b2c3d4"
BOT = "xiaoman"
SPEECH = (
    "[from:BCS State Machine][State Machine Task]\nnode_id: speak_4\ndisplay_name: 4号发言\n"
    "\n[Input]\n{\"round\": 1}\n\n[Upstream Outputs]\n[speak_1]\n常见在桌边。\n"
    "\n[Instruction]\n你是 4 号，你的词是【手电筒】。第 1 轮发言。\n"
    "输出一句话，不超过 25 字，描述你的词。\n"
)
VOTE = (
    "[State Machine Task]\nnode_id: vote_4\ndisplay_name: 4号投票\n"
    "\n[Input]\n{\"round\": 1}\n\n[Instruction]\n"
    "第 1 轮投票。只输出「我投N号」或「我弃权」。\n"
    "你是 4 号，词是【手电筒】。全场：1号、2号、4号。\n可以投：1号、2号；不能投自己。"
)


def pk_task(*, choices=(1, 2), snapshots=((1, 2),), current=1):
    history = [{"round": current, "stage": "pk", "speeches": [
        {"seat": seat, "text": f"第{seat}条公开线索"} for seat in speakers
    ]} for speakers in snapshots]
    data = json.dumps({"round": 1, "phase": "PK 投票", "history": history}, ensure_ascii=False)
    return (VOTE.replace("第 1 轮投票", "第 1 轮 PK 投票")
            .replace("或「我弃权」", "，禁止弃权")
            .replace("可以投：1号、2号", "可以投：" + "、".join(f"{seat}号" for seat in choices))
            .replace('{"round": 1}', data))


class Socket:
    def __init__(self):
        self.sent = []
        self.incoming = asyncio.Queue()

    async def send(self, message):
        self.sent.append(json.loads(message))

    async def recv(self):
        return await self.incoming.get()


def send_task(run_id, text, **overrides):
    return request("chat.send", {
        "session_key": SESSION,
        "bcs_session_id": SESSION,
        "idempotency_key": run_id,
        "session_context": {"recipient": BOT},
        "message": {"content": [{"type": "text", "text": text}]},
        **overrides,
    }, "send-" + run_id)


def abort_task(run_id, session=SESSION):
    return request("chat.abort", {"session_key": session, "run_id": run_id}, "abort-" + run_id)


def terminals(socket):
    return [frame["payload"] for frame in socket.sent if frame.get("event") == "chat"]


class RulesTest(unittest.TestCase):
    def test_speech_respects_length_and_secret(self):
        task = parse_task(SPEECH)
        self.assertEqual(task.node, "speak_4")
        self.assertEqual(validate_output(task, "停电时常有人想起它。", task.word), "停电时常有人想起它。")
        for output in ("电筒很好用", "手里握着，没电就是一截圆筒", "太" * 26, "第一句。又一句"):
            with self.subTest(output=output), self.assertRaises(InvalidOutput):
                validate_output(task, output, task.word)

    def test_whole_line_bold_is_plain_text_before_bcs_delivery(self):
        task = parse_task(SPEECH)
        line = "平时总在抽屉里安静地等待着使用"
        self.assertEqual((len(f"**{line}**"), len(line)), (19, 15))
        self.assertEqual(validate_output(task, f"**{line}**", task.word), line)
        self.assertEqual(validate_output(task, "** " + "短" * 25 + " **", task.word), "短" * 25)
        # Removing the markers never waives length, word or single-line checks.
        for text in ("**手电筒**", "**" + "长" * 26 + "**", "**前一句。后一句**", "**", "****",
                     "**说明**正文", "**前半**和**后半**", "**正文", "**前\n后**", "**前\u2028后**", "**发言：正文**"):
            with self.subTest(text=text), self.assertRaises(InvalidOutput):
                validate_output(task, text, task.word)
        with self.assertRaises(InvalidOutput):
            validate_output(parse_task(VOTE), "**我投2号**", task.word)

    def test_vote_only_returns_canonical_legal_choices(self):
        task = parse_task(VOTE)
        self.assertEqual(validate_output(task, "我投 2 号", task.word), "我投2号")
        self.assertEqual(validate_output(task, "我弃权", task.word), "我弃权")
        pk = parse_task(VOTE.replace("第 1 轮投票", "第 1 轮 PK 投票"))
        for candidate, output in ((task, "我投4号"), (task, "我投2号，因为很可疑"), (pk, "我弃权")):
            with self.subTest(output=output), self.assertRaises(InvalidOutput):
                validate_output(candidate, output, task.word)


class ProfileTest(unittest.TestCase):
    def test_profile_modes_preserve_all_original_ports_and_one_manager(self):
        with TemporaryDirectory() as tmp:
            output = Path(tmp)
            for separate in (False, True, False):
                prepare(output, separate)
                names = ["before-xiaoman", "after-xiaoman"]
                if separate:
                    names.insert(0, "referee-only")
                occupied = {}
                for name in names:
                    manifest = json.loads((output / name / "bots.json").read_text())
                    for i, bot in enumerate(manifest["bots"]):
                        self.assertNotIn(bot["source"], occupied)
                        occupied[bot["source"]] = manifest["port_start"] + i * manifest["port_step"]
                self.assertEqual(sorted(occupied.values()), [30801, 30811, 30831, 30841, 30851])
                self.assertEqual(occupied["referee"], 30801)

    def test_single_seat_profile_can_stop_and_restore_only_xiaoman(self):
        original = Path(__file__).resolve().parent.parent
        manifest = json.loads((original / "bots.json").read_text())
        slot, player = next((i, bot) for i, bot in enumerate(manifest["bots"])
                            if bot["source"] == "player-xiaoman")
        with TemporaryDirectory() as directory:
            output = Path(directory)
            prepare(output, xiaoman_only=True)
            prepare(output, xiaoman_only=True)
            self.assertEqual(list(output.iterdir()), [output / "xiaoman-only"])
            profile = output / "xiaoman-only"
            expected = {**manifest, "bots": [player],
                        "port_start": manifest["port_start"] + slot * manifest["port_step"]}
            self.assertEqual(json.loads((profile / "bots.json").read_text()), expected)
            self.assertEqual((profile / player["source"]).resolve(), original / player["source"])

    def test_replacement_keeps_the_other_gateway_ports(self):
        original = Path(__file__).resolve().parent.parent
        source = json.loads((original / "bots.json").read_text())

        def ports(manifest):
            return {
                bot["source"]: manifest["port_start"] + index * manifest["port_step"]
                for index, bot in enumerate(manifest["bots"])
            }

        expected = ports(source)
        del expected["player-xiaoman"]
        with TemporaryDirectory() as directory:
            output = Path(directory)
            prepare(output)
            prepare(output)
            actual = {}
            for path in output.glob("*/bots.json"):
                roster = json.loads(path.read_text())
                actual.update(ports(roster))
                for bot in roster["bots"]:
                    self.assertEqual((path.parent / bot["source"]).resolve(), original / bot["source"])
            self.assertEqual(actual, expected)


class RunTest(unittest.IsolatedAsyncioTestCase):
    async def test_reader_detects_disconnect_before_a_ready_vote_can_write(self):
        class LostPeer(Socket):
            closed = False

            async def recv(self):
                item = await self.incoming.get()
                if item is None:
                    self.closed = True
                    raise ConnectionError
                return item

            async def send(self, message):
                await super().send(message)
                if self.closed:
                    raise ConnectionError

        socket = LostPeer()
        history = OrderedDict()

        async def decide(task, session, audit):
            socket.incoming.put_nowait(None)
            return "我投2号"

        await socket.incoming.put(json.dumps(send_task("same", VOTE)))
        first = BotConnection(socket, BOT, decide, history)
        with patch.object(first, "handshake"), self.assertRaises(ConnectionError):
            await asyncio.wait_for(first.serve("fixture"), 2)
        self.assertEqual(terminals(socket), [])
        peer = BotConnection(Socket(), BOT, decide, history)
        await peer.handle(send_task("same", VOTE))
        await peer.pending["same"].job
        self.assertEqual([v["content"] for v in terminals(peer.socket)], ["我投2号"])

    async def test_a_failed_write_cannot_consume_the_next_queued_vote(self):
        class FailedSocket(Socket):
            async def send(self, message):
                if json.loads(message)["type"] == "event":
                    await super().send(message)
                    raise ConnectionError
                await super().send(message)

        async def decide(task, session, audit):
            return "我投2号"

        history, old = OrderedDict(), FailedSocket()
        bot = BotConnection(old, BOT, decide, history)
        await bot.handle(send_task("writing", VOTE))
        await bot.handle(send_task("waiting", VOTE))
        await asyncio.gather(*(run.job for run in bot.pending.values()), return_exceptions=True)
        self.assertEqual([event["runId"] for event in terminals(old)], ["writing"])
        socket = Socket()
        peer = BotConnection(socket, BOT, decide, history)
        await peer.handle(send_task("writing", VOTE))
        await peer.handle(send_task("waiting", VOTE))
        await peer.pending["waiting"].job
        self.assertEqual([event["runId"] for event in terminals(socket)], ["waiting"])

    async def test_abort_waiting_on_a_failed_writer_can_only_replay_cancellation(self):
        class FailedWriter(Socket):
            async def send(self, message):
                if json.loads(message).get("id") == "busy":
                    await release.wait()
                    raise ConnectionError
                await super().send(message)

        async def stalled(*_):
            await asyncio.Future()

        for retry in ("abort", "send"):
            with self.subTest(retry=retry):
                release = asyncio.Event()
                history, old, new = OrderedDict(), FailedWriter(), Socket()
                bot = BotConnection(old, BOT, stalled, history)
                await bot.handle(send_task("queued", VOTE))
                job = bot.pending["queued"].job
                writer = asyncio.create_task(bot.response("busy", {}))
                blocked = asyncio.create_task(bot.handle(abort_task("queued")))
                await asyncio.sleep(0)
                self.assertFalse(blocked.done())
                release.set()
                with self.assertRaises(ConnectionError):
                    await writer
                await asyncio.gather(job, return_exceptions=True)
                with self.assertRaises(ConnectionError):
                    await blocked
                self.assertFalse(terminals(old))
                history.update((str(i), SESSION) for i in range(1023))
                peer = BotConnection(new, BOT, self.fail, history)
                await peer.handle(abort_task("queued", "other:session"))
                self.assertEqual(new.sent[-1]["error"]["code"], "SCOPE_MISMATCH")
                if retry == "send":
                    await peer.handle(send_task("queued", SPEECH))
                    self.assertFalse(new.sent[-1]["ok"])
                    await peer.handle(send_task("queued", VOTE))
                else:
                    await peer.handle(abort_task("queued"))
                    self.assertTrue(new.sent[-1]["payload"]["aborted"])
                self.assertEqual(next(reversed(history)), "queued")
                self.assertEqual(len(history), 1024)
                await peer.handle(send_task("queued", VOTE))
                await peer.handle(abort_task("queued"))
                self.assertFalse(new.sent[-1]["payload"]["aborted"])
                self.assertFalse(peer.pending)
                self.assertEqual([(row["runId"], row["state"]) for row in terminals(new)],
                                 [("queued", "aborted")])

    async def test_abort_refreshes_the_history_of_an_interrupted_run(self):
        async def decide(task, session, audit):
            return "我投2号"

        history = OrderedDict()
        first = BotConnection(Socket(), BOT, decide, history)
        await first.handle(send_task("original", VOTE))
        run = first.pending["original"]
        first.claim(run, "disconnected")
        run.job.cancel()
        await asyncio.gather(run.job, return_exceptions=True)
        history.update((str(i), SESSION) for i in range(1023))
        socket = Socket()
        second = BotConnection(socket, BOT, decide, history)
        await second.handle(abort_task("original"))
        await second.handle(send_task("next", VOTE))
        await second.pending["next"].job
        await second.handle(send_task("original", VOTE))
        if second.pending:
            await second.pending["original"].job
        self.assertEqual(len(history), 1024)
        self.assertEqual([(x["runId"], x["state"]) for x in terminals(socket)],
                         [("original", "aborted"), ("next", "final")])

    async def test_disconnect_during_ack_or_final_never_leaves_an_orphan_writer(self):
        for fail_at in ("ack", "final"):
            with self.subTest(fail_at=fail_at):
                await self.disconnect_while_writing(fail_at)

    async def disconnect_while_writing(self, fail_at):
        history, calls = OrderedDict(), []
        writing, released = asyncio.Event(), asyncio.Event()

        class Dropped(Socket):
            async def send(self, message):
                if fail_at == "ack":
                    raise ConnectionError
                if json.loads(message)["type"] == "event":
                    writing.set()
                    try:
                        await asyncio.Future()
                    finally:
                        released.set()
                await super().send(message)

            async def recv(self):
                if not self.sent:
                    return json.dumps(send_task("same", VOTE))
                await writing.wait()
                raise ConnectionError

        async def decide(task, session, audit):
            calls.append(task.node)
            return "我投2号"

        bot = BotConnection(Dropped(), BOT, decide, history)
        with patch.object(bot, "handshake"), self.assertRaises(ConnectionError):
            await asyncio.wait_for(bot.serve("fixture"), 2)
        self.assertEqual(released.is_set(), fail_at == "final")
        socket = Socket()
        new = BotConnection(socket, BOT, decide, history)
        await new.handle(send_task("same", VOTE))
        if "same" in new.pending:
            await asyncio.wait_for(new.pending["same"].job, 2)
        self.assertEqual(calls, ["vote_4"])
        self.assertEqual(len(terminals(socket)), int(fail_at == "ack"))

    async def check_queued_vote(self, scenario, state, content):
        blocked, release, ready, sent = (asyncio.Event() for _ in range(4))

        class SlowSocket(Socket):
            async def send(self, message):
                frame = json.loads(message)
                if frame["type"] == "event":
                    if frame["payload"]["runId"] == "first":
                        blocked.set()
                        await release.wait()
                    else:
                        sent.set()
                await super().send(message)

        async def decide(task, session, audit):
            if task.kind == "speech":
                return "常放在玄关。"
            await blocked.wait()
            audit("vote_evidence", seat=2, basis="card", refs=["C2"])
            ready.set()
            return "我投2号"

        socket = SlowSocket()
        bot = BotConnection(socket, BOT, decide, OrderedDict())
        with patch("bcn.time", wraps=time) as clock, self.assertLogs("bcn", level="INFO") as captured:
            await bot.handle(send_task("first", SPEECH))
            await bot.handle(send_task("queued", VOTE, timeout_ms=30_000))
            await asyncio.wait_for(ready.wait(), 2)
            # Drain worker completion callbacks and queue the writer before changing its clock.
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            if scenario == "expire":
                # Only advance the player's clock. The event loop and its timeouts stay real.
                clock.monotonic.return_value = time.monotonic() + 31
            elif scenario == "abort":
                # Release the previous write on the next loop turn, after chat.abort is received.
                asyncio.get_running_loop().call_soon(release.set)
                await bot.handle(abort_task("queued"))
                self.assertTrue(socket.sent[-1]["payload"]["aborted"])
            release.set()
            await asyncio.wait_for(sent.wait(), 2)
            await bot.handle(send_task("queued", VOTE))
        first, second = terminals(socket)
        self.assertEqual((first["runId"], first["state"]), ("first", "final"))
        self.assertEqual((second["runId"], second["state"], second.get("content")), ("queued", state, content))
        if scenario == "expire":
            self.assertEqual(second.get("errorCode"), "TIMEOUT")
        rows = [json.loads(r.getMessage()) for r in captured.records]
        events = [r["event"] for r in rows if r.get("run_id") == "queued"]
        # The worker callback may report the discarded result on either side of cancellation.
        if state == "aborted" and "late_result_discarded" in events:
            events.remove("late_result_discarded")
        self.assertEqual(events, ["accepted", "vote_evidence", "final"] if state == "final" else ["accepted", state])

    async def test_completed_vote_expires_while_another_frame_is_sending(self):
        await self.check_queued_vote("expire", "error", None)

    async def test_abort_overtakes_an_unsent_vote(self):
        await self.check_queued_vote("abort", "aborted", None)

    async def test_queued_vote_sent_once_before_deadline(self):
        await self.check_queued_vote("release", "final", "我投2号")

    async def test_scoped_abort_and_late_result(self):
        entered, cancelled, release, late = (asyncio.Event() for _ in range(4))

        async def decide(task, session, audit):
            self.assertEqual(session, SESSION)
            if task.kind == "vote":
                return "我投2号"
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
                late.set()
                return "这个迟到的结果不能回传。"

        socket = Socket()
        bot = BotConnection(socket, BOT, decide, OrderedDict())
        await bot.handle(send_task("old", SPEECH))
        self.assertEqual(socket.sent[0]["payload"], {"run_id": "old"})
        await asyncio.wait_for(entered.wait(), 2)
        await bot.handle(abort_task("old", "grp-test:deadbeef"))
        self.assertEqual(socket.sent[-1]["error"]["code"], "SCOPE_MISMATCH")
        await bot.handle(abort_task("old"))
        self.assertEqual(socket.sent[-1]["payload"], {"aborted": True, "aborted_run_ids": ["old"]})
        await asyncio.wait_for(cancelled.wait(), 2)

        await bot.handle(send_task("new", VOTE))
        await asyncio.wait_for(bot.pending["new"].job, 2)
        release.set()
        await asyncio.wait_for(late.wait(), 2)
        await asyncio.sleep(0)
        await bot.handle(send_task("old", SPEECH))
        await bot.handle(abort_task("old"))
        self.assertEqual(socket.sent[-1]["payload"], {"aborted": False, "aborted_run_ids": []})
        events = terminals(socket)
        self.assertEqual([(p["runId"], p["state"], p["sessionId"], p["seq"]) for p in events],
                         [("old", "aborted", SESSION, 1), ("new", "final", SESSION, 1)])
        self.assertNotIn("content", events[0])
        self.assertEqual(events[1]["content"], "我投2号")

    async def test_pk_after_slow_ack_preserves_ballot_attribution(self):
        from evidence.check_result import vote_source

        async def decide(*args):
            self.fail("Only delivery time remains")

        for choices, speakers, expected in [((1,), (1, 4), "forced_pk_vote"), ((1, 2), (1, 2), "fallback_pk_draw")]:
            with self.subTest(choices=choices), patch("bcn.audit") as log, patch("bcn.time", wraps=time) as clock:
                clock.monotonic.return_value = time.monotonic()
                bot = BotConnection(Socket(), BOT, decide, OrderedDict())
                task = pk_task(choices=choices, snapshots=(speakers,))
                await bot.handle(send_task("slow-ack", task, timeout_ms=5000))
                clock.monotonic.return_value += 4.2  # The last second is reserved for delivery.
                await bot.pending["slow-ack"].job
                packet, = terminals(bot.socket)
                action, = [c.kwargs for c in log.call_args_list if "event" in c.kwargs]
                self.assertIn(action["seat"], choices)
                self.assertEqual(packet["content"], f"我投{action['seat']}号")
                self.assertEqual(vote_source(action, {}, choices, action["seat"], True), {"decision": expected})

    async def test_timeout_claims_terminal_before_cancelling_model(self):
        cancelled = asyncio.Event()

        async def decide(*args):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                return "过期了才返回。"

        socket = Socket()
        bot = BotConnection(socket, BOT, decide, OrderedDict())
        await bot.handle(send_task("deadline", SPEECH, timeout_ms=40))
        await asyncio.wait_for(bot.pending["deadline"].job, 2)
        await asyncio.wait_for(cancelled.wait(), 2)
        self.assertEqual([(p["state"], p.get("errorCode")) for p in terminals(socket)],
                         [("error", "TIMEOUT")])

    async def test_inject_and_foreign_traffic_never_call_model(self):
        async def decide(*args):
            self.fail("no model call was expected")

        socket = Socket()
        bot = BotConnection(socket, BOT, decide, OrderedDict())
        await bot.handle(request("chat.inject", {
            "session_key": SESSION, "bcs_session_id": SESSION,
            "message": {"content": [{"type": "text", "text": SPEECH}]},
        }, "inject"))
        await bot.handle(send_task("foreign", SPEECH, session_context={"recipient": "another-player"}))
        await bot.handle(send_task("group-only", SPEECH, session_key="grp-test"))
        self.assertEqual([frame["ok"] for frame in socket.sent], [True, False, False])
        self.assertFalse(terminals(socket))
        self.assertFalse(bot.pending)


if __name__ == "__main__":
    unittest.main()
