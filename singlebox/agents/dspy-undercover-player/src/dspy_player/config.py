"""Environment and URL validation at the process boundary."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Settings:
    bcs_url: str
    identity: Path
    name: str
    base_url: str
    model: str
    api_key: str = field(repr=False)

    @property
    def socket_url(self) -> str:
        return "ws" + self.bcs_url[4:] + "/ws/bot"


def endpoint(value: str) -> str:
    url = urlsplit(value)
    if (
        not url.hostname
        or url.scheme not in {"http", "https"}
        or url.username is not None
        or url.query
        or url.fragment
        or url.port == 0
        or any(c.isspace() or c == "\\" for c in value)
        or (url.scheme == "http" and url.hostname not in {"localhost", "127.0.0.1", "::1"})
    ):
        raise ValueError("invalid endpoint")
    return value.rstrip("/")


def load_settings() -> Settings:
    keys = [
        os.environ.get(key, "").strip()
        for key in ("OPENAI_API_KEY", "DEEPSEEK_API_KEY", "ZENMUX_API_KEY")
    ]
    selected = [key for key in keys if key]
    if len(selected) != 1:
        raise ValueError("select exactly one provider")
    name = os.environ.get("DSPY_BOT_NAME", "玩家推理小笛").strip()
    model = os.environ["OPENAI_MODEL"].strip().removeprefix("openai/")
    identity = os.environ.get("DSPY_IDENTITY", ".state/identity.json").strip()
    if (
        not name
        or not name.isprintable()
        or not identity
        or not model
        or any(c.isspace() for c in model)
    ):
        raise ValueError("missing setting")
    return Settings(
        endpoint(os.environ.get("BCS_URL", "http://127.0.0.1:21000").strip()),
        Path(identity).expanduser(),
        name,
        endpoint(os.environ["OPENAI_BASE_URL"].strip()),
        model,
        selected[0],
    )
