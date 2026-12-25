"""Composition-root configuration. Only this module reads process environment."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


def normalize_litellm_model(model: str) -> str:
    """Ensure OpenAI-compatible model IDs carry the ``openai/`` prefix for LiteLLM."""
    cleaned = model.strip()
    if not cleaned:
        raise ValueError("Model name must not be empty")
    if "/" in cleaned:
        return cleaned
    return f"openai/{cleaned}"


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_url: str
    api_key: SecretStr
    model: str = Field(min_length=1)
    bcs_ws_url: str = "ws://127.0.0.1:21000/ws/bot"
    bcs_api_url: str = "http://127.0.0.1:21000"
    disable_thinking: bool = True
    name: str = "Google ADK 玩家"
    state_file: Path = Path(".state/identity.json")
    timeout: float = Field(default=60, gt=0, le=120)

    @field_validator("base_url", "bcs_api_url", "bcs_ws_url")
    @classmethod
    def valid_endpoint(cls, value: str) -> str:
        url = urlsplit(value)
        if url.scheme not in {"http", "https", "ws", "wss"} or not url.hostname:
            raise ValueError("A complete HTTP(S) or WS(S) endpoint is required")
        if url.username or url.password or url.query or url.fragment:
            raise ValueError("Endpoint must not contain credentials, query or fragment")
        return value.rstrip("/")

    @field_validator("model")
    @classmethod
    def valid_model(cls, value: str) -> str:
        return normalize_litellm_model(value)


def load_settings() -> Settings:
    base_url = os.environ.get("ADK_MODEL_BASE_URL") or os.environ.get("PLAYER_MODEL_BASE_URL")
    model = os.environ.get("ADK_MODEL") or os.environ.get("PLAYER_MODEL")
    api_key = (
        os.environ.get("ADK_API_KEY")
        or os.environ.get("DEEPSEEK_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
    )
    missing = []
    if not base_url:
        missing.append("ADK_MODEL_BASE_URL")
    if not api_key:
        missing.append("ADK_API_KEY (or DEEPSEEK_API_KEY / OPENAI_API_KEY)")
    if not model:
        missing.append("ADK_MODEL")
    if missing:
        raise ValueError("Set required environment variables: " + ", ".join(missing))
    values: dict[str, str] = {
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
    }
    for field, key in {
        "bcs_ws_url": "PLAYER_BCS_WS_URL",
        "bcs_api_url": "PLAYER_BCS_API_URL",
        "name": "PLAYER_NAME",
        "state_file": "PLAYER_STATE_FILE",
        "timeout": "PLAYER_TIMEOUT",
        "disable_thinking": "ADK_DISABLE_THINKING",
    }.items():
        if key in os.environ:
            values[field] = os.environ[key]
    if "ADK_DISABLE_THINKING" not in os.environ and "PLAYER_DISABLE_THINKING" in os.environ:
        values["disable_thinking"] = os.environ["PLAYER_DISABLE_THINKING"]
    return Settings(**values)
