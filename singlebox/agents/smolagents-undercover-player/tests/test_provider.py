"""Exercise the real Smolagents/OpenAI-compatible wire path with a local HTTP transport."""

from __future__ import annotations

import json

import httpx
import pytest
from openai import OpenAI
from smolagents.models import OpenAIServerModel

from smolagents_player.brain import SmolagentsPlayer
from smolagents_player.config import Settings, load_settings


async def test_framework_generates_tool_call_and_retries_over_provider_wire(vote_task):
    requests = []

    def handle(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append(payload)
        tool = payload["tools"][0]["function"]
        assert tool["name"] == "final_answer"
        assert "answer" in tool["parameters"]["properties"]
        assert payload["thinking"] == {"type": "disabled"}
        assert payload["tool_choice"] == "auto"
        target = 2 if len(requests) == 1 else 3
        return httpx.Response(
            200,
            json={
                "id": f"completion-{len(requests)}",
                "object": "chat.completion",
                "created": 1,
                "model": "test-model",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": f"call-{len(requests)}",
                                    "type": "function",
                                    "function": {
                                        "name": tool["name"],
                                        "arguments": json.dumps({"answer": f"我投{target}号"}),
                                    },
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
            },
        )

    sync_client = httpx.Client(transport=httpx.MockTransport(handle))
    openai_client = OpenAI(api_key="test", base_url="https://test.invalid", http_client=sync_client)
    model = OpenAIServerModel(
        model_id="test-model",
        api_base="https://test.invalid",
        api_key="test",
        client=openai_client,
        tool_choice="auto",
        extra_body={"thinking": {"type": "disabled"}},
    )
    answer = await SmolagentsPlayer(model).answer(vote_task)
    assert answer.text == "我投3号" and answer.requests == 2
    assert answer.input_tokens == 10 and answer.output_tokens == 6
    assert "validate_vote" in str(requests[1]["messages"])
    assert any(
        "Do not vote for yourself" in str(message.get("content"))
        for message in requests[1]["messages"]
    )


def test_configuration_does_not_expose_keys():
    settings = Settings(
        base_url="https://test.invalid", api_key="sensitive-test-value", model="test"
    )
    assert "sensitive-test-value" not in repr(settings)
    with pytest.raises(ValueError):
        Settings(base_url="https://u:p@a.test", api_key="test", model="test")
    with pytest.raises(ValueError):
        Settings(base_url="https://a.test/path?x=1", api_key="test", model="test")


def test_load_settings_requires_explicit_credentials(monkeypatch):
    for key in (
        "PLAYER_MODEL_BASE_URL",
        "DEEPSEEK_API_KEY",
        "PLAYER_MODEL",
        "PLAYER_BCS_WS_URL",
        "PLAYER_BCS_API_URL",
        "PLAYER_NAME",
        "PLAYER_STATE_FILE",
        "PLAYER_TIMEOUT",
        "PLAYER_DISABLE_THINKING",
    ):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(ValueError, match="required environment variables"):
        load_settings()
