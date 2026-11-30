"""Run the Agents SDK against a fixture Responses endpoint."""

from dataclasses import replace
import json
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agents import set_tracing_disabled
import httpx2
from openai import APIConnectionError, AsyncOpenAI
from websockets.asyncio.server import serve

from main import CheckFailed, Settings, check
from player import AgentsPlayer, InvalidOutput, Runner, parse_task
from test_player import SESSION, VOTE


class AgentsSDKTest(unittest.IsolatedAsyncioTestCase):
    async def test_illegal_vote_gets_one_correction_through_responses(self):
        requests = []
        audits = []
        drafts = iter(("我投4号", "我投2号"))

        def respond(request):
            self.assertEqual((request.method, request.url.path), ("POST", "/v1/responses"))
            requests.append(json.loads(request.content))
            index = len(requests)
            return httpx2.Response(200, json={
                "id": f"resp_fixture_{index}",
                "object": "response",
                "created_at": 1,
                "status": "completed",
                "model": "fixture",
                "output": [{
                    "type": "message",
                    "id": f"msg_fixture_{index}",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": next(drafts), "annotations": []}],
                }],
                "usage": {
                    "input_tokens": 1, "output_tokens": 1, "total_tokens": 2,
                    "input_tokens_details": {"cached_tokens": 0},
                    "output_tokens_details": {"reasoning_tokens": 0},
                },
            })

        def record(event, **fields):
            audits.append((event, fields))

        set_tracing_disabled(True)
        http_client = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        visible = {"round": 1, "history": [{
            "round": 1, "speeches": [{"seat": 2, "text": "这是已公布的发言", "raw": "原始私有内容"}],
        }]}
        task = VOTE.replace('{"round": 1}', json.dumps(visible, ensure_ascii=False)).replace(
            "[Instruction]", "[Upstream Outputs]\n未公布的上游票面\n\n[Instruction]"
        )
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1", http_client=http_client) as client:
            answer = await AgentsPlayer(client, "fixture")(parse_task(task.replace("\n", "\r\n")), SESSION, record)

        self.assertEqual(answer, "我投2号")
        self.assertEqual(audits, [("draft_rejected", {"reason": "vote_target", "attempt": 1})])
        self.assertEqual([(body["model"], body["store"]) for body in requests], [("fixture", False)] * 2)
        delivered = requests[0]["input"][0]["content"]
        self.assertIn("这是已公布的发言", delivered)
        self.assertIn('"eligible_seats": [1, 2]', delivered)
        for discarded in ("未公布的上游票面", "原始私有内容", "手电筒"):
            self.assertNotIn(discarded, delivered)
        self.assertIn("上一稿未通过规则检查", json.dumps(requests[1]["input"], ensure_ascii=False))

    async def test_failed_regular_vote_explicitly_abstains_but_pk_stays_strict(self):
        ordinary = parse_task(VOTE)
        pk = parse_task(VOTE.replace("第 1 轮投票", "第 1 轮 PK 投票"))
        audits = []

        def record(event, **fields):
            audits.append((event, fields))

        invalid = SimpleNamespace(final_output_as=lambda _type: "我投4号")
        network_error = APIConnectionError(request=httpx2.Request("POST", "http://127.0.0.1:1/v1/responses"))
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1") as client:
            player = AgentsPlayer(client, "fixture")
            with patch.object(Runner, "run", return_value=invalid) as model:
                self.assertEqual(await player(ordinary, SESSION, record), "我弃权")
                self.assertEqual(model.await_count, 2)
                self.assertEqual(audits[-1], ("fallback_abstain", {"reason": "vote_target", "attempt": 2}))
                with self.assertRaises(InvalidOutput):
                    await player(pk, SESSION, record)
            with patch.object(Runner, "run", side_effect=network_error):
                self.assertEqual(await player(ordinary, SESSION, record), "我弃权")
                self.assertEqual(audits[-1], ("fallback_abstain", {"reason": "APIConnectionError", "attempt": 1}))
                with self.assertRaises(APIConnectionError):
                    await player(pk, SESSION, record)

    async def test_setup_check_restores_identity_and_requires_a_legal_model_reply(self):
        frames = []

        async def handshake(socket):
            frame = json.loads(await socket.recv())
            frames.append(frame["method"])
            await socket.send(json.dumps({
                "type": "res", "id": frame["id"], "ok": True,
                "payload": {"bot_uuid": "probe-bot", "protocol_version": 3,
                            "capabilities": {"unified_run_events": True, "canonical_session_id": True}},
            }))
            await socket.wait_closed()

        async with serve(handshake, "127.0.0.1", 0) as server:
            endpoint = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            config = Settings(endpoint, "probe-bot", "fixture", "fixture", None, "fixture")
            async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1") as client:
                player = AgentsPlayer(client, "fixture")
                with patch.object(Runner, "run", return_value=SimpleNamespace(final_output_as=lambda _type: "我投2号")):
                    await check(config, player)
                with patch.object(Runner, "run", return_value=SimpleNamespace(final_output_as=lambda _type: "我弃权")):
                    with self.assertRaisesRegex(CheckFailed, r"Responses check failed \(InvalidOutput\)"):
                        await check(config, player)
        self.assertEqual(frames, ["bot.connect", "bot.connect"])

    async def test_pk_third_draft_requires_remaining_run_budget(self):
        task = parse_task(VOTE.replace("第 1 轮投票", "第 1 轮 PK 投票"))
        calls = []
        audits = []

        async def draft(*_args, **_options):
            reply = ("我投4号", "我弃权", "我投2号")[len(calls)]
            calls.append(reply)
            return SimpleNamespace(final_output_as=lambda _type: reply)

        def record(event, **fields):
            audits.append((event, fields))

        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1") as client:
            player = AgentsPlayer(client, "fixture")
            with patch.object(Runner, "run", side_effect=draft):
                remaining = replace(task, deadline=time.monotonic() + 60)
                self.assertEqual(await player(remaining, SESSION, record), "我投2号")
                self.assertEqual(len(calls), 3)

                calls.clear()
                short = replace(task, deadline=time.monotonic() + 0.1)
                with self.assertRaises(InvalidOutput):
                    await player(short, SESSION, record)
                self.assertEqual(len(calls), 2)
                self.assertEqual(audits[-1], ("retry_skipped", {"reason": "insufficient_run_budget", "attempt": 3}))
