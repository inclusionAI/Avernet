from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from secbaas.community.core.repository.bot_run_queue_chunk import (
        BotRunQueueChunkRepository,
    )


@dataclass(slots=True)
class A2aEvent:
    run_id: str
    seq: int
    chunk_type: str
    payload: dict[str, Any]


class A2aEventStore:
    """Persist and replay A2A protocol frames in the existing chunk table."""

    def __init__(self, chunk_repository: BotRunQueueChunkRepository) -> None:
        self._chunk_repository = chunk_repository

    def append(
        self,
        run_id: str,
        *,
        chunk_type: str,
        payload: dict[str, Any],
    ) -> None:
        seq = (self._chunk_repository.get_max_seq(run_id) or 0) + 1
        self._chunk_repository.insert_chunk(
            run_id=run_id,
            seq=seq,
            chunk_type=chunk_type,
            content=json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            metadata=json.dumps(
                {
                    "protocolVersion": "1.0",
                    "frameType": chunk_type,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        )
        return None

    def read(
        self,
        run_id: str,
        *,
        last_seq: int = 0,
        limit: int = 100,
    ) -> list[A2aEvent]:
        chunks = self._chunk_repository.get_chunks_after(
            run_id,
            last_seq,
            limit=limit,
        )
        return [
            A2aEvent(
                run_id=chunk.run_id,
                seq=chunk.seq,
                chunk_type=chunk.chunk_type,
                payload=_decode(chunk.content),
            )
            for chunk in chunks
        ]


def _decode(content: str | None) -> dict[str, Any]:
    if not content:
        return {}
    try:
        value = json.loads(content)
        return value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        return {}
