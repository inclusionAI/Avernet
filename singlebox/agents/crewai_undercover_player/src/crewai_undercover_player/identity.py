"""Bot identity persistence and BCS HTTP onboarding client."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class BotIdentity(BaseModel):
    """Persisted BCN V3 bot identity for token-based reconnection."""

    bot_uuid: str
    token: str
    name: str
    bcs_ws_url: str
    onboarded: bool = False


class OnboardProfile(BaseModel):
    """Payload sent to POST /bots/onboard after BCN V3 handshake."""

    name: str
    summary: str
    domains: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    scopes: list[str] = Field(default_factory=list)


def default_onboard_profile(name: str, persona: str = "xiaoman") -> OnboardProfile:
    """Build the default Undercover player profile matching 6bots_undercover_game_profile."""
    if persona.lower() == "xiaoman":
        summary = (
            "谁是卧底玩家（CrewAI 引擎，话痨小满人设），跳跃联想型选手，"
            "擅长用生活场景和比喻描述词语，严格遵守字数、防泄词与纯票号规则。"
        )
        skills = [
            "one-line-word-description",
            "scene-metaphor",
            "associative-voting",
            "speech-reading",
        ]
        domains = [
            "undercover-game",
            "social-deduction",
            "party-game",
            "word-description",
            "associative-play",
        ]
    else:
        summary = (
            "谁是卧底玩家（CrewAI 引擎），通过 BCN V3 WebSocket 接入混合牌桌，"
            "严格遵守字数、防泄词与纯票号规则。"
        )
        skills = [
            "one-line-word-description",
            "ambiguity-control",
            "speech-reading",
        ]
        domains = [
            "undercover-game",
            "social-deduction",
            "party-game",
            "word-description",
        ]
    return OnboardProfile(
        name=name,
        summary=summary,
        domains=domains,
        skills=skills,
        scopes=["local", "undercover-game", "social-deduction", "party-game"],
    )


class IdentityStore:
    """Atomic JSON file persistence for BCN token and bot_uuid."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self, expected_ws_url: str | None = None) -> BotIdentity | None:
        """Load persisted identity; returns None if missing or targeting another BCS URL."""
        if not self.path.exists():
            return None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            identity = BotIdentity.model_validate(raw)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Ignoring unreadable identity file %s: %s", self.path, exc)
            return None
        if expected_ws_url and identity.bcs_ws_url != expected_ws_url:
            logger.warning(
                "Persisted identity targets %s instead of %s; starting fresh handshake",
                identity.bcs_ws_url,
                expected_ws_url,
            )
            return None
        return identity

    def save(self, identity: BotIdentity) -> None:
        """Atomically persist identity to disk."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(identity.model_dump(mode="json"), ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp_name, self.path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise


def _is_loopback_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


async def onboard_bot(
    api_url: str,
    token: str,
    profile: OnboardProfile,
    *,
    timeout_sec: float = 15.0,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Register bot display name and capabilities via POST /bots/onboard."""
    endpoint = f"{api_url.rstrip('/')}/bots/onboard"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    payload = profile.model_dump(mode="json")

    owns_client = client is None
    if client is None:
        # Bypass shell HTTP proxies for local BCS loopback addresses.
        client = httpx.AsyncClient(
            timeout=timeout_sec,
            trust_env=not _is_loopback_url(endpoint),
        )

    try:
        response = await client.post(endpoint, headers=headers, json=payload)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError(f"Unexpected onboard response shape: {type(data)!r}")
        return data
    finally:
        if owns_client:
            await client.aclose()


async def set_bot_visibility(
    api_url: str,
    bot_uuid: str,
    token: str,
    visibility: str = "public",
    *,
    timeout_sec: float = 15.0,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Set bot discovery visibility via PUT /bots/{bot_uuid}/visibility."""
    endpoint = f"{api_url.rstrip('/')}/bots/{bot_uuid}/visibility"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    payload = {"visibility": visibility}

    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(
            timeout=timeout_sec,
            trust_env=not _is_loopback_url(endpoint),
        )

    try:
        response = await client.put(endpoint, headers=headers, json=payload)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError(f"Unexpected visibility response shape: {type(data)!r}")
        return data
    finally:
        if owns_client:
            await client.aclose()
