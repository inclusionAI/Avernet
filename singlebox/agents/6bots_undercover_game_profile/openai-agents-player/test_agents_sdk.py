"""Run the Agents SDK against a fixture Responses endpoint."""

from dataclasses import replace
import json
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agents import ModelBehaviorError, set_tracing_disabled
import httpx2
from openai import APIConnectionError, AsyncOpenAI
from websockets.asyncio.server import serve

from main import CheckFailed, Settings, check
from player import AgentsPlayer, InvalidOutput, Runner, parse_task, vote_request
from test_player import SESSION, SPEECH, VOTE


EULOGY = (
    "你在第 1 轮被投出局了。按规矩你可以留一句遗言，主持人会念给全场听。\n\n"
    "到目前为止全场说过的话：\n"
    "第1轮 1号 人类玩家：「提醒大家不超过8字。」\n"
    "第1轮 2号 玩家乙：「常常带去修车。」\n"
    "第1轮 3号 玩家丙：「手电偶尔带。」\n"
    "第1轮 4号 话痨小满：「在外地偶尔会用到。」\n\n"
    "请说一句遗言，不超过 35 个字，挑一个你最怀疑的座位号，并点出发言里的关键几个字。"
)


class AgentsSDKTest(unittest.IsolatedAsyncioTestCase):
    def test_eulogy_length_comes_from_the_referee_instruction(self):
        self.assertEqual(parse_task(EULOGY.replace("\n", "\r\n")).max_chars, 35)
        multiline_quote = EULOGY.replace("提醒大家不超过8字。", "提醒大家：\n\n请说一句遗言，不超过8字。")
        self.assertEqual(parse_task(multiline_quote).max_chars, 35)

    async def test_eulogy_failed_drafts_quote_verified_other_seat(self):
        audits = []
        task = parse_task(EULOGY.replace("提醒大家不超过8字。", "我提醒大家常用。"))

        def record(event, **fields):
            audits.append((event, fields))

        speech = SimpleNamespace(final_output_as=lambda _type: "日常出门偶尔会带一件。")
        leak = SimpleNamespace(final_output_as=lambda _type: "我的手电筒留给你。")
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1") as client:
            player = AgentsPlayer(client, "fixture")
            with patch.object(Runner, "run", side_effect=[speech, leak, leak]) as model:
                await player(parse_task(SPEECH), SESSION, record)
                reply = await player(task, SESSION, record)
                self.assertEqual(reply, "我怀疑2号说的「常常带去修车」。")
                self.assertEqual(model.await_count, 3)
                self.assertEqual(audits[-1][0], "fallback_eulogy")

    async def test_eulogy_can_quote_public_speech_during_provider_failure(self):
        task = parse_task(EULOGY)
        speech = SimpleNamespace(final_output_as=lambda _type: "日常出门偶尔会带一件。")
        failure = APIConnectionError(request=httpx2.Request("POST", "http://127.0.0.1:1/v1/responses"))
        audits = []

        def record(event, **fields):
            audits.append((event, fields))

        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1") as client:
            player = AgentsPlayer(client, "fixture")
            with patch.object(Runner, "run", side_effect=[speech, failure]) as model:
                await player(parse_task(SPEECH), SESSION, record)
                self.assertEqual(await player(task, SESSION, record), "我怀疑2号说的「常常带去修车」。")
                self.assertEqual(model.await_count, 2)
        self.assertEqual(audits, [("fallback_eulogy", {"reason": "APIConnectionError", "attempt": 1})])

    async def test_eulogy_does_not_reuse_another_sessions_card(self):
        speech = SimpleNamespace(final_output_as=lambda _type: "日常出门偶尔会带一件。")
        invalid = SimpleNamespace(final_output_as=lambda _type: "长" * 36)
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1") as client:
            player = AgentsPlayer(client, "fixture")
            with patch.object(Runner, "run", side_effect=[speech, invalid, invalid]):
                await player(parse_task(SPEECH), "grp-other:00000001", lambda *_args, **_kw: None)
                with self.assertRaises(InvalidOutput):
                    await player(parse_task(EULOGY), SESSION, lambda *_args, **_kw: None)

    async def test_eulogy_checks_model_claims_against_the_named_speakers_words(self):
        def answer(text):
            return SimpleNamespace(final_output_as=lambda _type: text)

        task = parse_task(EULOGY)
        correct = "2号那句『带去修车』让我在意。"
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1") as client:
            player = AgentsPlayer(client, "fixture")
            with patch.object(Runner, "run", return_value=answer("晚上出门偶尔会带。")):
                await player(parse_task(SPEECH), SESSION, lambda *_args, **_kw: None)
            for draft in ("我怀疑2号说的「从来不怕下雨」。", "3号那句「带去修车」很奇怪。",
                          "这局太冤了。", "4号那句「偶尔会用到」让我在意。",
                          "二十二号说的「带去修车」很奇怪。",
                          "2号说的「带去修车」和「从来不怕下雨」对不上。"):
                audits = []
                with self.subTest(draft=draft), patch.object(Runner, "run", side_effect=[answer(draft), answer(correct)]) as model:
                    reply = await player(task, SESSION, lambda event, **fields: audits.append((event, fields)))
                    self.assertEqual(reply, correct)
                    self.assertEqual(model.await_count, 2)
                    self.assertEqual(audits[0][0], "draft_rejected")

            for good in (correct, "我怀疑二号，常常带去修车这句话让我在意。", "二号说的「常常带去修车。」让我在意。"):
                with self.subTest(good=good), patch.object(Runner, "run", return_value=answer(good)) as model:
                    self.assertEqual(await player(task, SESSION, lambda *_args, **_kw: None), good)
                    self.assertEqual(model.await_count, 1)

            with patch.object(Runner, "run", return_value=answer("这局太冤了。")) as model:
                reply = await player(task, SESSION, lambda *_args, **_kw: None)
                self.assertEqual(reply, "我怀疑2号说的「常常带去修车」。")
                self.assertEqual(model.await_count, 2)

    async def test_speech_retries_only_a_token_limited_response_with_time_left(self):
        for reason, seconds, second, expected in (
            ("max_output_tokens", 100, "放在抽屉里，停电时会去找。", "放在抽屉里，停电时会去找。"),
            ("max_output_tokens", 100, "手电筒。", InvalidOutput),
            ("max_output_tokens", 100, None, ModelBehaviorError),
            ("max_output_tokens", 0.1, None, ModelBehaviorError),
            ("content_filter", 100, None, ModelBehaviorError),
        ):
            with self.subTest(reason=reason, seconds=seconds, second=second):
                budgets = []

                def respond(request):
                    budgets.append(json.loads(request.content)["max_output_tokens"])
                    response = {"id": "resp_speech", "object": "response", "created_at": 1,
                                "model": "fixture", "status": "incomplete", "output": [],
                                "incomplete_details": {"reason": reason}}
                    if len(budgets) == 2 and second is not None:
                        response.update(status="completed", incomplete_details=None, output=[{
                            "type": "message", "id": "msg_speech", "status": "completed", "role": "assistant",
                            "content": [{"type": "output_text", "text": second, "annotations": []}],
                        }])
                    return httpx2.Response(200, json=response)

                http = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
                async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1/v1", http_client=http) as client:
                    player = AgentsPlayer(client, "fixture")
                    task = replace(parse_task(SPEECH), deadline=time.monotonic() + seconds)
                    decision = player(task, SESSION, lambda *_args, **_kwargs: None)
                    if isinstance(expected, str):
                        self.assertEqual(await decision, expected)
                    else:
                        with self.assertRaises(expected):
                            await decision
                self.assertEqual(budgets, [512, 1536] if seconds == 100 and reason == "max_output_tokens" else [512])

    async def test_illegal_vote_gets_one_correction_through_responses(self):
        requests = []
        audits = []
        drafts = iter(('{"lead":"E2","context":"E1"}', '{"lead":"E1","context":"E2"}'))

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
            "round": 1, "speeches": [{"seat": 2, "text": "这是已公布的发言", "raw": "原始私有内容"},
                                     {"seat": 4, "text": "我自己也说过一句。"},
                                     {"seat": 1, "text": "这次出门会带上。"}],
        }]}
        task = VOTE.replace('{"round": 1}', json.dumps(visible, ensure_ascii=False)).replace(
            "[Instruction]", "[Upstream Outputs]\n未公布的上游票面\n\n[Instruction]"
        )
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1", http_client=http_client) as client:
            answer = await AgentsPlayer(client, "fixture")(parse_task(task.replace("\n", "\r\n")), SESSION, record)

        self.assertEqual(answer, "我投2号")
        self.assertEqual(audits, [("draft_rejected", {"reason": "vote_target", "attempt": 1}),
                                  ("vote_evidence", {"seat": 2, "basis": "comparison", "refs": ["E1", "E2"]})])
        self.assertEqual([(body["model"], body["store"]) for body in requests], [("fixture", False)] * 2)
        self.assertEqual([body["max_output_tokens"] for body in requests], [1536, 1536])
        delivered = requests[0]["input"][0]["content"]
        self.assertIn("这是已公布的发言", delivered)
        self.assertIn('"eligible_seats": [1, 2]', delivered)
        self.assertIn("手电筒", delivered)
        self.assertIn("前后矛盾", delivered)
        self.assertIn("与自己词的特征不符", delivered)
        other_card, _ = vote_request(parse_task(task.replace("手电筒", "露营灯")))
        self.assertEqual(other_card, delivered.replace("手电筒", "露营灯"))
        for discarded in ("未公布的上游票面", "原始私有内容"):
            self.assertNotIn(discarded, delivered)
        self.assertIn("上一稿未通过规则检查", json.dumps(requests[1]["input"], ensure_ascii=False))

    async def test_failed_regular_vote_explicitly_abstains_but_pk_stays_strict(self):
        history = {"history": [{"round": 1, "speeches": [{"seat": 2, "text": "我会在门口找到它。"},
                                                        {"seat": 4, "text": "出门时常会用。"},
                                                        {"seat": 1, "text": "搬家时收拾过。"}]}]}
        ordinary = parse_task(VOTE.replace('{"round": 1}', json.dumps(history, ensure_ascii=False)))
        pk = parse_task(VOTE.replace("第 1 轮投票", "第 1 轮 PK 投票"))
        audits = []

        def record(event, **fields):
            audits.append((event, fields))

        invalid = SimpleNamespace(final_output_as=lambda _type: '{"lead":"E2","context":null}')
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
                valid = SimpleNamespace(final_output_as=lambda _type: '{"most_to_least":["E1"]}')
                with patch.object(Runner, "run", return_value=valid):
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
