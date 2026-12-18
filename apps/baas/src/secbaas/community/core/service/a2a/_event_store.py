from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from secbaas.community.logger import get_logger

_MAX_APPEND_ATTEMPTS = 8
_WATERMARK_TTL_SECONDS = 120

logger = get_logger("core-a2a")

if TYPE_CHECKING:
    from secbaas.community.core.repository.bot_run_queue_chunk import (
        BotRunQueueChunkRepository,
    )
    from secbaas.community.spi.cache import CachePlugin


@dataclass(slots=True)
class A2aEvent:
    run_id: str
    seq: int
    chunk_type: str
    payload: dict[str, Any]


class A2aEventStore:
    """Persist and replay A2A protocol frames in the existing chunk table.

    Every appended frame also publishes a ``run:{run_id}:seq`` watermark so
    stream pollers can skip the chunk table until the sequence advances. The
    watermark is best-effort: losing it only costs extra DB reads.
    """

    def __init__(
        self,
        chunk_repository: BotRunQueueChunkRepository,
        cache_plugin: CachePlugin | None = None,
    ) -> None:
        self._chunk_repository = chunk_repository
        self._cache_plugin = cache_plugin

    def append(
        self,
        run_id: str,
        *,
        chunk_type: str,
        payload: dict[str, Any],
    ) -> None:
        # Cancellation and execution can append terminal frames concurrently.
        # Read-compute-insert can race on ``uk_run_seq``; the repository reports
        # a lost insert, and this loop re-reads the current sequence and retries.
        # A bounded retry prevents an unbounded loop from a permanently failing
        # writer while retaining deterministic conflict resolution.
        for _attempt in range(_MAX_APPEND_ATTEMPTS):
            seq = (self._chunk_repository.get_max_seq(run_id) or 0) + 1
            inserted = self._chunk_repository.insert_chunk(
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
            if inserted is not False:
                self._publish_watermark(run_id, seq, chunk_type)
                return None

        raise RuntimeError(
            f"could not allocate next A2A event sequence for run {run_id!r}"
        )

    def watermark(self, run_id: str) -> str | None:
        """Return the latest ``"seq:chunk_type"`` signal, or None if unavailable."""
        if self._cache_plugin is None:
            return None
        try:
            return self._cache_plugin.get(_watermark_key(run_id))
        except Exception as e:
            logger.warning("a2a watermark read failed run_id=%s: %s", run_id, e)
            return None

    def _publish_watermark(self, run_id: str, seq: int, chunk_type: str) -> None:
        if self._cache_plugin is None:
            return
        try:
            self._cache_plugin.set(
                _watermark_key(run_id),
                f"{seq}:{chunk_type}",
                ttl_seconds=_WATERMARK_TTL_SECONDS,
            )
        except Exception as e:
            logger.warning("a2a watermark write failed run_id=%s: %s", run_id, e)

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


def _watermark_key(run_id: str) -> str:
    return f"run:{run_id}:seq"


def _decode(content: str | None) -> dict[str, Any]:
    if not content:
        return {}
    try:
        value = json.loads(content)
        return value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        return {}
