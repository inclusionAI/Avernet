"""Configuration loading and validation for the CrewAI Undercover player."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from dotenv import dotenv_values
from pydantic import BaseModel, Field, field_validator


class PlayerConfig(BaseModel):
    """Runtime configuration for BCN V3 transport and CrewAI execution."""

    bcs_ws_url: str = Field(default="ws://127.0.0.1:21000/ws/bot")
    bcs_api_url: str = Field(default="http://127.0.0.1:21000")
    player_name: str = Field(default="CrewAI玩家小满")
    player_persona: str = Field(default="xiaoman")
    client_kind: str = Field(default="crewai")
    state_file: Path = Field(default=Path(".state/identity.json"))

    llm_model: str = Field(default="openai/deepseek-chat")
    llm_base_url: str = Field(default="https://api.deepseek.com/v1")
    llm_api_key: str = Field(default="")
    llm_temperature: float = Field(default=0.4, ge=0.0, le=2.0)
    llm_timeout_sec: float = Field(default=45.0, gt=0.0)
    llm_structured_output_mode: str = Field(default="auto")

    heartbeat_interval_sec: float = Field(default=60.0, gt=0.0)
    reconnect_initial_sec: float = Field(default=1.0, gt=0.0)
    reconnect_max_sec: float = Field(default=30.0, gt=0.0)
    max_validation_retries: int = Field(default=3, ge=1, le=8)
    transcript_path: Path | None = Field(default=Path("artifacts/player-transcript.jsonl"))
    auto_onboard: bool = Field(default=True)
    auto_public_visibility: bool = Field(default=True)

    @field_validator("bcs_ws_url")
    @classmethod
    def _validate_ws_url(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped.startswith(("ws://", "wss://")):
            raise ValueError("BCS_WS_URL must start with ws:// or wss://")
        return stripped

    @field_validator("bcs_api_url")
    @classmethod
    def _validate_api_url(cls, value: str) -> str:
        stripped = value.strip().rstrip("/")
        if not stripped.startswith(("http://", "https://")):
            raise ValueError("BCS_API_URL must start with http:// or https://")
        return stripped

    @field_validator("player_name", "client_kind", "llm_model")
    @classmethod
    def _validate_non_empty(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("configuration value must not be empty")
        return stripped


def disable_crewai_telemetry() -> None:
    """Ensure CrewAI/OpenTelemetry outbound telemetry stays disabled by default."""
    os.environ.setdefault("CREWAI_TELEMETRY_OPT_OUT", "true")
    os.environ.setdefault("OTEL_SDK_DISABLED", "true")


def _parse_bool(raw: str, default: bool) -> bool:
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return default


def load_config(
    env_file: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> PlayerConfig:
    """Load validated player configuration from an optional .env file and environment mapping."""
    disable_crewai_telemetry()

    merged: dict[str, str] = {}
    if env_file is not None and env_file.exists():
        for key, value in dotenv_values(env_file).items():
            if value is not None:
                merged[key] = value

    source = os.environ if env is None else env
    for key, value in source.items():
        merged[key] = value

    def get_str(key: str, default: str) -> str:
        raw = merged.get(key)
        return default if raw is None or not raw.strip() else raw.strip()

    transcript_raw = merged.get("PLAYER_TRANSCRIPT_PATH")
    transcript_path: Path | None
    if transcript_raw is None:
        transcript_path = Path("artifacts/player-transcript.jsonl")
    elif not transcript_raw.strip():
        transcript_path = None
    else:
        transcript_path = Path(transcript_raw.strip())

    return PlayerConfig(
        bcs_ws_url=get_str("BCS_WS_URL", "ws://127.0.0.1:21000/ws/bot"),
        bcs_api_url=get_str("BCS_API_URL", "http://127.0.0.1:21000"),
        player_name=get_str("PLAYER_NAME", "CrewAI玩家小满"),
        player_persona=get_str("PLAYER_PERSONA", "xiaoman"),
        client_kind=get_str("PLAYER_CLIENT_KIND", "crewai"),
        state_file=Path(get_str("PLAYER_STATE_FILE", ".state/identity.json")),
        llm_model=get_str("CREWAI_LLM_MODEL", "openai/deepseek-chat"),
        llm_base_url=get_str("CREWAI_LLM_BASE_URL", "https://api.deepseek.com/v1"),
        llm_api_key=merged.get("CREWAI_LLM_API_KEY", "").strip(),
        llm_temperature=float(get_str("CREWAI_LLM_TEMPERATURE", "0.4")),
        llm_timeout_sec=float(get_str("CREWAI_LLM_TIMEOUT_SEC", "45")),
        llm_structured_output_mode=get_str("CREWAI_STRUCTURED_OUTPUT_MODE", "auto").lower(),
        heartbeat_interval_sec=float(get_str("PLAYER_HEARTBEAT_INTERVAL_SEC", "60")),
        reconnect_initial_sec=float(get_str("PLAYER_RECONNECT_INITIAL_SEC", "1")),
        reconnect_max_sec=float(get_str("PLAYER_RECONNECT_MAX_SEC", "30")),
        max_validation_retries=int(get_str("PLAYER_MAX_VALIDATION_RETRIES", "3")),
        transcript_path=transcript_path,
        auto_onboard=_parse_bool(merged.get("PLAYER_AUTO_ONBOARD", "true"), True),
        auto_public_visibility=_parse_bool(
            merged.get("PLAYER_AUTO_PUBLIC_VISIBILITY", "true"), True
        ),
    )
