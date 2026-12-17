#!/usr/bin/env python3
"""Deterministic local replay for the Smolagents Undercover player.

The real referee renderer/parsers and the real BCN V3 WebSocket player path are used.
The model side is a deterministic smolagents Model test double (no external LLM calls),
and the other seats are deterministic scripted seats (OpenClaw/BCS are not started here).
Run with the package test environment:

    cd singlebox/agents/smolagents-undercover-player
    PYTHONPATH=src python tools/local_validation.py --write

Generated logs live under validation/ and state their replay conditions explicitly.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.util
import json
import re
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import yaml  # noqa: E402
from smolagents.models import ChatMessage, MessageRole, Model, TokenUsage  # noqa: E402
from websockets.asyncio.server import serve  # noqa: E402

from smolagents_player.brain import SmolagentsPlayer  # noqa: E402
from smolagents_player.config import Settings  # noqa: E402
from smolagents_player.domain import (  # noqa: E402
    READY_TEXT,
    PlayerTask,
    ballot_error,
    format_ballot,
    speech_error,
)
from smolagents_player.tasks import PrivateSeat, parse_task  # noqa: E402
from smolagents_player.transport import Connection  # noqa: E402

REFEREE_PATH = (
    ROOT.parent
    / "6bots_undercover_game_profile/referee/skills/undercover-game-referee/scripts/undercover.py"
)
SEAT_NAMES = {
    1: "稳健老陈",
    2: "Smolagents玩家",
    3: "话痨小满",
    4: "和事佬阿和",
    5: "逻辑控林工",
    6: "你",
}
SMOLAGENTS_SEAT = 2
HUMAN_SEAT = 6

SPEECH_PHRASES = (
    "日常里常见，用法各有讲究。",
    "用的时候得讲究点方法。",
    "平时不太留意，需要时才想起。",
    "家里一般都会备着一个。",
    "不同场合用法不太一样。",
    "说起来普通，细节还挺多。",
    "看着挺简单，其实门道不少。",
    "身边常见，用顺了很省事。",
    "很多地方都能看到它。",
    "用久了会发现小差别。",
)
EULOGY_TEMPLATES = (
    "我最不放心{target}号，那句描述和前面几位对不上。",
    "我怀疑{target}号，他说的细节和多数人不一样。",
    "我最不放心{target}号，前后说法有些矛盾。",
)


def load_referee():
    spec = importlib.util.spec_from_file_location("local_referee", REFEREE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def node_prompt(node_id: str, instruction: str, input_data: dict, upstream: str) -> str:
    return (
        f"[State Machine Task]\nnode_id: {node_id}\ndisplay_name: 玩家任务\n\n"
        f"[Input]\n{json.dumps(input_data, ensure_ascii=False)}\n\n"
        f"[Upstream Outputs]\n{upstream}\n\n[Instruction]\n{instruction}"
    )


def wrap_message(content: str) -> str:
    return (
        "[BCS Group Context]\n"
        f"- 参与者: {', '.join(SEAT_NAMES.values())}\n"
        "- 你是: Smolagents玩家(bot-2)\n"
        "- 你的角色: worker\n"
        "- 当前投递: chat.send (需要响应)\n"
        "- 发起方(driver): 主持人\n"
        "- 消息来自: 系统消息(bcs-system-message)\n\n"
        "[消息内容]\n"
        "[from:谁是卧底主持人] " + content
    )


def message_text(message: ChatMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            block["text"]
            for block in content
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        )
    return ""


@dataclass(frozen=True)
class GameSpec:
    number: int
    civilian_word: str
    undercover_word: str
    undercover_seat: int
    vote_plans: dict[int, dict[str, dict[int, int | None]]]
    invalid_once: frozenset[tuple[int, str, str]] = frozenset()
    max_rounds: int = 6


def _plan(
    rows: dict[int, tuple[str, dict[int, int | None]]],
) -> dict[int, dict[str, dict[int, int | None]]]:
    return {rnd: {stage: votes} for rnd, (stage, votes) in rows.items()}


GAME_SPECS = (
    GameSpec(
        number=1,
        civilian_word="雨伞",
        undercover_word="阳伞",
        undercover_seat=5,
        vote_plans={
            1: {"regular": {1: 4, 2: 4, 3: 4, 4: 1, 5: 4, 6: 4}},
            2: {"regular": {1: 2, 2: 1, 3: 1, 5: 1, 6: 1}},
            3: {"regular": {2: 5, 3: 5, 5: 2, 6: 5}},
        },
        invalid_once=frozenset({(1, "regular", "speak_2")}),
    ),
    GameSpec(
        number=2,
        civilian_word="牛奶",
        undercover_word="豆浆",
        undercover_seat=2,
        vote_plans={
            1: {"regular": {1: 3, 2: 1, 3: 1, 4: 1, 5: 1, 6: 1}},
            2: {
                "regular": {2: 3, 3: 4, 4: 2, 5: 4, 6: 3},
                "pk": {2: 3, 3: 4, 4: 3, 5: 3, 6: 3},
            },
            3: {"regular": {2: 4, 4: 5, 5: 4, 6: 4}},
            4: {"regular": {2: 5, 5: 6, 6: 5}},
        },
        invalid_once=frozenset({(2, "pk", "vote_2")}),
    ),
    GameSpec(
        number=3,
        civilian_word="面包",
        undercover_word="蛋糕",
        undercover_seat=4,
        vote_plans={
            1: {"regular": {1: 4, 2: 1, 3: 1, 4: 1, 5: 1, 6: 1}},
            2: {"regular": {2: 4, 3: 2, 4: 2, 5: 2, 6: 2}},
            3: {"regular": {3: 4, 4: 3, 5: 4, 6: 4}},
        },
        invalid_once=frozenset({(2, "regular", "speak_2")}),
    ),
)


class DeterministicModel(Model):
    """Model test double that produces valid outputs after optional one-shot invalid attempts."""

    def __init__(self, game: GameDriver):
        super().__init__(model_id="deterministic-replay")
        self.game = game
        self.calls = 0

    def generate(self, messages, **kwargs):
        self.calls += 1
        task = self.game.current_task
        assert task is not None, "GameDriver must set current_task before sending a task"
        retried = any(
            message.role == MessageRole.TOOL_RESPONSE
            and (
                "validate_" in message_text(message) or "failed with error" in message_text(message)
            )
            for message in messages
        )
        key = (self.game.state["round"], self.game.stage_name, task.node_id or "eulogy")
        if key in self.game.spec.invalid_once and not retried:
            if task.kind == "vote":
                answer = "投1号"  # missing exact '我投N号' envelope
            else:
                answer = f"{task.word}很常见。"  # leaks the private word
            return self._final(answer, input_tokens=28, output_tokens=6)
        if task.kind == "vote":
            answer = self.game.choose_vote(task)
        else:
            answer = self.game.choose_speech(task)
        return self._final(answer, input_tokens=31, output_tokens=7)

    @staticmethod
    def _final(answer: str, *, input_tokens: int, output_tokens: int) -> ChatMessage:
        from smolagents.models import ChatMessageToolCall, ChatMessageToolCallFunction

        return ChatMessage(
            role=MessageRole.ASSISTANT,
            content=None,
            tool_calls=[
                ChatMessageToolCall(
                    id="model-call",
                    type="function",
                    function=ChatMessageToolCallFunction(
                        name="final_answer", arguments={"answer": answer}
                    ),
                )
            ],
            token_usage=TokenUsage(input_tokens=input_tokens, output_tokens=output_tokens),
        )


@dataclass
class GameDriver:
    spec: GameSpec
    referee: Any
    ws: Any = None
    token_calls: int = 0
    current_task: PlayerTask | None = None
    stage_name: str = "regular"
    records: list[dict[str, Any]] = field(default_factory=list)
    protocol_frames: list[dict[str, Any]] = field(default_factory=list)
    started: float = field(default_factory=time.time)
    model: DeterministicModel = field(init=False)

    def __post_init__(self) -> None:
        self.model = DeterministicModel(self)
        self.state = self._initial_state()

    @property
    def session(self) -> str:
        return f"bcs_grp_local_{self.spec.number}:game-{self.spec.number}"

    def _initial_state(self) -> dict[str, Any]:
        seats = []
        for seat, name in SEAT_NAMES.items():
            role = "undercover" if seat == self.spec.undercover_seat else "civilian"
            seats.append(
                {
                    "seat": seat,
                    "kind": "human" if seat == HUMAN_SEAT else "bot",
                    "display": name,
                    "bot_name": None if seat == HUMAN_SEAT else name,
                    "bot_uuid": None if seat == HUMAN_SEAT else f"bot-{seat}",
                    "binding": None if seat == HUMAN_SEAT else f"seat{seat}",
                    "word": self.spec.undercover_word
                    if role == "undercover"
                    else self.spec.civilian_word,
                    "role": role,
                    "alive": True,
                    "eliminated_round": None,
                }
            )
        return {
            "session_id": self.session,
            "group_id": "local",
            "human_actor_id": "human-6",
            "referee_uuid": "referee",
            "config": {
                "max_rounds": self.spec.max_rounds,
                "players": 6,
                "undercover": 1,
                "difficulty": "medium",
            },
            "phase": "AWAIT_START",
            "round": 0,
            "rounds": [],
            "words": {
                "civilian": self.spec.civilian_word,
                "undercover": self.spec.undercover_word,
            },
            "seats": seats,
            "result": None,
        }

    def seat(self, seat: int) -> dict[str, Any]:
        return next(item for item in self.state["seats"] if item["seat"] == seat)

    def alive(self) -> list[dict[str, Any]]:
        return [item for item in self.state["seats"] if item["alive"]]

    def current_stage(self) -> dict[str, Any]:
        return self.referee.current_stage(self.state)

    def choose_speech(self, task: PlayerTask) -> str:
        if task.kind == "eulogy":
            other = next(
                item["seat"]
                for item in sorted(self.alive(), key=lambda s: s["seat"])
                if item["seat"] != task.seat
            )
            candidates = [template.format(target=other) for template in EULOGY_TEMPLATES]
        else:
            offset = (
                task.seat + self.state["round"] * 3 + (1 if self.stage_name == "pk" else 0)
            ) % len(SPEECH_PHRASES)
            candidates = list(SPEECH_PHRASES[offset:]) + list(SPEECH_PHRASES[:offset])
        for candidate in candidates:
            if speech_error(candidate, task) is None:
                return candidate
        raise RuntimeError(f"No safe deterministic speech for seat {task.seat}")

    def choose_vote(self, task: PlayerTask) -> str:
        if not task.allowed_targets:
            if task.allow_abstain:
                return "我弃权"
            raise RuntimeError(f"No legal vote targets for seat {task.seat}")
        plan = self.spec.vote_plans.get(self.state["round"], {}).get(self.stage_name, {})
        target = plan.get(task.seat)
        if target is None or target not in task.allowed_targets:
            target = task.allowed_targets[0]
        text = format_ballot(target)
        error = ballot_error(text, task)
        if error:
            raise RuntimeError(f"Invalid deterministic vote: {error}")
        return text

    def now(self) -> str:
        return datetime.now().astimezone().isoformat(timespec="milliseconds")

    def record(
        self,
        *,
        node_id: str,
        kind: str,
        seat: int,
        engine: str,
        started: str,
        finished: str,
        run_id: str,
        product: str,
        check: str,
        violation: str | None,
        model_requests: int = 0,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        self.records.append(
            {
                "round": self.state["round"],
                "stage": "PK" if self.referee.is_pk(self.state) else "常规",
                "stage_key": self.stage_name,
                "node_id": node_id,
                "kind": kind,
                "seat": seat,
                "engine": engine,
                "run_id": run_id,
                "started_at": started,
                "finished_at": finished,
                "state": "completed",
                "product": product,
                "referee_check": check,
                "violation": violation,
                "model_requests": model_requests,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
            }
        )

    async def send_and_wait(
        self, *, node_id: str, kind: str, seat: int, content: str, task: PlayerTask
    ) -> dict:
        assert self.ws is not None
        frame_id = f"g{self.spec.number}-r{self.state['round']}-{self.stage_name}-{node_id}"
        wrapped = wrap_message(content)
        self.current_task = task
        before_calls = self.model.calls
        started = self.now()
        frame = {
            "type": "req",
            "id": frame_id,
            "method": "chat.send",
            "params": {
                "session_key": self.session,
                "bcs_session_id": self.session,
                "timeout_ms": 30_000,
                "message": {"content": [{"type": "text", "text": wrapped}]},
            },
        }
        await self.ws.send(json.dumps(frame, ensure_ascii=False))
        ack = None
        terminal = None
        while ack is None or terminal is None:
            raw = await asyncio.wait_for(self.ws.recv(), timeout=15)
            incoming = json.loads(raw)
            self.protocol_frames.append(incoming)
            if incoming.get("type") == "res" and incoming.get("id") == frame_id:
                assert incoming.get("ok") is True, f"chat.send rejected: {incoming}"
                ack = incoming
            elif incoming.get("type") == "event" and incoming.get("event") == "chat":
                payload = incoming.get("payload", {})
                if payload.get("runId") == frame_id:
                    terminal = incoming
        payload = terminal["payload"]
        assert payload.get("state") == "final", f"Player terminal state was {payload.get('state')}"
        assert payload.get("sessionId") == self.session
        finished = self.now()
        usage = payload.get("usage", {})
        self.record(
            node_id=node_id,
            kind=kind,
            seat=seat,
            engine="Smolagents",
            started=started,
            finished=finished,
            run_id=frame_id,
            product=payload.get("content", ""),
            check="待主持人校验",
            violation=None,
            model_requests=self.model.calls - before_calls,
            input_tokens=usage.get("input", 0),
            output_tokens=usage.get("output", 0),
        )
        return {
            "run_id": frame_id,
            "content": payload.get("content", ""),
            "requests": self.model.calls - before_calls,
            "usage": usage,
            "ack": ack,
            "terminal": terminal,
        }

    def _private_seat(self, seat: int) -> PrivateSeat:
        target = self.seat(seat)
        return PrivateSeat(int(target["seat"]), str(target["word"]))

    def _scripted_speech_task(
        self, node_id: str, instruction: str, run_input: dict, upstream: str, seat: int
    ) -> PlayerTask:
        text = node_prompt(node_id, instruction, run_input, upstream)
        if seat == HUMAN_SEAT:
            word = str(self.seat(seat)["word"])
            max_match = re.search(r"不超过\s*(\d+)\s*个字", instruction)
            max_chars = int(max_match[1]) if max_match else self.referee.SPEECH_MAX_CHARS
            return PlayerTask(
                "speech",
                node_id,
                instruction,
                json.dumps(run_input, ensure_ascii=False),
                upstream,
                seat,
                word,
                max_chars,
            )
        return parse_task(text)

    def _build_speak_input(self) -> dict[str, Any]:
        living = sorted(self.alive(), key=lambda item: item["seat"])
        run_input: dict[str, Any] = {
            "opening": self.referee.opening_announcement(self.state, "speak", 1),
            "game": "谁是卧底",
            "round": self.state["round"],
            "alive": [f"{item['seat']}号 {item['display']}" for item in living],
            "history": self.referee.public_history(self.state),
            "rule": (
                f"用一句话（不超过{self.referee.SPEECH_MAX_CHARS}字）描述你的词语，"
                "不得说出词本身，也不得拆开说；"
                f"本轮的描述要钝到至少还能套在 "
                f"{self.referee.bluntness_n(self.state['round'])} 样别的东西上"
            ),
        }
        vote_history = self.referee.public_vote_history(self.state)
        if vote_history:
            run_input["voteHistory"] = vote_history
        if self.referee.is_pk(self.state):
            run_input["rule"] += "；本次是 PK，可基于公开发言和已公布票面辩解，不暴露私有信息"
        return run_input

    def _build_vote_input(self) -> dict[str, Any]:
        living = sorted(self.alive(), key=lambda item: item["seat"])
        run_input: dict[str, Any] = {
            "game": "谁是卧底",
            "round": self.state["round"],
            "phase": "投票",
            "opening": self.referee.opening_announcement(self.state, "vote", 1),
            "alive": [f"{item['seat']}号 {item['display']}" for item in living],
            "history": self.referee.public_history(self.state),
            "rule": (
                "只根据所有人历史全部发言，投出你认为词语和大家不一样的人；"
                "不能投自己；只交票号，不写理由"
            ),
        }
        vote_history = self.referee.public_vote_history(self.state)
        if vote_history:
            run_input["voteHistory"] = vote_history
        if self.referee.is_pk(self.state):
            run_input["phase"] = "PK 投票"
            run_input["rule"] += "；仅投本次 PK 玩家，禁止弃权"
        return run_input

    async def run_speech_stage(self) -> None:
        self.stage_name = "pk" if self.referee.is_pk(self.state) else "regular"
        yaml_text, _ = self.referee.render_speak_yaml(self.state)
        definition = yaml.safe_load(yaml_text)
        nodes = definition["runtime"]["state_machine"]["nodes"]
        run_input = self._build_speak_input()
        upstream_parts: list[str] = []
        for node_id, node in nodes.items():
            match = re.fullmatch(r"speak_(\d+)", node_id)
            if not match:
                continue
            seat = int(match[1])
            upstream = "\n\n".join(upstream_parts) if upstream_parts else "(none)"
            instruction = node["instruction"]
            if seat == SMOLAGENTS_SEAT:
                task_for_model = parse_task(node_prompt(node_id, instruction, run_input, upstream))
                result = await self.send_and_wait(
                    node_id=node_id,
                    kind="speech",
                    seat=seat,
                    content=node_prompt(node_id, instruction, run_input, upstream),
                    task=task_for_model,
                )
                content = result["content"]
                engine = "Smolagents"
            else:
                task = self._scripted_speech_task(node_id, instruction, run_input, upstream, seat)
                started = self.now()
                content = self.choose_speech(task)
                finished = self.now()
                engine = "人类输入席位（脚本驱动）" if seat == HUMAN_SEAT else "确定性脚本席位"
                self.record(
                    node_id=node_id,
                    kind="speech",
                    seat=seat,
                    engine=engine,
                    started=started,
                    finished=finished,
                    run_id=f"scripted-{self.spec.number}-r{self.state['round']}-{self.stage_name}-{node_id}",
                    product=content,
                    check="待主持人校验",
                    violation=None,
                )
            display, reason = self.referee.check_text(
                self.state, seat, content, self.referee.SPEECH_MAX_CHARS
            )
            stage_record = self.current_stage()
            stage_record["speeches"][str(seat)] = {
                "raw": content,
                "display": display,
                "violation": reason,
            }
            self.records[-1]["product"] = display
            self.records[-1]["referee_check"] = "通过" if reason is None else f"违规：{reason}"
            self.records[-1]["violation"] = reason
            if seat != SMOLAGENTS_SEAT and reason is not None:
                raise RuntimeError(f"Scripted seat {seat} produced an invalid speech: {reason}")
            upstream_parts.append(f"[{node_id}]\n{display}")

    async def run_vote_stage(self) -> None:
        self.stage_name = "pk" if self.referee.is_pk(self.state) else "regular"
        yaml_text, _ = self.referee.render_vote_yaml(self.state)
        definition = yaml.safe_load(yaml_text)
        nodes = definition["runtime"]["state_machine"]["nodes"]
        run_input = self._build_vote_input()
        bindings = {item["binding"]: item["seat"] for item in self.alive() if item.get("binding")}
        vote_nodes = [(node_id, node) for node_id, node in nodes.items() if node_id != "vote_start"]
        if "vote_start" in nodes:
            starter_binding = nodes["vote_start"]["assignee"]["binding"]
            starter_seat = bindings[starter_binding]
            node = nodes["vote_start"]
            instruction = node["instruction"]
            prompt = node_prompt("vote_start", instruction, run_input, "(none)")
            if starter_seat == SMOLAGENTS_SEAT:
                result = await self.send_and_wait(
                    node_id="vote_start",
                    kind="ready",
                    seat=starter_seat,
                    content=prompt,
                    task=parse_task(prompt),
                )
                product = result["content"]
                engine = "Smolagents"
            else:
                started, finished = self.now(), self.now()
                product = READY_TEXT
                engine = "确定性脚本席位"
                self.record(
                    node_id="vote_start",
                    kind="ready",
                    seat=starter_seat,
                    engine=engine,
                    started=started,
                    finished=finished,
                    run_id=f"scripted-{self.spec.number}-r{self.state['round']}-{self.stage_name}-vote_start",
                    product=product,
                    check="预备固定句，不计作投票",
                    violation=None,
                )
            check = "通过" if product == READY_TEXT else "预备句不一致"
            self.records[-1]["product"] = product
            self.records[-1]["referee_check"] = check
            if product != READY_TEXT:
                raise RuntimeError(f"vote_start returned {product!r}")
        voters = self.state["rounds"][-1]["order"]
        for node_id, node in vote_nodes:
            match = re.fullmatch(r"vote_(\d+)", node_id)
            if not match:
                continue
            seat = int(match[1])
            instruction = node["instruction"]
            prompt = node_prompt(node_id, instruction, run_input, "(none)")
            if seat == SMOLAGENTS_SEAT:
                task_for_model = parse_task(prompt)
                result = await self.send_and_wait(
                    node_id=node_id,
                    kind="vote",
                    seat=seat,
                    content=prompt,
                    task=task_for_model,
                )
                content = result["content"]
            else:
                task = parse_task(prompt) if seat != HUMAN_SEAT else None
                started, finished = self.now(), self.now()
                content = self.choose_vote(task) if task is not None else self._human_vote(seat)
                engine = "人类输入席位（脚本驱动）" if seat == HUMAN_SEAT else "确定性脚本席位"
                self.record(
                    node_id=node_id,
                    kind="vote",
                    seat=seat,
                    engine=engine,
                    started=started,
                    finished=finished,
                    run_id=f"scripted-{self.spec.number}-r{self.state['round']}-{self.stage_name}-{node_id}",
                    product=content,
                    check="待主持人校验",
                    violation=None,
                )
            _, reason = self.referee.check_text(
                self.state, seat, content, self.referee.VOTE_MAX_CHARS
            )
            target, note = self.referee.parse_vote(self.state, seat, content)
            if reason and reason != f"超过 {self.referee.VOTE_MAX_CHARS} 字":
                target, note = None, "投票内容违规，本票作废"
            display = (
                f"我投{target}号"
                if target is not None
                else ("我弃权" if note == "弃权" else "无效票")
            )
            stage_record = self.current_stage()
            stage_record["votes"][str(seat)] = {
                "raw": content,
                "display": display,
                "target": target,
                "violation": reason,
                "note": note,
            }
            if target is not None:
                check = f"有效票 → {target}号"
            elif note == "弃权":
                check = "明确弃权"
            else:
                check = f"无效票：{note or reason or '无法解析'}"
            self.records[-1]["product"] = display
            self.records[-1]["referee_check"] = check
            self.records[-1]["violation"] = reason
            if seat != SMOLAGENTS_SEAT and (target is None and note != "弃权"):
                raise RuntimeError(
                    f"Scripted seat {seat} ballot was not parsed: {content!r} {note!r}"
                )
        assert set(map(str, voters)) == set(self.current_stage()["votes"]), (
            f"vote_plan mismatch for round {self.state['round']} stage {self.stage_name}"
        )
        self._tally(voters)

    def _human_vote(self, seat: int) -> str:
        plan = self.spec.vote_plans.get(self.state["round"], {}).get(self.stage_name, {})
        target = plan.get(seat)
        if target is None:
            return "我弃权"
        return format_ballot(int(target))

    def _tally(self, voters: list[int]) -> None:
        stage = self.current_stage()
        counts: dict[int, int] = {}
        for seat in voters:
            record = stage["votes"][str(seat)]
            target = record["target"]
            if target is not None:
                counts[int(target)] = counts.get(int(target), 0) + 1
        top = max(counts.values()) if counts else 0
        candidates = sorted(seat for seat, count in counts.items() if count == top) if top else []
        tie = len(candidates) != 1
        eliminated = None if tie else candidates[0]
        if eliminated is not None:
            target = self.seat(eliminated)
            target["alive"] = False
            target["eliminated_round"] = self.state["round"]
        stage["counts"] = {str(seat): count for seat, count in counts.items()}
        stage["eliminated"] = eliminated
        stage["tie"] = tie
        stage["tallied"] = True
        pk = self.referee.is_pk(self.state)
        if pk:
            self.state["rounds"][-1]["eliminated"] = eliminated
        spies_alive = [item for item in self.alive() if item["role"] == "undercover"]
        survivors = self.alive()
        if len(candidates) > 1 and not pk:
            self.state["rounds"][-1]["pk"] = {
                "order": candidates,
                "speeches": {},
                "votes": {},
                "counts": {},
                "tie": False,
                "eliminated": None,
                "renders": {},
            }
            verdict, winner, reason = "pk", None, "最高票并列，进入 PK"
            self.state["phase"] = "AWAIT_PK_SPEAK_START"
        elif not spies_alive:
            verdict, winner, reason = "finished", "civilian", "卧底已经全部出局"
            self.state["phase"] = "FINISHED"
        elif len(survivors) <= 2:
            verdict, winner, reason = "finished", "undercover", "场上只剩两个人，卧底还在"
            self.state["phase"] = "FINISHED"
        elif self.state["round"] >= self.state["config"]["max_rounds"]:
            verdict, winner, reason = "finished", "undercover", "轮数用完了还没抓到卧底"
            self.state["phase"] = "FINISHED"
        else:
            verdict, winner, reason = "continue", None, ""
            self.state["phase"] = "AWAIT_NEXT_ROUND"
        self.state["last_verdict"] = {
            "verdict": verdict,
            "winner": winner,
            "reason": reason,
            "counts": counts,
            "eliminated": eliminated,
            "candidates": candidates,
            "round": self.state["round"],
            "stage": "PK" if pk else "常规",
        }
        if verdict == "finished":
            self.state["result"] = {
                "winner": winner,
                "reason": reason,
                "round": self.state["round"],
            }

    async def run_eulogy(self, seat: int) -> None:
        assert self.ws is not None or seat != SMOLAGENTS_SEAT
        living = sorted(self.alive(), key=lambda item: item["seat"])
        example_seat = living[0]["seat"] if living else seat
        message = (
            f"你在第 {self.state['round']} 轮被投出局了。"
            "按规矩你可以留一句遗言，主持人会念给全场听。\n\n"
            "到目前为止全场说过的话：\n"
            f"{self.referee.history_block(self.state)}\n\n"
            f"请说一句遗言，不超过 {self.referee.EULOGY_MAX_CHARS} 个字，语气还是你自己的性格，"
            "但必须有内容：挑一个你最怀疑的座位号，说清是他哪句话让你在意——"
            "把那句话里的关键几个字点出来。\n"
            f"例：「我最不放心 {example_seat} 号，『一只手拿着刚好』那句，"
            "跟前面几位不是一个路子。」\n\n"
            "三条硬规矩：\n"
            "1. 不许说出你自己那个词，也不许说它里面连续的两个字、或者把它拆开说全；"
            "不许用拼音、英文或谐音去指它。\n"
            "2. 不许说自己是不是卧底，也不许拿自己的词去和别人比——"
            "「跟我理解的不一样」「我的那个不是这样」这类话一个字都不能出现。"
            "你只能说别人的话和别人的话之间对不上。\n"
            "3. 只输出这一句遗言，不要解释、不要前缀。"
        )
        if seat == SMOLAGENTS_SEAT:
            task = parse_task(wrap_message(message), self._private_seat(seat))
            result = await self.send_and_wait(
                node_id="eulogy",
                kind="eulogy",
                seat=seat,
                content=message,
                task=task,
            )
            content = result["content"]
        else:
            task = PlayerTask(
                "eulogy",
                "",
                message,
                "{}",
                "",
                seat,
                str(self.seat(seat)["word"]),
                self.referee.EULOGY_MAX_CHARS,
            )
            started, finished = self.now(), self.now()
            content = self.choose_speech(task)
            engine = "人类输入席位（脚本驱动）" if seat == HUMAN_SEAT else "确定性脚本席位"
            self.record(
                node_id="eulogy",
                kind="eulogy",
                seat=seat,
                engine=engine,
                started=started,
                finished=finished,
                run_id=f"scripted-{self.spec.number}-r{self.state['round']}-eulogy-{seat}",
                product=content,
                check="待主持人校验",
                violation=None,
            )
        display, reason = self.referee.check_text(
            self.state, seat, content, self.referee.EULOGY_MAX_CHARS
        )
        self.records[-1]["product"] = display
        self.records[-1]["referee_check"] = "通过" if reason is None else f"违规：{reason}"
        self.records[-1]["violation"] = reason
        if seat != SMOLAGENTS_SEAT and reason is not None:
            raise RuntimeError(f"Scripted seat {seat} produced an invalid eulogy: {reason}")

    async def play(self) -> None:
        self.state["phase"] = "SPEAK_RUNNING"
        self._start_round()
        while self.state["phase"] != "FINISHED":
            # regular stage
            self.state["phase"] = "SPEAK_RUNNING"
            await self.run_speech_stage()
            self.state["phase"] = "VOTE_RUNNING"
            await self.run_vote_stage()
            verdict = self.state["last_verdict"]
            if verdict["verdict"] == "pk":
                self.state["phase"] = "PK_SPEAK_RUNNING"
                await self.run_speech_stage()
                self.state["phase"] = "PK_VOTE_RUNNING"
                await self.run_vote_stage()
                verdict = self.state["last_verdict"]
            if verdict["verdict"] == "finished":
                break
            eliminated = verdict["eliminated"]
            if eliminated is not None and self.seat(eliminated)["kind"] == "bot":
                await self.run_eulogy(eliminated)
            self._start_round()

    def _start_round(self) -> None:
        self.state["round"] += 1
        order = [item["seat"] for item in sorted(self.alive(), key=lambda s: s["seat"])]
        self.state["rounds"].append(
            {
                "round": self.state["round"],
                "order": order,
                "speeches": {},
                "votes": {},
                "counts": {},
                "eliminated": None,
                "tie": False,
                "renders": {},
            }
        )


async def handshake(ws) -> None:
    request = json.loads(await ws.recv())
    assert request["type"] == "req" and request["method"] == "bot.connect"
    assert request["params"]["protocol_version"] == 3
    await ws.send(
        json.dumps(
            {
                "type": "res",
                "id": request["id"],
                "ok": True,
                "payload": {
                    "is_new": False,
                    "token": "local-replay-token",
                    "bot_uuid": "smolagents-player-bot",
                    "protocol_version": 3,
                    "capabilities": {
                        "unified_run_events": True,
                        "tool_result_task_intent": False,
                        "canonical_session_id": True,
                    },
                },
            }
        )
    )


async def run_game(spec: GameSpec, referee: Any) -> GameDriver:
    driver = GameDriver(spec=spec, referee=referee)
    error: BaseException | None = None

    async def handler(ws) -> None:
        nonlocal error
        try:
            await handshake(ws)
            driver.ws = ws
            await driver.play()
        except BaseException as exc:  # surface inside run_game
            error = exc
        finally:
            await ws.close()

    async def onboard(settings: Settings, token: str) -> None:
        pass

    server = await serve(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    with tempfile.TemporaryDirectory(prefix="smolagents-replay-") as tmp:
        settings = Settings(
            base_url="http://unused.invalid",
            api_key="local-replay-key",
            model="deterministic-replay",
            bcs_ws_url=f"ws://127.0.0.1:{port}/ws/bot",
            bcs_api_url=f"http://127.0.0.1:{port}",
            name=SEAT_NAMES[SMOLAGENTS_SEAT],
            state_file=Path(tmp) / "identity.json",
            timeout=30,
        )
        connection = Connection(
            settings, SmolagentsPlayer(driver.model, timeout=30), onboard_bot=onboard
        )
        try:
            await asyncio.wait_for(connection.once(), timeout=60)
        finally:
            server.close()
            await server.wait_closed()
    if error is not None:
        raise error
    driver.token_calls = driver.model.calls
    return driver


def player_stats(driver: GameDriver) -> dict[str, int]:
    records = [r for r in driver.records if r["seat"] == SMOLAGENTS_SEAT]
    speech = [r for r in records if r["kind"] in {"speech"}]
    votes = [r for r in records if r["kind"] == "vote"]
    eulogies = [r for r in records if r["kind"] == "eulogy"]
    stats = {
        "seat": SMOLAGENTS_SEAT,
        "speech_nodes": len(speech),
        "speech_violations": sum(1 for r in speech if r["violation"]),
        "over_length": sum(1 for r in speech if r["violation"] and "超过" in r["violation"]),
        "word_leaks": sum(
            1
            for r in speech
            if r["violation"] and ("词" in r["violation"] or "字" in r["violation"])
        ),
        "vote_nodes": len(votes),
        "valid_votes": sum(1 for r in votes if r["referee_check"].startswith("有效票")),
        "explicit_abstentions": sum(1 for r in votes if r["referee_check"] == "明确弃权"),
        "invalid_votes": sum(1 for r in votes if r["referee_check"].startswith("无效票")),
        "unparseable_votes": sum(
            1
            for r in votes
            if r["referee_check"].startswith("无效票") and "无法解析" in r["referee_check"]
        ),
        "eulogy_nodes": len(eulogies),
        "eulogy_violations": sum(1 for r in eulogies if r["violation"]),
        "framework_retries": sum(
            max(0, r["model_requests"] - 1) for r in records if r["engine"] == "Smolagents"
        ),
        "completed_nodes": len(driver.records),
    }
    stats["word_leaks"] = stats["speech_violations"] - stats["over_length"]
    return stats


def render_markdown(driver: GameDriver) -> str:
    spec = driver.spec
    stats = player_stats(driver)
    result = driver.state["result"]
    winner = "平民阵营" if result["winner"] == "civilian" else "卧底阵营"
    lines = [
        f"# 第 {spec.number} 局：本地确定性回放对局记录",
        "",
        f"记录时间：{datetime.now().astimezone().isoformat(timespec='seconds')}。",
        f"本地会话：`{driver.session}`（本地 mock BCN，不是真实 BCS Session）。",
        "",
        "## 环境与回放边界",
        "",
        "- 主持人逻辑：仓库内原始 `undercover.py` 渲染指令与判定发言/投票（未修改）。",
        "- 玩家：`singlebox/agents/smolagents-undercover-player`，真实 BCN V3 WebSocket 握手、",
        "  `chat.send` ACK、`chat` 终态事件与 Smolagents `ToolCallingAgent` 校验重试路径。",
        "- 模型：`DeterministicModel`（smolagents `Model` 测试替身，不调用外部 LLM）。",
        "- 其他座位：确定性脚本驱动（未启动 OpenClaw 或 BCS 服务端）；",
        "  真实 OpenClaw 混合牌桌复现步骤见本目录上级的 `INTEGRATION-NOTE.zh-CN.md`。",
        "- 本记录用于复现协议契约、规则移植、校验重试与票面解析，不代表真实 OpenClaw 对局。",
        "",
        "## 终局",
        "",
        f"- 结果：{winner}获胜；原因：{result['reason']}；共 {result['round']} 轮。",
        f"- 协作/回放节点：{len(driver.records)} 个，全部发布终态 `final`。",
        f"- Smolagents 模型请求：{driver.token_calls} 次（含框架内部校验重试）。",
        "- 人类恢复消息数量：0（未发送主持人“卡住了”或任何恢复指令）。",
        "",
        "## 座位与执行者",
        "",
        "| 座位 | 公开名称 | 引擎/输入方式 |",
        "| --- | --- | --- |",
    ]
    for seat, name in SEAT_NAMES.items():
        if seat == SMOLAGENTS_SEAT:
            engine = "Smolagents（BCN V3 WebSocket）"
        elif seat == HUMAN_SEAT:
            engine = "人类输入席位（确定性脚本驱动）"
        else:
            engine = "确定性脚本席位（非 OpenClaw）"
        lines.append(f"| {seat} | {name} | {engine} |")

    lines += [
        "",
        "## 协作节点与公开产物",
        "",
        "节点按实际发送/处理顺序列出；主持人校验使用原 `undercover.py` 的 `check_text` 与",
        "`parse_vote`。发言/票面中的私有词已按主持人规则遮蔽或隐去。",
        "",
    ]
    section = 0
    for rnd in driver.state["rounds"]:
        for stage_key, prefix in (("regular", ""), ("pk", "PK ")):
            if stage_key == "pk" and not rnd.get("pk"):
                continue
            stage_records = [
                r
                for r in driver.records
                if r["round"] == rnd["round"] and r["stage_key"] == stage_key
            ]
            speech_records = [r for r in stage_records if r["kind"] == "speech"]
            vote_records = [r for r in stage_records if r["kind"] in {"vote", "ready"}]
            stage_payload = rnd["pk"] if stage_key == "pk" else rnd
            for records, title, is_vote in (
                (speech_records, prefix + "发言", False),
                (vote_records, prefix + "投票", True),
            ):
                if not records:
                    continue
                section += 1
                lines += _render_stage(
                    section,
                    rnd["round"],
                    title,
                    records,
                    stage_payload if is_vote else None,
                    driver,
                )
        eulogies = [
            r for r in driver.records if r["round"] == rnd["round"] and r["kind"] == "eulogy"
        ]
        if eulogies:
            section += 1
            lines += [
                "",
                f"### {section}. 第 {rnd['round']} 轮 · 遗言",
                "",
                "| node_id | 执行者 | 开始 | 完成 | 状态 | 引擎 | 公开产物 | 主持人校验 |",
                "| --- | --- | --- | --- | --- | --- | --- | --- |",
            ]
            for record in eulogies:
                lines.append(_table_row(record))
        if rnd["round"] == result["round"]:
            break

    lines += [
        "",
        "## 本玩家验收统计",
        "",
        "| 指标 | 数值 |",
        "| --- | --- |",
        f"| 座位 | {stats['seat']} |",
        f"| 发言/PK 发言/遗言节点 | {stats['speech_nodes'] + stats['eulogy_nodes']} |",
        f"| 发言违规（含遗言） | {stats['speech_violations'] + stats['eulogy_violations']} |",
        f"| 其中：超字数 | {stats['over_length']} |",
        f"| 其中：泄词 | {stats['word_leaks']} |",
        f"| 投票次数（含 PK） | {stats['vote_nodes']} |",
        f"| 有效票 | {stats['valid_votes']} |",
        f"| 明确弃权 | {stats['explicit_abstentions']} |",
        f"| 无效票 | {stats['invalid_votes']} |",
        f"| 其中：投票格式无法解析 | {stats['unparseable_votes']} |",
        f"| 发布前框架校验重试 | {stats['framework_retries']} |",
        f"| 完整节点数 | {stats['completed_nodes']} |",
        "",
        "## 数据来源与复现",
        "",
        "- 本记录由 `tools/local_validation.py --write` 生成；原始节点记录与协议帧写入",
        f"  `validation/raw/game-{spec.number:02d}.json`（不含私有词牌与完整任务提示）。",
        "- 复跑命令：",
        "",
        "```bash",
        "cd singlebox/agents/smolagents-undercover-player",
        "PYTHONPATH=src python tools/local_validation.py --write",
        "```",
        "",
    ]
    return "\n".join(lines)


def _table_row(record: dict[str, Any]) -> str:
    return (
        f"| {record['node_id']} | {record['seat']}号 {SEAT_NAMES[record['seat']]} | "
        f"{_clock(record['started_at'])} | {_clock(record['finished_at'])} | "
        f"{record['state']} | {record['engine']} | {record['product']} | "
        f"{record['referee_check']} |"
    )


def _clock(iso: str) -> str:
    return iso.split("T", 1)[-1][:-6] if "T" in iso else iso


def _render_stage(
    section: int,
    rnd: int,
    title: str,
    records: list[dict[str, Any]],
    stage_payload: dict[str, Any] | None,
    driver: GameDriver,
) -> list[str]:
    out = [
        "",
        f"### {section}. 第 {rnd} 轮 · {title}",
        "",
        "| node_id | 执行者 | 开始 | 完成 | 状态 | 引擎 | 公开产物 | 主持人校验 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in records:
        out.append(_table_row(item))
    if stage_payload is not None:
        counts = stage_payload.get("counts", {})
        out.append("")
        out.append(f"计票：{_format_counts(counts, driver)}")
        eliminated = stage_payload.get("eliminated")
        if eliminated is not None:
            out.append(f"结果：{eliminated}号 {driver.seat(eliminated)['display']} 出局。")
        elif stage_payload.get("tie"):
            out.append("结果：平票，无人出局。")
    else:
        violations = sum(1 for item in records if item["violation"])
        out.append("")
        out.append(f"本阶段：{len(records)} 条发言；主持人记录的发言违规：{violations}。")
    return out


def _format_counts(counts: dict[str, Any], driver: GameDriver) -> str:
    if not counts:
        return "零有效票"
    pairs = sorted(
        ((int(seat), int(count)) for seat, count in counts.items()),
        key=lambda item: (-item[1], item[0]),
    )
    return "；".join(f"{seat}号 {driver.seat(seat)['display']} {count} 票" for seat, count in pairs)


def sanitized(driver: GameDriver) -> dict[str, Any]:
    stats = player_stats(driver)
    result = driver.state["result"]
    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "mode": "deterministic-local-replay",
        "notes": (
            "Real referee script render/check/parse and real BCN V3 WebSocket / "
            "Smolagents player path; deterministic model test double (no external LLM); "
            "other seats are deterministic scripts; OpenClaw and BCS server were not started."
        ),
        "game": driver.spec.number,
        "session": driver.session,
        "seats": [
            {
                "seat": seat,
                "name": name,
                "engine": (
                    "smolagents-bcn-v3"
                    if seat == SMOLAGENTS_SEAT
                    else ("human-input-scripted" if seat == HUMAN_SEAT else "scripted-seat")
                ),
            }
            for seat, name in SEAT_NAMES.items()
        ],
        "result": result,
        "player_stats": stats,
        "model_calls": driver.token_calls,
        "nodes": driver.records,
        "protocol_frames": driver.protocol_frames,
    }


def write_outputs(drivers: list[GameDriver], validation_dir: Path) -> None:
    validation_dir.mkdir(parents=True, exist_ok=True)
    raw_dir = validation_dir / "raw"
    raw_dir.mkdir(exist_ok=True)
    summary = []
    for driver in drivers:
        markdown = render_markdown(driver)
        path = validation_dir / f"game-{driver.spec.number:02d}.zh-CN.md"
        path.write_bytes((markdown + "\n").encode("utf-8"))
        raw_path = raw_dir / f"game-{driver.spec.number:02d}.json"
        raw_text = json.dumps(sanitized(driver), ensure_ascii=False, indent=2) + "\n"
        raw_bytes = raw_text.encode("utf-8")
        raw_path.write_bytes(raw_bytes)
        raw_hash = hashlib.sha256(raw_bytes).hexdigest()
        summary.append(
            {
                "game": driver.spec.number,
                "log": path.name,
                "raw": f"raw/{raw_path.name}",
                "raw_sha256": raw_hash,
                "result": driver.state["result"],
                "stats": player_stats(driver),
            }
        )
    (validation_dir / "summary.json").write_bytes(
        (json.dumps({"games": summary}, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    )


async def main_async(write: bool) -> None:
    referee = load_referee()
    drivers = []
    for spec in GAME_SPECS:
        driver = await run_game(spec, referee)
        drivers.append(driver)
        stats = player_stats(driver)
        print(
            f"game {spec.number}: winner={driver.state['result']['winner']} "
            f"rounds={driver.state['result']['round']} nodes={stats['completed_nodes']} "
            f"votes={stats['valid_votes']}/{stats['vote_nodes']} "
            f"violations={stats['speech_violations'] + stats['eulogy_violations']} "
            f"retries={stats['framework_retries']}"
        )
        assert stats["invalid_votes"] == 0, f"game {spec.number} has invalid votes"
        assert stats["unparseable_votes"] == 0
        assert stats["speech_violations"] == 0 and stats["eulogy_violations"] == 0
    if write:
        write_outputs(drivers, ROOT / "validation")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run deterministic Smolagents Undercover replay games"
    )
    parser.add_argument(
        "--write", action="store_true", help="Write validation logs and raw records"
    )
    args = parser.parse_args()
    asyncio.run(main_async(args.write))


if __name__ == "__main__":
    main()
