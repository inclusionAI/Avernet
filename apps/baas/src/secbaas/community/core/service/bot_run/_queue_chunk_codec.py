"""QueueTaskMessageDispatcher 流式 chunk 行 → StreamChunk 的聚合解码。

把 chunk 表行记录聚合为按到达顺序的 ``StreamChunk`` 列表，并还原 ``metadata`` 中的
``engine_type``；agent chunk 是合并的 JSON array，拆开为多帧。供队列化流式消费侧与缓存
水位写失败/抖动时的 DB 兜底回读共用，避免在两处维护解码逻辑。
"""

from __future__ import annotations

import json
from typing import Any

from secbaas.community.api.sse import StreamChunk

#: 终态 chunk 类型——遇到即终止流迭代（非 agent）。调用方据此判定收尾。
TERMINAL_CHUNK_TYPES = ("final", "error", "aborted", "rate_limit")


def _decode_chunk_metadata(metadata: Any) -> tuple[Any, str | None]:
    """解码非 agent chunk 的 metadata，弹出 ``engine_type``，返回 (metadata, engine_type)。

    metadata 非法 JSON 或为空时返回 ``(None, None)``；dict 弹出 engine_type 后若再无其他字段
    则 metadata 归一为 ``None``（与历史在途格式一致）。
    """
    decoded: Any = None
    engine_type: str | None = None
    if metadata:
        try:
            decoded = json.loads(metadata)
            if isinstance(decoded, dict):
                engine_type = decoded.pop("engine_type", None)
                if not decoded:
                    decoded = None
        except (json.JSONDecodeError, TypeError):
            pass
    return decoded, engine_type


def consume_chunk_records(
    chunk_records: list[Any],
) -> tuple[list[StreamChunk], int]:
    """聚合 chunk 行为 StreamChunk 列表，返回 ``(chunks, max_seq)``。

    遇到任一终态 chunk（final/error/aborted/rate_limit）即停止处理后续行——正常流末
    尾的终态 chunk 是最后写入的，同 run 不应再有更新的行；提前停可避免把脏数据/重复
    行透传给消费端。``max_seq`` 为已处理行的最大 seq，供调用方推进游标。
    """
    stream_chunks: list[StreamChunk] = []
    max_seq = 0
    for rec in chunk_records:
        max_seq = max(max_seq, rec.seq)
        if rec.chunk_type == "agent":
            try:
                frames = json.loads(rec.content or "[]")
            except (json.JSONDecodeError, TypeError):
                frames = []
            engine_type = None
            if rec.metadata:
                try:
                    meta = json.loads(rec.metadata)
                    if isinstance(meta, dict):
                        engine_type = meta.get("engine_type")
                except (json.JSONDecodeError, TypeError):
                    pass
            stream_chunks.extend(
                StreamChunk(
                    type="agent", content="", metadata=frame, engine_type=engine_type
                )
                for frame in frames
            )
        else:
            metadata, engine_type = _decode_chunk_metadata(rec.metadata)
            stream_chunks.append(
                StreamChunk(
                    type=rec.chunk_type,
                    content=rec.content or "",
                    metadata=metadata,
                    engine_type=engine_type,
                )
            )
        if rec.chunk_type in TERMINAL_CHUNK_TYPES:
            break
    return stream_chunks, max_seq
