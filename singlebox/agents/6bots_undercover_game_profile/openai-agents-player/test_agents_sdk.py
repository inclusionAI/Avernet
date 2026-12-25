"""Run the Agents SDK against a fixture Responses endpoint."""

import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agents import ModelBehaviorError, Runner, set_tracing_disabled
import httpx2
from openai import APIConnectionError, AsyncOpenAI, InternalServerError
from websockets.asyncio.server import serve

from main import CheckFailed, Settings, check
from player import AgentsPlayer, InvalidOutput, parse_task, vote_request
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

    async def test_pk_model_can_name_one_public_clue_after_two_invalid_rankings(self):
        public = {"round": 1, "history": [{"round": 1, "speeches": [
            {"seat": 2, "text": "雨水落下时会洇开。"}, {"seat": 3, "text": "写错了可以擦掉。"}]}]}
        task = parse_task("[State Machine Task]\nnode_id: vote_1\n\n[Input]\n" + json.dumps(public, ensure_ascii=False)
                          + "\n\n[Instruction]\n第 1 轮 PK 投票。\n你是 1 号，词是【铅笔】。\n可以投：2号、3号；不能投自己。")
        task = replace(task, deadline=time.monotonic() + 120)
        wrong = '{"most_to_least":{"E2":"写错了可以擦掉。","E1":"雨水落下时会洇开。"}}'
        events = []
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1") as client:
            player = AgentsPlayer(client, "local-model", "chat-completions", vote_reasoning="none")
            for final, expected in (("E1", "我投2号"), ("E9", None)):
                with self.subTest(final=final):
                    drafts = [SimpleNamespace(final_output_as=lambda _t, v=v: v) for v in (wrong, wrong, final)]
                    with patch.object(Runner, "run", side_effect=drafts) as model:
                        record = lambda event, **fields: events.append((event, fields))
                        if expected:
                            self.assertEqual(await player(task, SESSION, record), expected)
                            self.assertEqual(events[-1][1]["refs"], ["E1"])
                        else:
                            with self.assertRaises(InvalidOutput):
                                await player(task, SESSION, record)
                        self.assertIn("铅笔", model.await_args.kwargs["input"])
                        self.assertEqual(model.await_count, 3)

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

    async def test_short_eulogy_uses_a_verified_quote_when_generation_is_truncated(self):
        set_tracing_disabled(True)
        def response(request):
            body = json.loads(request.content)
            modes.append(body.get("reasoning_effort"))
            return httpx2.Response(200, json={"id": "eulogy", "object": "chat.completion", "created": 1,
                "model": body["model"], "choices": [{"index": 0, "finish_reason": "length",
                "message": {"role": "assistant", "content": ""}}]})
        modes = []
        events = []
        http = httpx2.AsyncClient(transport=httpx2.MockTransport(response))
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1/v1", http_client=http) as client:
            player = AgentsPlayer(client, "Spark-X2.5-4B", "chat-completions")
            player.cards[SESSION] = (4, "手电筒")
            task = parse_task(EULOGY)
            answer = await player(task, SESSION, lambda event, **fields: events.append((event, fields)))
            self.assertEqual(answer, "我怀疑2号说的「常常带去修车」。")
            self.assertEqual(events, [("fallback_eulogy", {"reason": "output_token_limit", "attempt": 1})])
            with self.assertRaises(ModelBehaviorError):
                await player(task, SESSION + "-other", lambda *_a, **_kw: None)
        self.assertEqual(modes, ["none", "none"])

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

    async def test_short_chat_speech_reserves_the_budget_for_visible_words(self):
        for model, mode, expected in [("Spark-X2.5-4B", "auto", "none"), ("Spark-X2.5-4B", "provider", None),
                                      ("Spark-X2.6", "auto", "none"), ("Spark-X2.6-Preview", "auto", "none"),
                                      ("spark-x2.6", "provider", None), ("Spark-X2.6-other", "auto", None),
                                      ("fixture", "auto", None), ("fixture", "none", "none")]:
            with self.subTest(model=model, mode=mode):
                requests = []
                tuned = model.casefold() in {"spark-x2.5-4b", "spark-x2.6", "spark-x2.6-preview"}
                def respond(request):
                    body = json.loads(request.content)
                    requests.append(body)
                    text = "放在抽屉里，停电时会去找。" if len(requests) == 1 else "我投2号"
                    cut = tuned and mode == "auto" and len(requests) == 1 and not body.get("reasoning_effort")
                    return httpx2.Response(200, json={
                        "id": "chat-speech", "object": "chat.completion", "created": 1, "model": model,
                        "choices": [{"index": 0, "finish_reason": "length" if cut else "stop",
                                     "message": {"role": "assistant", "content": "" if cut else text}}],
                    })
                http = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
                async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1/v1", http_client=http) as client:
                    player = AgentsPlayer(client, model, "chat-completions", speech_reasoning=mode)
                    line = await player(parse_task(SPEECH), SESSION, lambda *_args, **_fields: None)
                    self.assertEqual(line, "放在抽屉里，停电时会去找。")
                    vote = parse_task(VOTE.replace("第 1 轮投票", "第 1 轮 PK 投票"))
                    self.assertEqual(await player(vote, SESSION, lambda *_args, **_fields: None), "我投2号")
                self.assertEqual([r.get("reasoning_effort") for r in requests], [expected, None])
                self.assertEqual("这一句会直接给同桌看" in requests[0]["messages"][-1]["content"], tuned)
                self.assertNotIn("这一句会直接给同桌看", requests[1]["messages"][-1]["content"])
                self.assertEqual(requests[0].get("max_tokens", requests[0].get("max_completion_tokens")), 512)

    async def test_opt_in_direct_vote_uses_validated_private_json_on_first_call(self):
        set_tracing_disabled(True)
        inputs = [{"seat": 1, "text": "一直插着电。"}, {"seat": 2, "text": "手摇才会亮。"}]
        requests = []
        def respond(request):
            requests.append(json.loads(request.content))
            content = '```json\n{"most_to_least":["E2","E1"]}\n```'
            return httpx2.Response(200, json={
                "id": "local", "object": "chat.completion", "created": 1, "model": "local",
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
            })
        http = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1/v1", http_client=http) as client:
            player = AgentsPlayer(client, "local", "chat-completions", vote_reasoning="none")
            task = parse_task(VOTE.replace('{"round": 1}', json.dumps({"history": [{"round": 1, "speeches": inputs}]})))
            self.assertEqual(await player(task, SESSION, lambda *_args, **_kw: None), "我投1号")
        self.assertEqual([r.get("reasoning_effort") for r in requests], ["none"])

    async def test_slow_first_spark_pk_request_leaves_time_for_another_real_ballot(self):
        set_tracing_disabled(True)
        history = {"history": [{"round": 1, "speeches": [{"seat": 2, "text": "晚上出门常带。"}]}]}
        raw = VOTE.replace("第 1 轮投票", "第 1 轮 PK 投票").replace(
            '{"round": 1}', json.dumps(history, ensure_ascii=False))
        cancelled = []
        modes = []

        async def respond(request):
            modes.append(json.loads(request.content).get("reasoning_effort"))
            if len(modes) == 1:
                try:
                    await asyncio.Future()
                finally:
                    cancelled.append(True)
            return httpx2.Response(200, json={
                "id": "chat-retry", "object": "chat.completion", "created": 1, "model": "Spark-X2.5-4B",
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": '{"most_to_least":["E1"]}'}}],
            })

        http = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1/v1", http_client=http) as client:
            player = AgentsPlayer(client, "Spark-X2.5-4B", "chat-completions")
            task = replace(parse_task(raw), deadline=time.monotonic() + 0.6)
            events = []
            ballot = await asyncio.wait_for(
                player(task, SESSION, lambda name, **fields: events.append((name, fields))), timeout=1)
        self.assertEqual((ballot, cancelled, modes), ("我投2号", [True], [None, "none"]))
        self.assertIn(("vote_reasoning_retry", {"reason": "first_request_timeout", "attempt": 2}), events)
        self.assertEqual(events[-1][1]["refs"], ["E1"])

    async def test_final_pk_correction_accepts_only_an_eligible_public_reference(self):
        history = {"round": 1, "history": [{"round": 1, "speeches": [
            {"seat": 2, "text": "容易弄湿"}, {"seat": 1, "text": "出门常带"},
            {"seat": 4, "text": "只在家用"}]}]}
        raw = VOTE.replace("第 1 轮投票", "第 1 轮 PK 投票").replace(
            '{"round": 1}', json.dumps(history, ensure_ascii=False))
        task = replace(parse_task(raw), deadline=time.monotonic() + 100)
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1/v1") as client:
            for selected, valid in (("E1", True), ("E2", True), ("E3", False), ("E8", False), ("也许是E1", False)):
                drafts = [SimpleNamespace(final_output_as=lambda _: "{}")] * 2
                drafts.append(SimpleNamespace(final_output_as=lambda _, value=selected: value))
                player = AgentsPlayer(client, "Spark-X2.5-4B", "chat-completions")
                events = []
                with self.subTest(selected=selected), patch.object(Runner, "run", side_effect=drafts) as run:
                    if valid:
                        answer = await player(task, SESSION, lambda event, **fields: events.append((event, fields)))
                        self.assertEqual(answer, "我投2号" if selected == "E1" else "我投1号")
                        self.assertEqual(events[-1][1]["refs"], [selected])
                    else:
                        with self.assertRaises(InvalidOutput):
                            await player(task, SESSION, lambda *_a, **_kw: None)
                    correction = run.await_args_list[-1].kwargs["input"]
                    self.assertIn("只回复一个引文编号", correction)
                    self.assertNotIn("只在家用", correction)

    async def test_pk_short_prompt_cannot_cite_an_earlier_unshown_turn(self):
        history = [{"round": 1, "speeches": {"1": "怕淋雨", "2": "随身带", "3": "只在家用"}},
                   {"round": 1, "stage": "pk", "speeches": {"1": "下雨才用", "2": "天天带着"}}]
        raw = VOTE.replace("第 1 轮投票", "第 1 轮 PK 投票").replace(
            '{"round": 1}', json.dumps({"round": 1, "history": history}, ensure_ascii=False))
        task = replace(parse_task(raw), deadline=time.monotonic() + 100)
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1/v1") as client:
            player = AgentsPlayer(client, "Spark-X2.6", "chat-completions")
            for final in ('{"lead":"E1","context":null}', '{"lead":"E5","context":"E1"}', 'E1', 'E5'):
                events = []
                drafts = [SimpleNamespace(final_output_as=lambda _, value=value: value)
                          for value in ("{}", "{}", final)]
                with self.subTest(final=final), patch.object(Runner, "run", side_effect=drafts) as run:
                    vote = player(task, SESSION, lambda event, **fields: events.append((event, fields)))
                    if final == "E5":
                        self.assertEqual(await vote, "我投2号")
                        self.assertEqual(events[-1][1]["refs"], ["E5"])
                    else:
                        self.assertIn(await vote, ("我投1号", "我投2号"))
                        self.assertEqual(events[-1][0], "fallback_pk_draw")
                        self.assertNotIn("vote_evidence", [event for event, _ in events])
                    shown = run.await_args.kwargs["input"].splitlines()[-1]
                    self.assertEqual(set(json.loads(shown)), {"E4", "E5"})

    async def test_truncated_spark_vote_repairs_the_ballot_without_changing_the_first_draft(self):
        set_tracing_disabled(True)
        history = {"history": [{"round": 1, "speeches": [{"seat": 2, "text": "路边停电时会用到。"}]}]}
        task = parse_task(VOTE.replace('{"round": 1}', json.dumps(history, ensure_ascii=False)))
        for model, first, expected in [("Spark-X2.5-4B", "length", "none"),
                                       ("Spark-X2.6", "length", "none"),
                                       ("Spark-X2.6-Preview", "length", "none"),
                                       ("Spark-X2.5-4B", "invalid", None),
                                       ("other", "length", None)]:
            with self.subTest(model=model, first=first):
                modes = []
                def respond(request):
                    body = json.loads(request.content)
                    modes.append(body.get("reasoning_effort"))
                    finish = "length" if len(modes) == 1 and first == "length" else "stop"
                    answer = '{"most_to_least":["E1"]}' if len(modes) == 2 else ("{}" if first == "invalid" else "")
                    return httpx2.Response(200, json={
                        "id": "chat-vote", "object": "chat.completion", "created": 1, "model": model,
                        "choices": [{"index": 0, "finish_reason": finish, "message": {"role": "assistant", "content": answer}}],
                    })
                http = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
                async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1/v1", http_client=http) as client:
                    player = AgentsPlayer(client, model, "chat-completions")
                    events = []
                    ballot = await player(task, SESSION, lambda event, **fields: events.append(event))
                self.assertEqual((ballot, modes), ("我投2号", [None, expected]))
                self.assertEqual("vote_reasoning_retry" in events, expected == "none")
                self.assertIn("vote_evidence", events)

    async def test_leaked_speech_gets_an_actionable_correction_with_the_nodes_limit(self):
        task = replace(parse_task(SPEECH), max_chars=12)
        drafts = [SimpleNamespace(final_output_as=lambda _: "我的手电筒一直在。"),
                  SimpleNamespace(final_output_as=lambda _: "晚归时我会带上。")]
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1/v1") as client:
            with patch.object(Runner, "run", side_effect=drafts) as run:
                answer = await AgentsPlayer(client, "fixture")(task, SESSION, lambda *_args, **_kw: None)
        correction = run.await_args_list[1].kwargs["input"].split("上一稿未通过规则检查")[-1]
        self.assertEqual(answer, "晚归时我会带上。")
        self.assertIn("避开牌词里的每一个字", correction)
        self.assertIn("12 字", correction)

    async def test_speech_unwraps_one_pair_and_still_checks_the_entire_sentence(self):
        task = parse_task(SPEECH)
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1/v1") as client:
            player = AgentsPlayer(client, "Spark-X2.6", "chat-completions")
            for text in ('"停电时会想起它。"', "“停电时会想起它。”", "「停电时会想起它。」", "『停电时会想起它。』"):
                answer = SimpleNamespace(final_output_as=lambda _: text)
                with self.subTest(text=text), patch.object(Runner, "run", return_value=answer) as run:
                    self.assertEqual(await player(task, SESSION, lambda *_args, **_kw: None), "停电时会想起它。")
                    self.assertEqual(run.await_count, 1)
            for text in ("“手电筒”", "“停电时。要用它。”", "「停电时」再解释", "「一」「二」", "“换\n行”", "「" + "长"*26 + "」"):
                answer = SimpleNamespace(final_output_as=lambda _: text)
                with self.subTest(text=text), patch.object(Runner, "run", return_value=answer):
                    with self.assertRaises(InvalidOutput):
                        await player(task, SESSION, lambda *_args, **_kw: None)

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

    async def test_ordinary_draw_is_stable_and_distinct_from_a_pk_with_missing_clues(self):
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
                ballot = await player(ordinary, SESSION, record)
                self.assertIn(ballot, ("我投1号", "我投2号"))
                self.assertEqual(model.await_count, 2)
                self.assertEqual(audits[-1], ("fallback_regular_draw",
                                 {"reason": "vote_target", "attempt": 2, "seat": int(ballot[2])}))
                with self.assertRaises(InvalidOutput):
                    await player(pk, SESSION, record)
            with patch.object(Runner, "run", side_effect=network_error):
                swapped = parse_task(ordinary.text.replace("1号、2号；", "2号、1号；"))
                self.assertEqual(await player(swapped, SESSION, record), ballot)
                self.assertEqual(audits[-1], ("fallback_regular_draw",
                                 {"reason": "APIConnectionError", "attempt": 1, "seat": int(ballot[2])}))
                with self.assertRaises(APIConnectionError):
                    await player(pk, SESSION, record)

    async def test_pk_transport_failure_with_complete_current_pk_speeches_returns_a_stable_legal_vote(self):
        base = VOTE.replace("第 1 轮投票", "第 1 轮 PK 投票")
        readings = [{"seat": 1, "text": "我会带去露营。"}, {"seat": 2, "text": "我在门边见过。"}]
        def task_for(history):
            return parse_task(base.replace('{"round": 1}', json.dumps({"round": 1, "history": history}, ensure_ascii=False)))
        current = {"round": 1, "stage": "pk", "speeches": readings}
        error = APIConnectionError(request=httpx2.Request("POST", "http://127.0.0.1:1/v1/responses"))
        events = []
        def record(name, **fields):
            events.append((name, fields))
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1/v1") as client:
            player = AgentsPlayer(client, "fixture")
            with patch.object(Runner, "run", side_effect=error):
                recovered = await player(task_for([current]), SESSION, record)
                reversed_order = dict(current, speeches=list(reversed(readings)))
                self.assertEqual(await player(task_for([reversed_order]), SESSION, record), recovered)
                self.assertIn(recovered, ("我投1号", "我投2号"))
                self.assertEqual(events[-1][0], "fallback_pk_draw")
                self.assertFalse(any(name == "vote_evidence" for name, fields in events))
                for unusable in [dict(current, round=2), dict(current, speeches=readings[:1])]:
                    with self.assertRaises(APIConnectionError):
                        await player(task_for([unusable]), SESSION, record)

    async def test_cli_does_not_print_private_model_route_or_echoed_error(self):
        async def reject(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            body = b'{"error":{"message":"private-card-marker","code":"invalid_request"}}'
            writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Type: application/json\r\n"
                         b"Connection: close\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
            await writer.drain()
            writer.close()

        async with await asyncio.start_server(reject, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            dummy = secrets.token_hex(16)
            with TemporaryDirectory() as temp:
                path = Path(temp) / "session.json"
                path.write_text(json.dumps(dict(bcs_url="ws://127.0.0.1", bot_uuid="bot", token="test-bcn")))
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, str(Path(__file__).with_name("main.py")), "--check-model", "--session-file",
                    str(path), "--model-api", "chat-completions", "--model", "fixture",
                    env=dict(os.environ, OPENAI_API_KEY=dummy, NO_PROXY="127.0.0.1",
                             OPENAI_BASE_URL=f"http://127.0.0.1:{port}/private-route-marker/v1"),
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
                result, _ = await asyncio.wait_for(proc.communicate(), 30)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn(b"HTTP 400", result)
        for marker in (b"private-route-marker", b"private-card-marker", b"test-bcn", dummy.encode()):
            self.assertNotIn(marker, result)

    async def test_model_check_can_run_while_the_stock_bot_owns_its_connection(self):
        config = Settings("ws://127.0.0.1:1", "probe-bot", "fixture", "local", None, "fixture", model_only=True)
        answers = ["灯灭时总会想起它。", "我投2号"]
        async def decide(task, *_):
            return answers.pop(0)
        with patch("main.connect") as connect, patch("main.audit") as log:
            await check(config, decide)
        connect.assert_not_called()
        self.assertEqual(answers, [])
        event = log.call_args
        self.assertEqual(event.args, ("model_check_passed",))
        self.assertNotIn("protocol_version", event.kwargs)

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
                speech = SimpleNamespace(final_output_as=lambda _type: "放在书包里，用久了会变短。")
                vote = SimpleNamespace(final_output_as=lambda _type: '{"most_to_least":["E2","E1"]}')
                with patch.object(Runner, "run", side_effect=[speech, vote]) as calls:
                    await check(config, player)
                self.assertIn("speak_1", calls.await_args_list[0].kwargs["input"])
                self.assertEqual(calls.await_count, 2)
                leak = SimpleNamespace(final_output_as=lambda _type: "我拿铅笔写字。")
                with patch.object(Runner, "run", return_value=leak):
                    with self.assertRaisesRegex(CheckFailed, r"speech.*InvalidOutput"):
                        await check(config, player)
                abstain = SimpleNamespace(final_output_as=lambda _type: "我弃权")
                with patch.object(Runner, "run", side_effect=[speech, abstain, abstain, abstain]):
                    with self.assertRaisesRegex(CheckFailed, r"PK vote.*InvalidOutput"):
                        await check(config, player)
                rejected = InternalServerError("private upstream text", response=httpx2.Response(
                    503, request=httpx2.Request("POST", "http://127.0.0.1")), body={"code": "model_not_found"})
                with patch.object(Runner, "run", side_effect=rejected):
                    with self.assertRaisesRegex(CheckFailed, r"HTTP 503, model_not_found.*OPENAI_MODEL") as failure:
                        await check(config, player)
                self.assertNotIn("private upstream text", str(failure.exception))
        self.assertEqual(frames, ["bot.connect"] * 4)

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
