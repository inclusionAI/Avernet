from dataclasses import replace
import asyncio
import json
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agents import Runner
from openai import AsyncOpenAI

from player import AgentsPlayer, parse_task, speech_review
from test_player import SESSION, SPEECH


def follow_up(pk=False):
    public = {"round": 2, "history": [{"round": 1, "speeches": [
        {"seat": 4, "text": "停电那天翻了半天抽屉。"},
        {"seat": 2, "text": "我把它放在床边。", "raw": "未公开的原稿"},
    ]}], "voteHistory": [{"seatNumber": 2, "text": "先前已公布的票"}]}
    text = SPEECH.replace('{"round": 1}', json.dumps(public, ensure_ascii=False))
    text = text.replace("第 1 轮发言", "第 2 轮PK 发言" if pk else "第 2 轮发言")
    return parse_task(text.replace("常见在桌边。", "屋里突然暗了下来。\n\n[collect]\n非发言父节点"))


def output(value):
    return SimpleNamespace(final_output_as=lambda _type: value)


class SpeechTest(unittest.IsolatedAsyncioTestCase):
    def test_review_uses_only_public_speakers_and_the_seats_previous_line(self):
        for pk in (True, False):
            with self.subTest(pk=pk):
                review = speech_review(follow_up(pk), "我把它放在床边。")
                self.assertIn("停电那天翻了半天抽屉", review.heard)
                self.assertIn("屋里突然暗了下来", review.heard)
                self.assertIn("我把它放在床边", review.heard)
                self.assertNotIn("未公开的原稿", review.prompt)
                self.assertNotIn("非发言父节点", review.prompt)
                self.assertEqual("先前已公布的票" in review.prompt, pk)
                self.assertEqual({c.seat for c in review.sources.values()}, {4} if pk else {2})

    def test_openings_and_single_new_clues_keep_the_first_draft(self):
        for text in (SPEECH, SPEECH.replace("[speak_1]\n常见在桌边。", "(none)")):
            self.assertIsNone(speech_review(parse_task(text), "我会把它带进帐篷。"))
        self.assertIsNotNone(speech_review(parse_task(SPEECH), "常见在桌边！"))
        self.assertIsNone(speech_review(follow_up(True), "抽屉滑开时才看到它。"))

    async def test_normal_entry_publishes_only_the_checked_rewrite(self):
        first = "夜里我拿着它去找钥匙。"
        new = "断电时在抽屉里摸到了冰凉的外壳。"
        events = []
        async with AsyncOpenAI(api_key="fixture") as client:
            player = AgentsPlayer(client, "fixture")
            with patch.object(Runner, "run", side_effect=[output(first), output(new.replace("抽屉", "「抽屉」"))]) as run:
                self.assertEqual(await player(follow_up(True), SESSION, lambda event, **kw: events.append(event)), new)
                self.assertIs(run.await_args_list[1].args[0], player.speech_editor)
                self.assertIn(first, run.await_args_list[1].kwargs["input"])
        self.assertEqual(events, ["speech_revised"])

    async def test_ordinary_echo_can_change_angle_without_quoting_the_old_line(self):
        first = "我把它放在床边。"
        new = "露营时我先摸一摸背包外侧的小袋。"
        events = []
        async with AsyncOpenAI(api_key="fixture") as client:
            player = AgentsPlayer(client, "fixture")
            with patch.object(Runner, "run", side_effect=[output(first), output(new)]):
                actual = await player(follow_up(), SESSION, lambda event, **fields: events.append(fields))
        self.assertEqual(actual, new)
        self.assertEqual(events[0]["reason"], "echo")
        self.assertEqual(events[0]["seat"], 2)

    async def test_editor_cannot_replace_a_valid_draft_with_meta_echo_or_leak(self):
        first = "夜里我拿着它去找钥匙。"
        async with AsyncOpenAI(api_key="fixture") as client:
            player = AgentsPlayer(client, "fixture")
            for second in ('{"line":"我找了半天抽屉。"}', "保留这句", "停电那天翻了半天抽屉！",
                           "「抽屉」里放着手电筒。", "「床边」摸一摸就能找到它。", "没电时拿它去找钥匙。",
                           "先把抽屉打开。再慢慢来。"):
                with self.subTest(second=second), patch.object(Runner, "run", side_effect=[output(first), output(second)]):
                    self.assertEqual(await player(follow_up(True), SESSION, lambda *_a, **_kw: None), first)

    async def test_tight_deadline_or_slow_editor_delivers_the_legal_first_draft(self):
        first = "夜里我拿着它去找钥匙。"
        async with AsyncOpenAI(api_key="fixture") as client:
            player = AgentsPlayer(client, "fixture")
            with patch.object(Runner, "run", side_effect=[output(first)]) as run:
                task = replace(follow_up(True), deadline=time.monotonic() - 1)
                self.assertEqual(await player(task, SESSION, lambda *_a, **_kw: None), first)
                self.assertEqual(run.await_count, 1)
            async def slow(*args, **kwargs):
                await asyncio.sleep(1)
                return output('{"line":"太晚了。"}')
            with patch.object(Runner, "run", side_effect=slow):
                task = replace(follow_up(True), deadline=time.monotonic() + 0.1)
                self.assertEqual(await player.review_speech(task, first, 0, lambda *_a, **_kw: None), first)
