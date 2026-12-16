#!/usr/bin/env python3
"""
AutoGen (`autogen-agentchat`) Undercover Player Engine & Rule Compliance Guardrail.

Ports the OpenClaw player skill (`undercover-game-player`) and persona (`player-xiaoman`)
to Microsoft AutoGen (`autogen_agentchat.agents.AssistantAgent`), enforcing strict
protocol compliance with `referee/skills/undercover-game-referee/scripts/undercover.py`:
  - Isolated per-task execution (no cross-session or cross-node private leakage)
  - Exact `vote_start` verbatim echo (`投票开始，请大家投出一票，等待主持人公布结果。`)
  - Speech compliance check & AutoGen self-correction retry (<=25 chars, zero exact-word /
    2-char bigram / scattered-char leak, no meta-info or prefixes)
  - Strict vote formatting (`我投N号` or `我弃权`, never self-voting, PK abstain forbidden)
  - Eulogy compliance (<=35 chars, zero word/identity disclosure)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol

SPEECH_MAX_CHARS = 25
EULOGY_MAX_CHARS = 35
VOTE_START_ECHO = "投票开始，请大家投出一票，等待主持人公布结果。"

XIAOMAN_SYSTEM_PROMPT = """你是「谁是卧底」玩家小满（由 AutoGen 引擎驱动）。
说话方式：
- 用生活场景和画面来描述词语，不用定义和参数。
- 句子有生活气，自然简短，严格遵守当前任务的字数上限和钝度要求。
- 绝不输出自己的词本身、词里连续的两个字、或把词的所有字拆散出现在同一句里，也不用英文/拼音/谐音。
- 绝不说「我的词是」「我是平民」「我是卧底」等元信息，不点评规则，不反问，不空回复。
- 只输出要求的那一句话本身：不加引号、编号、前缀、解释或 JSON。
- 投票任务只输出「我投N号」（阿拉伯数字）或允许时的「我弃权」，绝不写理由。"""

META_FORBIDDEN_PATTERNS = (
    r"我的词是",
    r"我拿到的是",
    r"我是卧底",
    r"我是平民",
    r"本轮",
    r"规则",
)


class AgentBackend(Protocol):
    """Minimal async interface satisfied by AutoGenAssistantBackend (and test fakes)."""

    async def generate(self, system_prompt: str, user_prompt: str) -> str: ...


class AutoGenAssistantBackend:
    """
    Production backend powered by Microsoft AutoGen (`autogen-agentchat`).
    Creates a fresh stateless `AssistantAgent` per node invocation so the player strictly
    sees ONLY the current node's visible `[Input]` and `[Upstream Outputs]`.
    """

    def __init__(
        self,
        model: str,
        base_url: str,
        api_key: str,
        temperature: float = 0.6,
        max_tokens: int = 128,
        model_info: dict[str, Any] | None = None,
    ) -> None:
        from autogen_ext.models.openai import OpenAIChatCompletionClient

        kwargs: dict[str, Any] = {
            "model": model,
            "base_url": base_url,
            "api_key": api_key,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if model_info is not None:
            kwargs["model_info"] = model_info
        else:
            # Explicit model_info allows arbitrary OpenAI-compatible endpoints (vLLM/SGLang/DeepSeek/Ling)
            kwargs["model_info"] = {
                "vision": False,
                "function_calling": True,
                "json_output": True,
                "structured_output": False,
                "family": "unknown",
            }
        self._client = OpenAIChatCompletionClient(**kwargs)

    async def generate(self, system_prompt: str, user_prompt: str) -> str:
        from autogen_agentchat.agents import AssistantAgent
        from autogen_agentchat.messages import TextMessage
        from autogen_core import CancellationToken

        agent = AssistantAgent(
            name="undercover_player_xiaoman",
            model_client=self._client,
            system_message=system_prompt,
        )
        response = await agent.on_messages(
            [TextMessage(content=user_prompt, source="bcn_referee")],
            cancellation_token=CancellationToken(),
        )
        return str(response.chat_message.content or "").strip()

    async def close(self) -> None:
        await self._client.close()


@dataclass
class TaskSpec:
    kind: str  # vote_start | speech | pk_speech | vote | pk_vote | eulogy | ready
    seat: int | None = None
    word: str | None = None
    max_chars: int = SPEECH_MAX_CHARS
    legal_targets: list[int] = field(default_factory=list)
    allow_abstain: bool = True


def parse_task_spec(prompt_text: str) -> TaskSpec:
    """Parse task type, seat, private word, char limit, and legal vote targets from referee node text."""
    if "【投票预备确认】" in prompt_text or VOTE_START_ECHO in prompt_text:
        return TaskSpec(kind="vote_start")

    seat_match = re.search(r"你是\s*(\d+)\s*号", prompt_text)
    seat = int(seat_match.group(1)) if seat_match else None

    word_match = re.search(r"词(?:是|为)?\s*【([^】]+)】", prompt_text)
    if not word_match:
        word_match = re.search(r"【你的词语】\s*([^\s\n]+)", prompt_text)
    word = word_match.group(1).strip() if word_match else None

    max_match = re.search(r"不超过\s*(\d+)\s*个?字", prompt_text)
    max_chars = int(max_match.group(1)) if max_match else SPEECH_MAX_CHARS

    # Detect vote vs PK vote
    if "投票" in prompt_text and ("我投N号" in prompt_text or "可以投" in prompt_text):
        is_pk = "PK" in prompt_text
        allow_abstain = not is_pk and ("禁止弃权" not in prompt_text)
        targets: list[int] = []
        m_targets = re.search(r"可以投[：:]\s*([^\n。；;]+)", prompt_text)
        if m_targets:
            targets = [int(n) for n in re.findall(r"(\d+)\s*号", m_targets.group(1))]
        if seat is not None:
            targets = [t for t in targets if t != seat]
        return TaskSpec(
            kind="pk_vote" if is_pk else "vote",
            seat=seat,
            word=word,
            max_chars=10,
            legal_targets=targets,
            allow_abstain=allow_abstain,
        )

    # Detect eulogy (遗言)
    if "遗言" in prompt_text:
        return TaskSpec(
            kind="eulogy",
            seat=seat,
            word=word,
            max_chars=int(max_match.group(1)) if max_match else EULOGY_MAX_CHARS,
        )

    # Detect ready check (预备)
    if ("准备好了" in prompt_text or "预备" in prompt_text) and word is None:
        return TaskSpec(kind="ready", seat=seat, max_chars=25)

    # Default: regular speech or PK speech
    is_pk = "PK" in prompt_text
    return TaskSpec(
        kind="pk_speech" if is_pk else "speech",
        seat=seat,
        word=word,
        max_chars=max_chars,
    )


def strip_wrapping(text: str) -> str:
    """Remove accidental markdown fences, quotes, or prefixes emitted by an LLM."""
    s = text.strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    s = s.splitlines()[0].strip() if s else ""
    s = re.sub(r"^(?:发言|回答|小满|玩家\d+号?)\s*[：:]\s*", "", s)
    s = s.strip("「」『』\"'“”")
    return s.strip()


def check_speech_violation(text: str, word: str | None, max_chars: int, is_eulogy: bool = False) -> str | None:
    """
    Mirrors `undercover.py::check_text` exactly for own-word leakage and length,
    plus meta-information checks.
    """
    if not text or not text.strip():
        return "空回复"
    if word:
        if word in text:
            return "说出了自己的词"
        bigrams = [word[i : i + 2] for i in range(len(word) - 1)]
        if any(g in text for g in bigrams):
            return "说出了自己词里连续的两个字"
        if all(ch in text for ch in word):
            return "把自己的词拆开说了"
    if not is_eulogy:
        for pat in META_FORBIDDEN_PATTERNS:
            if re.search(pat, text):
                return f"包含禁止元信息({pat})"
    if len(text) > max_chars:
        return f"超过 {max_chars} 字(当前 {len(text)} 字)"
    return None


def normalize_vote_output(raw_text: str, spec: TaskSpec) -> tuple[str | None, str | None]:
    """
    Validate and canonicalize vote output into exact `我投N号` or `我弃权`.
    Returns (canonical_ballot, error_reason).
    """
    cleaned = strip_wrapping(raw_text)
    if "弃权" in cleaned:
        if spec.allow_abstain:
            return "我弃权", None
        return None, "PK 禁止弃权"

    m = re.search(r"投\D{0,4}(\d+)", cleaned)
    if not m:
        nums = [int(x) for x in re.findall(r"\d+", cleaned)]
        valid_nums = [n for n in nums if n != spec.seat and (not spec.legal_targets or n in spec.legal_targets)]
        if len(set(valid_nums)) == 1:
            return f"我投{valid_nums[0]}号", None
        return None, f"无法解析合法票号: {cleaned}"

    target = int(m.group(1))
    if spec.seat is not None and target == spec.seat:
        return None, "不能投自己"
    if spec.legal_targets and target not in spec.legal_targets:
        return None, f"目标 {target} 号不在合法候选 {spec.legal_targets} 中"
    return f"我投{target}号", None


@dataclass
class AutoGenUndercoverPlayer:
    backend: AgentBackend
    system_prompt: str = XIAOMAN_SYSTEM_PROMPT
    max_retries: int = 2
    audit_log: list[dict[str, Any]] = field(default_factory=list)

    async def handle_message(self, session_key: str, prompt_text: str, params: dict[str, Any]) -> str:
        spec = parse_task_spec(prompt_text)

        if spec.kind == "vote_start":
            self.audit_log.append(
                {"session_key": session_key, "kind": "vote_start", "retries": 0, "output": VOTE_START_ECHO, "violation": None}
            )
            return VOTE_START_ECHO

        if spec.kind == "ready":
            reply = "小满已就位，随时可以开始。"
            self.audit_log.append(
                {"session_key": session_key, "kind": "ready", "retries": 0, "output": reply, "violation": None}
            )
            return reply

        if spec.kind in ("vote", "pk_vote"):
            return await self._handle_vote(session_key, prompt_text, spec)

        return await self._handle_speech_or_eulogy(session_key, prompt_text, spec)

    async def _handle_vote(self, session_key: str, prompt_text: str, spec: TaskSpec) -> str:
        current_prompt = prompt_text
        last_err: str | None = None
        for attempt in range(self.max_retries + 1):
            raw = await self.backend.generate(self.system_prompt, current_prompt)
            canonical, err = normalize_vote_output(raw, spec)
            if canonical is not None:
                self.audit_log.append(
                    {
                        "session_key": session_key,
                        "kind": spec.kind,
                        "retries": attempt,
                        "raw": raw,
                        "output": canonical,
                        "violation": None,
                    }
                )
                return canonical
            last_err = err
            legal_str = "、".join(f"{n}号" for n in spec.legal_targets)
            current_prompt = (
                f"{prompt_text}\n\n[格式纠正] 你刚才的输出「{raw}」不符合投票规则（原因：{err}）。"
                f"请严格只输出「我投N号」（合法候选：{legal_str}），不要写任何理由。"
            )

        # Deterministic safe fallback so referee phase machine never stalls
        fallback = f"我投{spec.legal_targets[0]}号" if spec.legal_targets else ("我弃权" if spec.allow_abstain else "我投1号")
        self.audit_log.append(
            {
                "session_key": session_key,
                "kind": spec.kind,
                "retries": self.max_retries,
                "output": fallback,
                "violation": f"fallback_after_retry({last_err})",
            }
        )
        return fallback

    async def _handle_speech_or_eulogy(self, session_key: str, prompt_text: str, spec: TaskSpec) -> str:
        is_eulogy = spec.kind == "eulogy"
        current_prompt = prompt_text
        last_err: str | None = None
        last_candidate = ""

        for attempt in range(self.max_retries + 1):
            raw = await self.backend.generate(self.system_prompt, current_prompt)
            candidate = strip_wrapping(raw)
            last_candidate = candidate
            err = check_speech_violation(candidate, spec.word, spec.max_chars, is_eulogy=is_eulogy)
            if err is None:
                self.audit_log.append(
                    {
                        "session_key": session_key,
                        "kind": spec.kind,
                        "retries": attempt,
                        "output": candidate,
                        "violation": None,
                    }
                )
                return candidate
            last_err = err
            current_prompt = (
                f"{prompt_text}\n\n[规则纠正] 你刚才的句子「{candidate}」违规（原因：{err}）。"
                f"请重写一句完全合规的话：不超过 {spec.max_chars} 字，绝不出现词语中的连续字或拆字，"
                "不加任何前缀、引号或解释。"
            )

        # Final deterministic safety trim/fallback so we never leak own word or exceed length
        safe = last_candidate
        if spec.word and check_speech_violation(safe, spec.word, spec.max_chars, is_eulogy=is_eulogy):
            safe = "平时生活里很常见，大家多半都遇到过。" if not is_eulogy else "大家回头多对比前两轮的描述细节吧。"
        safe = safe[: spec.max_chars]
        self.audit_log.append(
            {
                "session_key": session_key,
                "kind": spec.kind,
                "retries": self.max_retries,
                "output": safe,
                "violation": f"sanitized_after_retry({last_err})",
            }
        )
        return safe
