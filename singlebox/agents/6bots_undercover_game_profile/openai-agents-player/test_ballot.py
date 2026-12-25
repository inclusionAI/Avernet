from dataclasses import replace
import json
import time
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agents import ModelBehaviorError, Runner, set_tracing_disabled
import httpx2
from openai import AsyncOpenAI

from ballot import Clue, public_clues, resolve_ballot
from player import AgentsPlayer, InvalidOutput, parse_task, reserve_vote, vote_request
from test_player import SESSION, VOTE, pk_task


HISTORY = [
    {"round": 1, "speeches": {"1": {"display": "一直要插着电。", "raw": "未公布原稿"},
                              "2": {"display": "只靠一只手摇。"}}},
    {"round": 1, "stage": "pk", "speeches": [{"seat": 1, "text": "从来不用电。"}]},
]


class BallotTest(unittest.TestCase):
    def test_first_round_uses_only_eligible_public_lines_without_renumbering(self):
        history = [{"round": 1, "speeches": {"1": "开门常见", "4": "自己的发言", "2": "能遮雨",
                                             "3": {"display": "记得带", "raw": "未公开"}, "5": "不可投"}}]
        raw = VOTE.replace("可以投：1号、2号", "可以投：1号、2号、3号").replace(
            '{"round": 1}', json.dumps({"round": 1, "history": history}))
        task = parse_task(raw)
        prompt, clues = vote_request(task)
        self.assertIn(task.word, prompt)
        self.assertEqual(json.loads(prompt.splitlines()[-1]), {"E1": "开门常见", "E3": "能遮雨", "E4": "记得带"})
        self.assertEqual(resolve_ballot('{"lead":"E4","context":"E1"}', task.choices, clues),
                         (3, "comparison", ["E4", "E1"]))
        for hidden in ("自己的发言", "未公开", "不可投", "own_seat", "eligible_seats", "PK"):
            self.assertNotIn(hidden, prompt)
        with self.assertRaisesRegex(ValueError, "vote_evidence_refs"):
            resolve_ballot('{"lead":"E1","context":"E2"}', task.choices, clues)

        # A PK node may carry only the ordinary turn. Its instruction still takes precedence.
        pk_text, pk_clues = vote_request(parse_task(raw.replace("第 1 轮投票", "第 1 轮 PK 投票")))
        self.assertIn("PK 只能投给本轮候选", pk_text)
        self.assertEqual(pk_clues, public_clues(history))
        two = parse_task(raw.replace("可以投：1号、2号、3号", "可以投：1号、2号"))
        self.assertEqual(vote_request(two)[1], public_clues(history))
        self.assertEqual(resolve_ballot('{"lead":"E1","context":"E2"}', two.choices, vote_request(two)[1]),
                         (1, "comparison", ["E1", "E2"]))

    def test_ambiguous_or_overridden_private_decisions_never_pick_a_seat(self):
        clues = public_clues(HISTORY)
        for draft in ('{"lead":"E1","lead":"E2","context":null}',
                      '{"lead":"E1","context":"E2","context":null}',
                      '{"lead":"E1","context":"E2","seat":2}'):
            with self.subTest(draft=draft), self.assertRaises(ValueError):
                resolve_ballot(draft, (1, 2), clues)
        with self.assertRaises(ValueError):
            resolve_ballot('{"most_to_least":["E2","E1"],"seat":2}', (1, 2), public_clues(HISTORY[:1]))

    def test_recheck_the_original_qwen_pairs_without_rewriting_historical_votes(self):
        archive = Path(__file__).parent / "evidence/model-referee-turns.jsonl"
        checked = repeats = 0
        for line in archive.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row["basis"] != "contradiction":
                continue
            first, second = row["sources"]
            clues = {s["ref"]: Clue(s["seat"], s["turn"], s["text"]) for s in (first, second)}
            draft = json.dumps({"lead": first["ref"], "context": second["ref"]})
            checked += 1
            if first["text"] == second["text"]:
                with self.assertRaisesRegex(ValueError, "vote_evidence_repeat"):
                    resolve_ballot(draft, (row["target"],), clues)
                repeats += 1
            else:
                self.assertEqual(resolve_ballot(draft, (row["target"],), clues)[0], row["target"])
        self.assertEqual((checked, repeats), (8, 5))

    def test_reserve_requires_one_complete_current_pk_snapshot(self):
        text = pk_task()
        for raw in [pk_task(snapshots=((1,),)), pk_task(snapshots=((1,), (2,))),
                    pk_task(current=2), pk_task(choices=(1, 1)),
                    text.replace('"phase": "PK 投票"', '"phase": "投票"'),
                    text.replace('"stage": "pk"', '"stage": "regular"')]:
            with self.subTest(raw=raw):
                self.assertIsNone(reserve_vote(parse_task(raw), SESSION))
        self.assertIn(reserve_vote(parse_task(text), SESSION).seat, (1, 2))

    def test_cross_turn_and_cross_seat_evidence(self):
        clues = public_clues(HISTORY)
        for basis, refs in (("contradiction", ["E1", "E3"]), ("comparison", ["E1", "E2"]), ("card", ["E1"])):
            draft = json.dumps({"lead": refs[0], "context": refs[1] if len(refs) == 2 else None})
            self.assertEqual(resolve_ballot(draft, (1, 2), clues), (1, basis, refs))
        for fields in ({"lead": "E1", "context": "E1"}, {"lead": "E1"}, {"lead": "E1", "context": "E9"},
                       {"lead": "E404", "context": None}, {"lead": True, "context": None},
                       {"lead": "E2", "context": {}}, {"seat": 2}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                resolve_ballot(json.dumps(fields), (1, 2), clues)

    def test_lead_must_be_eligible_and_an_unnumbered_turn_cannot_establish_a_contradiction(self):
        clues = public_clues(HISTORY)
        draft = '{"lead":"E1","context":"E3"}'
        with self.assertRaisesRegex(ValueError, "vote_target"):
            resolve_ballot(draft, (2,), clues)
        clues = public_clues([{**HISTORY[0], "round": None}, HISTORY[1]])
        with self.assertRaisesRegex(ValueError, "vote_evidence_turn"):
            resolve_ballot(draft, (1, 2), clues)

    def test_only_attributed_displayable_text_gets_an_id(self):
        clues = public_clues([{}, {"speeches": [None, {"seat": False, "text": "伪席"},
                             {"seat": 1, "text": "＊＊＊"}, {"seat": 2, "raw": "未公开"},
                             {"seat": 3, "text": "有效发言"}]}])
        self.assertEqual([(c.seat, c.text) for c in clues.values()], [(3, "有效发言")])

    def test_sparse_turn_ranks_clues_before_selecting_the_least_compatible_eligible_seat(self):
        clues = public_clues(HISTORY[:1])
        for ranked, choices, expected in ((["E1", "E2"], (1, 2), 2), (["E2", "E1"], (1, 2), 1),
                                          (["E2", "E1"], (2,), 2)):
            draft = json.dumps({"most_to_least": ranked})
            self.assertEqual(resolve_ballot(draft, choices, clues)[0], expected)
        for ranked in (["E1"], ["E1", "E1"], ["E1", {}], ["E1", "E404"]):
            with self.subTest(ranked=ranked), self.assertRaisesRegex(ValueError, "vote_evidence_ranking"):
                resolve_ballot(json.dumps({"most_to_least": ranked}), (1, 2), clues)

    def test_one_json_fence_preserves_evidence_validation(self):
        clues = public_clues(HISTORY[:1])
        draft = '{"most_to_least":["E2","E1"]}'
        fence = "```json\n" + draft + "\n```"
        for wrapped in (fence, fence.replace("json", "", 1).replace("\n", "\r\n")):
            self.assertEqual(resolve_ballot(wrapped, (1, 2), clues), resolve_ballot(draft, (1, 2), clues))
        for extra in ("说明\n" + fence, fence + "\n下一段", fence + "\n" + fence,
                      fence.replace("```json", "```python"), fence[:-3]):
            with self.assertRaisesRegex(ValueError, "vote_evidence_json"):
                resolve_ballot(extra, (1, 2), clues)
        with self.assertRaisesRegex(ValueError, "vote_evidence_ranking"):
            resolve_ballot(fence.replace("E1", "E9"), (1, 2), clues)
        with self.assertRaisesRegex(ValueError, "vote_target"):
            resolve_ballot(fence, (3,), clues)

    def test_sparse_matcher_receives_only_the_card_and_anonymous_descriptions(self):
        task = parse_task(VOTE.replace('{"round": 1}', json.dumps({"history": HISTORY[:1]}, ensure_ascii=False)))
        prompt, clues = vote_request(task)
        self.assertIn(task.word, prompt)
        self.assertEqual({ref: clue.text for ref, clue in clues.items()}, json.loads(prompt.splitlines()[-1]))
        for hidden in ("未公布原稿", "own_seat", "eligible_seats", "1号", "2号", "4号"):
            self.assertNotIn(hidden, prompt)


class ChatBallotTest(unittest.IsolatedAsyncioTestCase):
    async def test_spark_routes_only_multi_seat_or_cross_turn_ballots_to_direct_matching(self):
        sparse = parse_task(VOTE.replace('{"round": 1}', json.dumps({"round": 1, "history": HISTORY[:1]})))
        history = [{"round": 1, "speeches": {"1": "下雨了", "2": "我要出门", "3": "我怕淋湿"}}]
        full = parse_task(VOTE.replace('{"round": 1}', json.dumps({"round": 1, "history": history})))
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1/v1") as client:
            player = AgentsPlayer(client, "Spark-X2.6", "chat-completions")
            for task, draft, effort in ((sparse, '{"most_to_least":["E1","E2"]}', None),
                                        (full, '{"lead":"E2","context":"E3"}', "none")):
                response = SimpleNamespace(final_output_as=lambda _: draft)
                with patch.object(Runner, "run", return_value=response) as run:
                    self.assertEqual(await player(task, SESSION, lambda *a, **kw: None), "我投2号")
                agent = run.await_args.args[0]
                self.assertEqual(agent.instructions, player.card_matcher.instructions)
                self.assertEqual(agent.model_settings.max_tokens, 512)
                self.assertEqual((agent.model_settings.extra_body or {}).get("reasoning_effort"), effort)

    async def test_multiturn_spark_ballot_preserves_first_output_budget_and_respects_override(self):
        task = parse_task(VOTE.replace('{"round": 1}', json.dumps({"round": 1, "history": HISTORY})))
        response = SimpleNamespace(final_output_as=lambda _: '{"lead":"E2","context":"E3"}')
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1/v1") as client:
            for name, mode, expected in (("Spark-X2.6", "auto", "none"), ("Spark-X2.6", "provider", None),
                                         ("other", "auto", None), ("other", "none", "none")):
                player = AgentsPlayer(client, name, "chat-completions", vote_reasoning=mode)
                with self.subTest(name=name, mode=mode), patch.object(Runner, "run", return_value=response) as run:
                    self.assertEqual(await player(task, SESSION, lambda *a, **kw: None), "我投2号")
                    run.assert_awaited_once()
                    agent = run.await_args.args[0]
                    self.assertEqual((agent.model_settings.extra_body or {}).get("reasoning_effort"), expected)

    async def test_repeated_claim_requests_correction_before_voting(self):
        history = [HISTORY[0], {"round": 2, "speeches": [{"seat": 1, "text": "一直，要插着电！"}]}]
        task = parse_task(VOTE.replace('{"round": 1}', json.dumps({"round": 2, "history": history})))
        drafts = [SimpleNamespace(final_output_as=lambda _, s=s: s)
                  for s in ('{"lead":"E1","context":"E3"}', '{"lead":"E2","context":"E3"}')]
        events = []
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1") as client:
            with patch.object(Runner, "run", side_effect=drafts) as model:
                result = await AgentsPlayer(client, "fixture")(task, SESSION, lambda e, **kw: events.append((e, kw)))
        self.assertIn("两次原话相同", model.await_args.kwargs["input"])
        self.assertEqual(result, "我投2号")
        self.assertEqual(events, [("draft_rejected", {"reason": "vote_evidence_repeat", "attempt": 1}),
                                  ("vote_evidence", {"seat": 2, "basis": "comparison", "refs": ["E2", "E3"]})])

    async def test_forced_vote_and_rejected_pk_drafts_are_not_model_evidence(self):
        events = []

        def record(event, **fields):
            events.append((event, fields))

        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1") as client:
            player = AgentsPlayer(client, "fixture")
            with patch.object(Runner, "run", return_value=SimpleNamespace(final_output_as=lambda _: "{}")) as model:
                forced = parse_task(pk_task(choices=(1,), snapshots=((1, 4),)))
                self.assertEqual(await player(forced, SESSION, record), "我投1号")
                model.assert_not_called()
                self.assertEqual(events, [("forced_pk_vote", {"seat": 1})])
                result = await player(parse_task(pk_task()), SESSION, record)
                self.assertIn(result, ("我投1号", "我投2号"))
                self.assertEqual(events[-1][0], "fallback_pk_draw")
                self.assertEqual(await player(parse_task(pk_task(choices=(2, 1))), SESSION, record), result)
                with self.assertRaises(InvalidOutput):
                    await player(parse_task(pk_task(snapshots=((1,),))), SESSION, record)
        self.assertNotIn("vote_evidence", [name for name, _ in events])

    async def test_empty_regular_vote_abstains_without_starting_a_model(self):
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1") as client:
            player = AgentsPlayer(client, "fixture")
            with patch.object(Runner, "run") as model:
                self.assertEqual(await player(parse_task(VOTE), SESSION, lambda *_a, **_kw: None), "我弃权")
                model.assert_not_called()

    async def test_regular_last_retry_accepts_only_the_latest_eligible_reference_with_time_left(self):
        history = [HISTORY[0], {"round": 2, "speeches": {"1": "带两节备件。", "4": "自己说的。"}}]
        text = VOTE.replace('{"round": 1}', json.dumps({"round": 2, "history": history}))
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1") as client:
            player = AgentsPlayer(client, "fixture")
            for last, budget in (("E3", 30), ("E4", 30), ("E1", 30), ("E3", 0.5)):
                with self.subTest(last=last, budget=budget):
                    events = []
                    outputs = [SimpleNamespace(final_output_as=lambda _, x=x: x) for x in ("{}", "{}", last)]
                    with patch.object(Runner, "run", side_effect=outputs) as model:
                        result = await player(replace(parse_task(text), deadline=time.monotonic() + budget),
                                              SESSION, lambda e, **kw: events.append((e, kw)))
                    self.assertEqual(model.await_count, 3 if budget > 1 else 2)
                    if budget > 1:
                        self.assertEqual(set(json.loads(model.await_args.kwargs["input"].splitlines()[-1])), {"E2", "E3"})
                    if last == "E3" and budget > 1:
                        self.assertEqual(result, "我投1号")
                        self.assertEqual(events[-1], ("vote_evidence", {"seat": 1, "basis": "card", "refs": ["E3"]}))
                    else:
                        self.assertEqual(events[-1][0], "fallback_regular_draw")
                        self.assertNotIn("refs", events[-1][1])
                        self.assertIn(result, ("我投1号", "我投2号"))

    async def test_incomplete_model_votes_do_not_abstain_when_there_are_descriptions(self):
        task = parse_task(VOTE.replace('{"round": 1}', json.dumps({"history": HISTORY}, ensure_ascii=False)))
        events = []
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1") as client:
            player = AgentsPlayer(client, "fixture")
            with patch.object(Runner, "run", side_effect=ModelBehaviorError("Incomplete model output")) as model:
                result = await player(task, SESSION, lambda e, **kw: events.append((e, kw)))
                self.assertEqual(model.await_count, 2)
        self.assertIn(result, ("我投1号", "我投2号"))
        self.assertEqual(events[-1], ("fallback_regular_draw",
                         {"reason": "vote_model_output", "attempt": 2, "seat": int(result[2])}))

    async def test_pk_through_chat_completions_returns_only_the_ballot(self):
        set_tracing_disabled(True)
        requests, events = [], []
        drafts = iter(('{"lead":"E1","context":"E1"}', '{"lead":"E1","context":"E3"}'))

        def reply(request):
            self.assertEqual(request.url.path, "/v1/chat/completions")
            body = json.loads(request.content)
            requests.append(body)
            return httpx2.Response(200, json={
                "id": "fixture", "object": "chat.completion", "created": 1, "model": "fixture",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": next(drafts)},
                             "finish_reason": "stop"}],
            })

        task = parse_task(VOTE.replace("第 1 轮投票", "第 1 轮 PK 投票").replace(
            '{"round": 1}', json.dumps({"round": 1, "history": HISTORY}, ensure_ascii=False)))
        transport = httpx2.AsyncClient(transport=httpx2.MockTransport(reply))
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1", http_client=transport) as client:
            player = AgentsPlayer(client, "fixture", "chat-completions")
            result = await player(task, SESSION, lambda event, **fields: events.append((event, fields)))
        self.assertEqual(result, "我投1号")
        self.assertEqual(len(requests), 2)
        self.assertTrue(all(body["model"] == "fixture" and body["max_tokens"] == 512 for body in requests))
        self.assertNotIn("未公布原稿", json.dumps(requests, ensure_ascii=False))
        self.assertEqual(events, [("draft_rejected", {"reason": "vote_evidence_turn", "attempt": 1}),
                                  ("vote_evidence", {"seat": 1, "basis": "contradiction", "refs": ["E1", "E3"]})])
