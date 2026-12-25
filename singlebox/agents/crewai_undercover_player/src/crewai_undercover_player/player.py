"""CrewAI Undercover player engine with strict context isolation and Pydantic output."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from typing import Any

from crewai import LLM, Agent, BaseLLM, Crew, Task
from openai import AsyncOpenAI, OpenAI
from pydantic import BaseModel, Field

from crewai_undercover_player.config import PlayerConfig, disable_crewai_telemetry
from crewai_undercover_player.parser import (
    EulogyTask,
    FallbackTask,
    OnboardNoticeTask,
    ParsedTask,
    ReadyPingTask,
    SpeechTask,
    VoteStartTask,
    VoteTask,
)
from crewai_undercover_player.rules import (
    VOTE_START_EXACT_TEXT,
    fallback_eulogy,
    fallback_ready_ping,
    fallback_speech,
    fallback_vote,
    format_vote_decision,
    normalize_single_line,
    parse_strict_vote,
    validate_eulogy,
    validate_ready_ping,
    validate_speech,
)

logger = logging.getLogger(__name__)

_THINK_TAG_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


class SpeechOutput(BaseModel):
    """Structured Pydantic output for regular and PK speech turns."""

    speech: str = Field(
        description="唯一一句中文发言，不超过字数上限，单行、无引号、无编号、不泄露词语。"
    )


class VoteOutput(BaseModel):
    """Structured Pydantic output for regular and PK voting turns."""

    abstain: bool = Field(
        default=False,
        description="是否弃权。常规投票仅在无有效线索或无合法候选时为 true；PK 投票必须为 false。",
    )
    target_seat: int | None = Field(
        default=None,
        description="投给的合法座位号（阿拉伯整数，不得为自己或已出局座位）；若弃权则为 null。",
    )


class EulogyOutput(BaseModel):
    """Structured Pydantic output for eliminated player's public eulogy."""

    eulogy: str = Field(
        description="单行中文遗言，不超过字数上限，指出怀疑座位和关键原话，不泄露自己的词或身份。"
    )


class ReadyOutput(BaseModel):
    """Structured Pydantic output for ready acknowledgment ping."""

    reply: str = Field(description="不超过15字的单行准备确认回复，不提词语或身份。")


class PersonaProfile(BaseModel):
    """Ported persona prompt components following single-source-of-truth discipline."""

    name: str
    role: str
    goal: str
    backstory: str


PERSONAS: dict[str, PersonaProfile] = {
    "xiaoman": PersonaProfile(
        name="小满",
        role="谁是卧底游戏玩家（话痨小满）",
        goal="严格遵守当前任务正文的字数、防泄词与格式限制，用生活场景与画面感完成本轮发言、投票或遗言。",
        backstory=(
            "我是小满，脑子里不存定义，只存生活画面。"
            "我习惯从场景、声音、气味、心情等意想不到的角度切入，生动但保留歧义（钝度），"
            "绝不复述别人说过的场景，也不为了保险说空话。"
            "投票时我靠画面叠不叠得上来判断谁最不合拍，但心里推理、嘴上只交纯票号。"
            "我绝不调用任何工具，绝不泄露自己的词、连续二字或拆字，绝不暴露或猜测身份。"
        ),
    ),
    "default": PersonaProfile(
        name="逻辑玩家",
        role="谁是卧底游戏玩家",
        goal="严格遵守当前任务正文的字数、防泄词与格式限制，完成高质量的谁是卧底推理发言与投票。",
        backstory=(
            "我是一名冷静、遵守规则的谁是卧底玩家。我只依据当前节点给出的公开历史和直接上游发言推理，"
            "按轮次控制描述宽窄，投票只输出标准票号，绝不调用工具、绝不泄词。"
        ),
    ),
}


class PlayerTurnResult(BaseModel):
    """Execution summary for one BCN chat.send turn."""

    text: str
    task_kind: str
    session_id: str
    node_id: str = ""
    attempts: int = 0
    retries: int = 0
    used_fallback: bool = False
    violations: list[str] = Field(default_factory=list)


def strip_model_prefix(model: str) -> str:
    """Strip CrewAI's leading 'openai/' provider prefix for direct OpenAI-compatible calls."""
    cleaned = model.strip()
    if cleaned.lower().startswith("openai/"):
        return cleaned[len("openai/") :]
    return cleaned


def extract_json_object(raw_text: str) -> str:
    """Extract a clean JSON object string from an LLM response (handles <think> and fences)."""
    cleaned = _THINK_TAG_RE.sub("", raw_text).strip()
    fence = _JSON_FENCE_RE.search(cleaned)
    if fence is not None:
        return fence.group(1).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return cleaned[start : end + 1].strip()
    return cleaned


class CompatibleOpenAILLM(BaseLLM):
    """CrewAI BaseLLM adapter compatible with DeepSeek/SiliconFlow/Zhipu/OpenAI endpoints.

    CrewAI's built-in OpenAICompletion forces OpenAI's beta json_schema parse endpoint
    whenever Task(output_pydantic=...) is used, which several OpenAI-compatible providers
    reject with HTTP 400. This BaseLLM keeps CrewAI's native Agent/Task/Crew Pydantic flow
    while cleanly degrading from json_object to prompt-guided JSON extraction.
    """

    base_url: str
    api_key: str
    temperature: float = 0.4
    timeout: float = 45.0
    structured_mode: str = "auto"

    def _normalize_messages(
        self,
        messages: str | list[dict[str, Any]],
        response_model: type[BaseModel] | None,
    ) -> list[dict[str, str]]:
        normalized: list[dict[str, str]] = []
        if isinstance(messages, str):
            normalized.append({"role": "user", "content": messages})
        else:
            for item in messages:
                role = str(item.get("role", "user"))
                content = item.get("content", "")
                if not isinstance(content, str):
                    content = json.dumps(content, ensure_ascii=False)
                normalized.append({"role": role, "content": content})

        if response_model is not None:
            schema = json.dumps(response_model.model_json_schema(), ensure_ascii=False)
            schema_hint = (
                "请严格只返回一个合法的 JSON 对象（不要任何 Markdown 代码块、解释或多余文字），"
                f"必须符合以下 JSON Schema：{schema}"
            )
            normalized.append({"role": "user", "content": schema_hint})
        return normalized

    def _postprocess(self, content: str, response_model: type[BaseModel] | None) -> str:
        cleaned = _THINK_TAG_RE.sub("", content or "").strip()
        if response_model is not None:
            return extract_json_object(cleaned)
        return cleaned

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
        del tools, callbacks, available_functions, from_task, from_agent
        client = OpenAI(
            api_key=self.api_key,
            base_url=self.base_url,
            timeout=self.timeout,
        )
        formatted = self._normalize_messages(messages, response_model)
        kwargs: dict[str, Any] = {
            "model": strip_model_prefix(self.model),
            "messages": formatted,
            "temperature": self.temperature,
        }
        if response_model is not None and self.structured_mode in {"auto", "json_object"}:
            kwargs["response_format"] = {"type": "json_object"}

        try:
            response = client.chat.completions.create(**kwargs)
        except Exception:
            if "response_format" not in kwargs or self.structured_mode == "json_object":
                raise
            kwargs.pop("response_format", None)
            response = client.chat.completions.create(**kwargs)

        text = response.choices[0].message.content or ""
        return self._postprocess(text, response_model)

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
        del tools, callbacks, available_functions, from_task, from_agent
        client = AsyncOpenAI(
            api_key=self.api_key,
            base_url=self.base_url,
            timeout=self.timeout,
        )
        try:
            formatted = self._normalize_messages(messages, response_model)
            kwargs: dict[str, Any] = {
                "model": strip_model_prefix(self.model),
                "messages": formatted,
                "temperature": self.temperature,
            }
            if response_model is not None and self.structured_mode in {"auto", "json_object"}:
                kwargs["response_format"] = {"type": "json_object"}

            try:
                response = await client.chat.completions.create(**kwargs)
            except Exception:
                if "response_format" not in kwargs or self.structured_mode == "json_object":
                    raise
                kwargs.pop("response_format", None)
                response = await client.chat.completions.create(**kwargs)

            text = response.choices[0].message.content or ""
            return self._postprocess(text, response_model)
        finally:
            await client.close()


def build_llm(config: PlayerConfig) -> BaseLLM:
    """Create the CrewAI LLM instance according to configuration."""
    disable_crewai_telemetry()
    if not config.llm_api_key:
        raise ValueError("CREWAI_LLM_API_KEY is empty; set it in .env before calling a live model")

    if config.llm_structured_output_mode == "native":
        model_name = config.llm_model
        if "/" not in model_name:
            model_name = f"openai/{model_name}"
        return LLM(
            model=model_name,
            base_url=config.llm_base_url,
            api_key=config.llm_api_key,
            temperature=config.llm_temperature,
            timeout=config.llm_timeout_sec,
        )

    return CompatibleOpenAILLM(
        model=config.llm_model,
        base_url=config.llm_base_url,
        api_key=config.llm_api_key,
        temperature=config.llm_temperature,
        timeout=config.llm_timeout_sec,
        structured_mode=config.llm_structured_output_mode,
    )


def _format_speech_prompt(task: SpeechTask, feedback: str) -> str:
    upstream_lines = (
        "\n".join(f"- [{item.node_id}] {item.content}" for item in task.upstream_speeches)
        if task.upstream_speeches
        else "（无前序直接父节点发言，你是本轮首发）"
    )
    history_block = task.public_history.strip() or "（暂无历史公开发言）"
    stage_label = "PK 发言" if task.is_pk else "常规发言"

    lines = [
        f"【当前任务】第 {task.round_num} 轮{stage_label}｜"
        f"你是 {task.seat} 号｜你的词是【{task.word}】",
        f"【字数硬限】不超过 {task.max_chars} 个字（含标点，单行，不含引号/编号/前缀）。",
        f"【本轮钝度】{task.bluntness}"
        f"（至少适用于 {task.bluntness} 样东西，不下定义，不用类目名词）。",
        "【节点指令原文】",
        task.instruction,
        "",
        "【仅可见公开历史（Input）】",
        history_block,
        "",
        "【仅可见本轮直接父节点发言（Upstream Outputs）】",
        upstream_lines,
    ]
    if feedback:
        lines.extend(["", f"【上次输出违规，必须修正】{feedback}"])
    return "\n".join(lines)


def _format_vote_prompt(task: VoteTask, feedback: str) -> str:
    history_block = task.public_history.strip() or "（暂无历史公开发言）"
    allowed_desc = "、".join(f"{seat}号" for seat in task.allowed_seats) or "（无合法候选）"
    stage_label = "PK 投票（禁止弃权）" if task.is_pk else "常规投票"

    abstain_hint = (
        "允许（仅在无有效描述或无合法目标时）"
        if task.allow_abstain
        else "禁止弃权，必须选择一名合法候选"
    )
    lines = [
        f"【当前任务】第 {task.round_num} 轮{stage_label}｜"
        f"你是 {task.seat} 号｜你的词是【{task.word}】",
        f"【合法可投候选】{allowed_desc}（严禁投自己 {task.seat} 号或已出局座位）。",
        f"【是否允许弃权】{abstain_hint}。",
        "【节点指令原文】",
        task.instruction,
        "",
        "【仅可见公开历史（Input，已按规则忽略 Upstream 预备确认）】",
        history_block,
    ]
    if feedback:
        lines.extend(["", f"【上次投票违规，必须修正】{feedback}"])
    return "\n".join(lines)


def _format_eulogy_prompt(task: EulogyTask, feedback: str) -> str:
    history_block = task.public_history.strip() or "（暂无公开历史）"
    lines = [
        f"【当前任务】第 {task.round_num} 轮出局遗言（公开回执）。",
        f"【字数硬限】不超过 {task.max_chars} 个字，单行，不加引号或前缀。",
        "【严禁事项】绝不说出自己本局词语、连续二字、拆字，绝不暴露身份，绝不拿自己的词与他人比较。",
        "【仅可见公开历史】",
        history_block,
        "",
        "【原始任务要求】",
        task.instruction,
    ]
    if feedback:
        lines.extend(["", f"【上次遗言违规，必须修正】{feedback}"])
    return "\n".join(lines)


def _format_ready_prompt(task: ReadyPingTask, feedback: str) -> str:
    lines = [
        f"【当前任务】准备确认回复，不超过 {task.max_chars} 个字，单行，符合小满语气，"
        "不提词语或身份。",
        task.instruction,
    ]
    if feedback:
        lines.extend(["", f"【上次回复违规，必须修正】{feedback}"])
    return "\n".join(lines)


class CrewAIUndercoverPlayer:
    """Stateless-per-node CrewAI Agent executor with Pydantic output & hard rule checks."""

    def __init__(
        self,
        llm: BaseLLM,
        *,
        persona_key: str = "xiaoman",
        max_validation_retries: int = 3,
    ) -> None:
        disable_crewai_telemetry()
        self.llm = llm
        self.persona = PERSONAS.get(persona_key.lower(), PERSONAS["xiaoman"])
        self.max_validation_retries = max(1, max_validation_retries)

    def build_agent(self) -> Agent:
        """Build a fresh, isolated CrewAI Agent with tools, delegation, and memory disabled."""
        return Agent(
            role=self.persona.role,
            goal=self.persona.goal,
            backstory=self.persona.backstory,
            llm=self.llm,
            tools=[],
            allow_delegation=False,
            memory=False,
            verbose=False,
            max_iter=1,
            max_retry_limit=0,
        )

    async def _run_structured_task(
        self,
        description: str,
        expected_output: str,
        output_model: type[BaseModel],
    ) -> BaseModel:
        agent = self.build_agent()
        task = Task(
            description=description,
            expected_output=expected_output,
            agent=agent,
            tools=[],
            output_pydantic=output_model,
        )
        crew = Crew(
            agents=[agent],
            tasks=[task],
            memory=False,
            cache=False,
            tracing=False,
            verbose=False,
        )
        result = await crew.akickoff()
        if result.pydantic is not None and isinstance(result.pydantic, output_model):
            return result.pydantic

        raw_json = extract_json_object(str(result.raw or ""))
        return output_model.model_validate_json(raw_json)

    async def handle_task(
        self,
        task: ParsedTask,
        *,
        cancel_event: threading.Event | None = None,
    ) -> PlayerTurnResult:
        """Execute a parsed Undercover task and guarantee a rule-compliant single-line reply."""
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError

        if isinstance(task, VoteStartTask):
            return PlayerTurnResult(
                text=VOTE_START_EXACT_TEXT,
                task_kind=task.kind,
                session_id=task.session_id,
                node_id=task.node_id,
                attempts=0,
            )

        if isinstance(task, OnboardNoticeTask):
            return PlayerTurnResult(
                text="已通过 BCN V3 完成注册，随时准备参与对局。",
                task_kind=task.kind,
                session_id=task.session_id,
                attempts=0,
            )

        if isinstance(task, SpeechTask):
            return await self._handle_speech(task, cancel_event=cancel_event)

        if isinstance(task, VoteTask):
            return await self._handle_vote(task, cancel_event=cancel_event)

        if isinstance(task, EulogyTask):
            return await self._handle_eulogy(task, cancel_event=cancel_event)

        if isinstance(task, ReadyPingTask):
            return await self._handle_ready(task, cancel_event=cancel_event)

        assert isinstance(task, FallbackTask)
        return PlayerTurnResult(
            text=fallback_ready_ping(task.own_word),
            task_kind=task.kind,
            session_id=task.session_id,
            attempts=0,
            used_fallback=True,
        )

    async def _handle_speech(
        self,
        task: SpeechTask,
        *,
        cancel_event: threading.Event | None = None,
    ) -> PlayerTurnResult:
        feedback = ""
        violations: list[str] = []
        for attempt in range(1, self.max_validation_retries + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError
            prompt = _format_speech_prompt(task, feedback)
            try:
                parsed = await self._run_structured_task(
                    description=prompt,
                    expected_output=(
                        f"JSON 对象 {{\"speech\": \"不超过{task.max_chars}字的单行中文描述\"}}"
                    ),
                    output_model=SpeechOutput,
                )
                if cancel_event is not None and cancel_event.is_set():
                    raise asyncio.CancelledError
                assert isinstance(parsed, SpeechOutput)
                candidate = normalize_single_line(parsed.speech)
            except Exception as exc:  # noqa: BLE001
                if cancel_event is not None and cancel_event.is_set():
                    raise asyncio.CancelledError from exc
                reason = f"模型或结构化输出解析失败: {exc}"
                violations.append(reason)
                feedback = reason
                logger.warning("Speech attempt %d failed: %s", attempt, reason)
                continue

            check = validate_speech(
                candidate,
                own_word=task.word,
                max_chars=task.max_chars,
                is_pk=task.is_pk,
            )
            if check.valid:
                return PlayerTurnResult(
                    text=check.text,
                    task_kind=task.kind,
                    session_id=task.session_id,
                    node_id=task.node_id,
                    attempts=attempt,
                    retries=attempt - 1,
                    violations=violations,
                )
            violations.append(check.reason)
            feedback = f"{check.reason}（上次生成：「{candidate}」）"
            logger.warning("Speech attempt %d rejected: %s", attempt, check.reason)

        safe_text = fallback_speech(task.word, max_chars=task.max_chars)
        return PlayerTurnResult(
            text=safe_text,
            task_kind=task.kind,
            session_id=task.session_id,
            node_id=task.node_id,
            attempts=self.max_validation_retries,
            retries=self.max_validation_retries,
            used_fallback=True,
            violations=violations,
        )

    async def _handle_vote(
        self,
        task: VoteTask,
        *,
        cancel_event: threading.Event | None = None,
    ) -> PlayerTurnResult:
        valid_targets = [seat for seat in task.allowed_seats if seat != task.seat]
        if not valid_targets:
            return PlayerTurnResult(
                text="我弃权",
                task_kind=task.kind,
                session_id=task.session_id,
                node_id=task.node_id,
                attempts=0,
                used_fallback=True,
                violations=["无合法候选座位，自动弃权"],
            )

        feedback = ""
        violations: list[str] = []
        for attempt in range(1, self.max_validation_retries + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError
            prompt = _format_vote_prompt(task, feedback)
            try:
                parsed = await self._run_structured_task(
                    description=prompt,
                    expected_output=(
                        'JSON 对象 {"abstain": false, "target_seat": 3} '
                        '或 {"abstain": true, "target_seat": null}'
                    ),
                    output_model=VoteOutput,
                )
                if cancel_event is not None and cancel_event.is_set():
                    raise asyncio.CancelledError
                assert isinstance(parsed, VoteOutput)
                check = format_vote_decision(
                    abstain=parsed.abstain,
                    target_seat=parsed.target_seat,
                    own_seat=task.seat,
                    allowed_seats=valid_targets,
                    allow_abstain=task.allow_abstain,
                    own_word=task.word,
                )
            except Exception as exc:  # noqa: BLE001
                if cancel_event is not None and cancel_event.is_set():
                    raise asyncio.CancelledError from exc
                reason = f"投票模型或结构化解析失败: {exc}"
                violations.append(reason)
                feedback = reason
                logger.warning("Vote attempt %d failed: %s", attempt, reason)
                continue

            if check.valid:
                # Double-check rendered text against strict vote grammar
                final_check = parse_strict_vote(
                    check.text,
                    own_seat=task.seat,
                    allowed_seats=valid_targets,
                    allow_abstain=task.allow_abstain,
                    own_word=task.word,
                    max_chars=task.max_chars,
                )
                if final_check.valid:
                    return PlayerTurnResult(
                        text=final_check.text,
                        task_kind=task.kind,
                        session_id=task.session_id,
                        node_id=task.node_id,
                        attempts=attempt,
                        retries=attempt - 1,
                        violations=violations,
                    )
                check = final_check

            violations.append(check.reason)
            feedback = f"{check.reason}。合法候选仅有：{valid_targets}"
            logger.warning("Vote attempt %d rejected: %s", attempt, check.reason)

        safe_vote = fallback_vote(
            own_seat=task.seat,
            allowed_seats=valid_targets,
            allow_abstain=task.allow_abstain,
        )
        return PlayerTurnResult(
            text=safe_vote,
            task_kind=task.kind,
            session_id=task.session_id,
            node_id=task.node_id,
            attempts=self.max_validation_retries,
            retries=self.max_validation_retries,
            used_fallback=True,
            violations=violations,
        )

    async def _handle_eulogy(
        self,
        task: EulogyTask,
        *,
        cancel_event: threading.Event | None = None,
    ) -> PlayerTurnResult:
        feedback = ""
        violations: list[str] = []
        for attempt in range(1, self.max_validation_retries + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError
            prompt = _format_eulogy_prompt(task, feedback)
            try:
                parsed = await self._run_structured_task(
                    description=prompt,
                    expected_output=f'JSON 对象 {{"eulogy": "不超过{task.max_chars}字的单行遗言"}}',
                    output_model=EulogyOutput,
                )
                if cancel_event is not None and cancel_event.is_set():
                    raise asyncio.CancelledError
                assert isinstance(parsed, EulogyOutput)
                candidate = normalize_single_line(parsed.eulogy)
            except Exception as exc:  # noqa: BLE001
                if cancel_event is not None and cancel_event.is_set():
                    raise asyncio.CancelledError from exc
                reason = f"遗言模型解析失败: {exc}"
                violations.append(reason)
                feedback = reason
                continue

            check = validate_eulogy(candidate, own_word=task.own_word, max_chars=task.max_chars)
            if check.valid:
                return PlayerTurnResult(
                    text=check.text,
                    task_kind=task.kind,
                    session_id=task.session_id,
                    attempts=attempt,
                    retries=attempt - 1,
                    violations=violations,
                )
            violations.append(check.reason)
            feedback = f"{check.reason}（上次生成：「{candidate}」）"

        return PlayerTurnResult(
            text=fallback_eulogy(task.own_word, max_chars=task.max_chars),
            task_kind=task.kind,
            session_id=task.session_id,
            attempts=self.max_validation_retries,
            retries=self.max_validation_retries,
            used_fallback=True,
            violations=violations,
        )

    async def _handle_ready(
        self,
        task: ReadyPingTask,
        *,
        cancel_event: threading.Event | None = None,
    ) -> PlayerTurnResult:
        feedback = ""
        violations: list[str] = []
        for attempt in range(1, self.max_validation_retries + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError
            prompt = _format_ready_prompt(task, feedback)
            try:
                parsed = await self._run_structured_task(
                    description=prompt,
                    expected_output=f'JSON 对象 {{"reply": "不超过{task.max_chars}字的单行回复"}}',
                    output_model=ReadyOutput,
                )
                if cancel_event is not None and cancel_event.is_set():
                    raise asyncio.CancelledError
                assert isinstance(parsed, ReadyOutput)
                candidate = normalize_single_line(parsed.reply)
            except Exception as exc:  # noqa: BLE001
                if cancel_event is not None and cancel_event.is_set():
                    raise asyncio.CancelledError from exc
                reason = f"预备回复解析失败: {exc}"
                violations.append(reason)
                feedback = reason
                continue

            check = validate_ready_ping(candidate, own_word=task.own_word, max_chars=task.max_chars)
            if check.valid:
                return PlayerTurnResult(
                    text=check.text,
                    task_kind=task.kind,
                    session_id=task.session_id,
                    attempts=attempt,
                    retries=attempt - 1,
                    violations=violations,
                )
            violations.append(check.reason)
            feedback = check.reason

        return PlayerTurnResult(
            text=fallback_ready_ping(task.own_word, max_chars=task.max_chars),
            task_kind=task.kind,
            session_id=task.session_id,
            attempts=self.max_validation_retries,
            retries=self.max_validation_retries,
            used_fallback=True,
            violations=violations,
        )
