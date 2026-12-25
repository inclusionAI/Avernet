"""Shared pytest fixtures, deterministic offline CrewAI BaseLLM, and referee loader."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from crewai import BaseLLM
from pydantic import BaseModel, Field

from crewai_undercover_player.config import disable_crewai_telemetry

disable_crewai_telemetry()

REPO_ROOT = Path(__file__).resolve().parents[4]
REFEREE_SCRIPT = (
    REPO_ROOT
    / "singlebox"
    / "agents"
    / "6bots_undercover_game_profile"
    / "referee"
    / "skills"
    / "undercover-game-referee"
    / "scripts"
    / "undercover.py"
)


class ScriptedCrewLLM(BaseLLM):
    """Deterministic offline CrewAI BaseLLM for unit tests (zero network traffic)."""

    responses: list[Any] = Field(default_factory=list)
    delay_sec: float = 0.0
    recorded_messages: list[Any] = Field(default_factory=list)
    recorded_tools: list[Any] = Field(default_factory=list)
    recorded_models: list[Any] = Field(default_factory=list)
    call_count: int = 0
    on_call: Callable[[Any, Any], Any] | None = None

    def _next_output(self, messages: Any, response_model: Any) -> str:
        idx = self.call_count
        self.call_count += 1
        self.recorded_messages.append(messages)
        self.recorded_models.append(response_model)

        if self.on_call is not None:
            result = self.on_call(messages, response_model)
        elif idx < len(self.responses):
            result = self.responses[idx]
        elif self.responses:
            result = self.responses[-1]
        else:
            result = {"speech": "生活里挺常见，细节各自感受不太一样。"}

        if isinstance(result, Exception):
            raise result
        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False)

    def call(
        self,
        messages: str | list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        callbacks: list[Any] | None = None,
        available_functions: dict[str, Any] | None = None,
        from_task: Any = None,
        from_agent: Any = None,
        response_model: type[BaseModel] | None = None,
    ) -> str:
        del callbacks, available_functions, from_task, from_agent
        self.recorded_tools.append(tools)
        if self.delay_sec > 0:
            time.sleep(self.delay_sec)
        return self._next_output(messages, response_model)

    async def acall(
        self,
        messages: str | list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        callbacks: list[Any] | None = None,
        available_functions: dict[str, Any] | None = None,
        from_task: Any = None,
        from_agent: Any = None,
        response_model: type[BaseModel] | None = None,
    ) -> str:
        del callbacks, available_functions, from_task, from_agent
        self.recorded_tools.append(tools)
        if self.delay_sec > 0:
            await asyncio.sleep(self.delay_sec)
        return self._next_output(messages, response_model)


@pytest.fixture(scope="session")
def referee_module() -> ModuleType:
    """Load the repository's unmodified undercover.py referee script for contract tests."""
    assert REFEREE_SCRIPT.exists(), f"Referee script not found: {REFEREE_SCRIPT}"
    spec = importlib.util.spec_from_file_location("undercover_referee_under_test", REFEREE_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_referee_state(
    *,
    round_num: int = 1,
    stage: str = "regular",
    pk_order: list[int] | None = None,
    dead_seats: set[int] | None = None,
) -> dict[str, Any]:
    """Construct a valid undercover.py v6 state dict for contract validation."""
    dead = dead_seats or set()
    seats = [
        {
            "seat": 1,
            "kind": "bot",
            "binding": "player_laochen",
            "bot_uuid": "bot-1",
            "display": "老陈",
            "role": "civilian",
            "word": "咖啡",
            "alive": 1 not in dead,
        },
        {
            "seat": 2,
            "kind": "bot",
            "binding": "player_xiaoman",
            "bot_uuid": "bot-2",
            "display": "CrewAI小满",
            "role": "civilian",
            "word": "咖啡",
            "alive": 2 not in dead,
        },
        {
            "seat": 3,
            "kind": "bot",
            "binding": "player_luoji",
            "bot_uuid": "bot-3",
            "display": "林工",
            "role": "undercover",
            "word": "奶茶",
            "alive": 3 not in dead,
        },
        {
            "seat": 4,
            "kind": "bot",
            "binding": "player_xijing",
            "bot_uuid": "bot-4",
            "display": "阿浪",
            "role": "civilian",
            "word": "咖啡",
            "alive": 4 not in dead,
        },
        {
            "seat": 5,
            "kind": "bot",
            "binding": "player_hehe",
            "bot_uuid": "bot-5",
            "display": "阿和",
            "role": "civilian",
            "word": "咖啡",
            "alive": 5 not in dead,
        },
        {
            "seat": 6,
            "kind": "human",
            "binding": "human",
            "bot_uuid": None,
            "display": "人类玩家",
            "role": "civilian",
            "word": "咖啡",
            "alive": 6 not in dead,
        },
    ]
    alive_order = [s["seat"] for s in seats if s["alive"]]
    round_record: dict[str, Any] = {
        "round": round_num,
        "order": alive_order,
        "speeches": {},
        "votes": {},
        "counts": {},
        "renders": {"speak": 1, "vote": 1},
        "tie": False,
        "eliminated": None,
    }
    phase = "SPEAK_RUNNING"
    if stage == "pk":
        phase = "PK_VOTE_RUNNING"
        round_record["pk"] = {
            "order": pk_order or [1, 3],
            "speeches": {},
            "votes": {},
            "counts": {},
            "renders": {"speak": 1, "vote": 1},
            "tie": False,
            "eliminated": None,
        }
    return {
        "version": 6,
        "session_id": "grp-test:11223344",
        "group_id": "grp-test",
        "referee_uuid": "bot-ref",
        "human_actor_id": "user-1",
        "phase": phase,
        "round": round_num,
        "words": {"civilian": "咖啡", "undercover": "奶茶"},
        "seats": seats,
        "rounds": [round_record],
        "config": {"players": 6, "undercover": 1, "difficulty": "medium", "max_rounds": 6},
    }


def wrap_state_machine_task(
    *,
    node_id: str,
    display_name: str,
    input_text: str,
    upstream_outputs: list[tuple[str, str]],
    instruction: str,
    group_preamble: str = "",
) -> str:
    """Format a prompt identically to apps/bcs/.../bcs-collaboration-runtime/src/runtime.rs."""
    if upstream_outputs:
        upstream_block = "".join(f"\n[{uid}]\n{text}\n" for uid, text in upstream_outputs)
    else:
        upstream_block = "\n(none)\n"

    core = (
        f"[State Machine Task]\n"
        f"node_id: {node_id}\n"
        f"display_name: {display_name}\n\n"
        f"[Input]\n{input_text}\n\n"
        f"[Upstream Outputs]{upstream_block}\n\n"
        f"[Instruction]\n{instruction}"
    )
    if group_preamble:
        return f"{group_preamble.rstrip()}\n\n{core}"
    return core
