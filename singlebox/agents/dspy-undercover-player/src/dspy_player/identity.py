"""Keep only BCN credentials on disk. Never substitute a new identity on read failure."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Identity:
    bot_uuid: str
    token: str = field(repr=False)

    def __post_init__(self) -> None:
        if not all(isinstance(s, str) and s.strip() for s in (self.bot_uuid, self.token)):
            raise ValueError("incomplete identity")


def load(path: Path, endpoint: str) -> Identity | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(data, dict) or data.get("endpoint") != endpoint:
        raise ValueError("identity endpoint mismatch")
    return Identity(data["bot_uuid"], data["token"])


def save(path: Path, endpoint: str, identity: Identity) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".bcn-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(
                {"endpoint": endpoint, "bot_uuid": identity.bot_uuid, "token": identity.token}, out
            )
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
