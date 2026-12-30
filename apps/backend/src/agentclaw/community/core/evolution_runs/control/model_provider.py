"""One host-owned AgentSwarm provider for evaluation and strategy inference."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from avernet_evolution.core.evolution_strategy.models import Completion, Message

from agentclaw.community.core.agentswarm.domain.models import (
    CompletionRequest,
    FinishReason,
    LlmCallKind,
    ModelId,
)
from agentclaw.community.plugin_api.agentswarm.llm import LLMProvider


@dataclass(frozen=True)
class RsiModels:
    provider: Callable[[], LLMProvider]
    configured: Callable[[], bool]
    judge_models: frozenset[str]
    strategy_model: str = ""
    judge_tokens: Mapping[str, int] = field(default_factory=dict)

    async def _invoke(self, request: CompletionRequest) -> str:
        if not self.configured():
            raise PermissionError("model provider unavailable")
        reply = await self.provider().complete(request)
        if (
            reply.model != request.model
            or reply.finish_reason != FinishReason.STOP
            or not isinstance(reply.text, str)
            or not reply.text.strip()
        ):
            raise ValueError("unverified model completion")
        return reply.text

    async def judge(self, model: str, system: str, prompt: str) -> str:
        if model not in self.judge_models:
            raise PermissionError("judge model unavailable")
        limit = self.judge_tokens.get(model, 1024)
        if type(limit) is not int or not 1 <= limit <= 32768:
            raise PermissionError("invalid judge token limit")
        return await self._invoke(
            CompletionRequest(
                kind=LlmCallKind.EVAL,
                model=ModelId(model),
                system_prompt=system,
                user_prompt=prompt,
                max_tokens=limit,
                require_verified_response=True,
            )
        )

    async def complete(
        self, *, messages: list, model: str | None = None, max_tokens: int = 4096
    ) -> Completion:
        if not self.strategy_model or (
            model is not None and model != self.strategy_model
        ):
            raise PermissionError("strategy model unavailable")
        if type(max_tokens) is not int or not 1 <= max_tokens <= 8192:
            raise ValueError("invalid token limit")
        if not isinstance(messages, list) or not 1 <= len(messages) <= 64:
            raise ValueError("invalid messages")
        turns = []
        for message in messages:
            if isinstance(message, Message):
                message = {"role": message.role, "content": message.content}
            if (
                not isinstance(message, dict)
                or set(message) != {"role", "content"}
                or not isinstance(message["content"], str)
                or not message["content"].strip()
            ):
                raise ValueError("invalid message")
            turns.append((message["role"], message["content"]))
        system = turns.pop(0)[1] if turns[0][0] == "system" else ""
        if (
            not turns
            or turns[-1][0] != "user"
            or any(role not in ("user", "assistant") for role, _ in turns)
        ):
            raise ValueError("invalid conversation roles")
        text = await self._invoke(
            CompletionRequest(
                kind=LlmCallKind.SUBAGENT,
                model=ModelId(self.strategy_model),
                system_prompt=system,
                history=tuple(turns[:-1]),
                user_prompt=turns[-1][1],
                max_tokens=max_tokens,
                require_verified_response=True,
            )
        )
        # AgentSwarm reports token usage but has no currency conversion table.
        return Completion(text=text, model=self.strategy_model, cost_usd=0.0)
