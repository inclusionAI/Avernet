"""Stage immutable-by-digest text inputs before publishing the agent request."""

from __future__ import annotations

import hashlib
import re

from avernet_evolution.core.evolution_strategy.protocols import StrategyStorage

MAX_FILES = 5
MAX_BYTES = 96 * 1024 * 1024
MAX_SOURCES = 1024
BUNDLE = "evidence-index.txt"


def _indexed_text(items: list[tuple[str, bytes]]) -> bytes:
    # Absolute line numbers include the index, a blank line and each section header.
    line = len(items) + 4
    index = ["Contents (first content line, byte count, filename)"]
    body = bytearray()
    for name, data in items:
        index.append(f"{line}\t{len(data)}\t{name}")
        body.extend(f"--- {name} ---\n".encode())
        body.extend(data)
        body.extend(b"\n")
        line += 2 + data.count(b"\n")
    return ("\n".join(index) + "\n\n").encode() + body


async def prepare_files(storage: StrategyStorage, files: dict[str, str]) -> list[tuple[str, bytes]]:
    """Keep large files searchable individually. No archive tools or extra turns required."""
    if len(files) > MAX_SOURCES:
        raise ValueError("too many agent source files")
    remaining = MAX_BYTES
    items = []
    for name, key in files.items():
        if not re.fullmatch(r"[\w-][\w.-]{0,179}", name) or len(name.encode()) > 255 or name == BUNDLE:
            raise ValueError("invalid attachment name")
        data = await storage.read(key, limit=remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise ValueError("agent files exceed 96 MiB")
        data.decode("utf-8")  # This contract only accepts UTF-8 text, including structured logs.
        items.append((name, data))
    if len(items) > MAX_FILES:
        items.sort(key=lambda pair: -len(pair[1]))
        items = items[: MAX_FILES - 1] + [(BUNDLE, _indexed_text(items[MAX_FILES - 1 :]))]
    if sum(len(data) for _, data in items) > MAX_BYTES:
        raise ValueError("indexed agent files exceed 96 MiB")
    return items


def file_manifest(items: list[tuple[str, bytes]]) -> list[dict[str, str | int]]:
    return [
        {"file_name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        for name, data in items
    ]
