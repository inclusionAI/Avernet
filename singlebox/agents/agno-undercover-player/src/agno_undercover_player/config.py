"""Composition-root configuration. Only this module reads process environment."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    google_api_key: SecretStr
    model: str | None = Field(default=None, min_length=1)
    bcs_ws_url: str = "ws://127.0.0.1:21000/ws/bot"
    bcs_api_url: str = "http://127.0.0.1:21000"
    name: str = "Agno 玩家"
    state_file: Path = Path(".state/identity.json")
    timeout: float = Field(default=60, gt=0, le=120)

    @field_validator("bcs_api_url", "bcs_ws_url")
    @classmethod
    def valid_endpoint(cls, value: str) -> str:
        url = urlsplit(value)
        if url.scheme not in {"http", "https", "ws", "wss"} or not url.hostname:
            raise ValueError("A complete HTTP(S) or WS(S) endpoint is required")
        if url.username or url.password or url.query or url.fragment:
            raise ValueError("Endpoint must not contain credentials, query or fragment")
        return value.rstrip("/")


def load_settings() -> Settings:
    if not os.environ.get("GOOGLE_API_KEY"):
        raise ValueError("Set required environment variables: GOOGLE_API_KEY")
    values: dict[str, object] = {"google_api_key": os.environ["GOOGLE_API_KEY"]}
    for field, key in {
        "model": "PLAYER_MODEL",
        "bcs_ws_url": "PLAYER_BCS_WS_URL",
        "bcs_api_url": "PLAYER_BCS_API_URL",
        "name": "PLAYER_NAME",
        "state_file": "PLAYER_STATE_FILE",
        "timeout": "PLAYER_TIMEOUT",
    }.items():
        if key in os.environ:
            values[field] = os.environ[key]
    return Settings(**values)
