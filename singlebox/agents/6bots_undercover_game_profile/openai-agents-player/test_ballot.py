import json
import unittest
from unittest.mock import patch

from agents import ModelBehaviorError, set_tracing_disabled
import httpx2
from openai import AsyncOpenAI

from ballot import public_clues, resolve_ballot
from player import AgentsPlayer, Runner, parse_task, vote_request
from test_player import SESSION, VOTE


HISTORY = [
    {"round": 1, "speeches": {"1": {"display": "一直要插着电。", "raw": "未公布原稿"},
                              "2": {"display": "只靠一只手摇。"}}},
    {"round": 1, "stage": "pk", "speeches": [{"seat": 1, "text": "从来不用电。"}]},
]


class BallotTest(unittest.TestCase):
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
    async def test_empty_regular_vote_abstains_without_starting_a_model(self):
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1") as client:
            player = AgentsPlayer(client, "fixture")
            with patch.object(Runner, "run") as model:
                self.assertEqual(await player(parse_task(VOTE), SESSION, lambda *_a, **_kw: None), "我弃权")
                model.assert_not_called()

    async def test_incomplete_model_votes_follow_the_same_retry_and_abstention_rules(self):
        task = parse_task(VOTE.replace('{"round": 1}', json.dumps({"history": HISTORY}, ensure_ascii=False)))
        events = []
        async with AsyncOpenAI(api_key="fixture", base_url="http://127.0.0.1:1/v1") as client:
            player = AgentsPlayer(client, "fixture")
            with patch.object(Runner, "run", side_effect=ModelBehaviorError("Incomplete model output")) as model:
                self.assertEqual(await player(task, SESSION, lambda e, **kw: events.append((e, kw))), "我弃权")
                self.assertEqual(model.await_count, 2)
        self.assertEqual(events[-1], ("fallback_abstain", {"reason": "vote_model_output", "attempt": 2}))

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
