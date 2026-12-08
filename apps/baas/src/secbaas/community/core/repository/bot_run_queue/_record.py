"""Bot Run 队列工作项数据模型。

队列化改造把"请求结果记录"（``baas_bot_run``，持久、被 ``GET /runs`` 读取）
与"队列工作项"（``baas_bot_run_queue``，瞬态、高频 claim/heartbeat、可 TTL 清理）
拆开。本模块包含 ``BotRunQueueRecord``、``QueueStatus`` 与 ``_parse_meta_json``。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class QueueStatus(Enum):
    """队列工作项状态。

    - PENDING：待认领。
    - RUNNING：已被某 Worker 认领、执行中。
    - DONE：执行已写入终态（结果落在 ``baas_bot_run``），等待 TTL 清理。
    """

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    DONE = "DONE"


#: Queue concurrency buckets that are accounted independently.  ``eval``/``all``
#: are binding-routing concepts, not concurrency buckets: they and any unknown
#: value share the ``online`` bucket so existing routing/cap behaviour stays
#: unchanged.
LIFECYCLE_STAGE_DRAFT = "draft"
LIFECYCLE_STAGE_VERIFY = "verify"
LIFECYCLE_STAGE_ONLINE = "online"
CONCURRENCY_LIFECYCLE_STAGES = (
    LIFECYCLE_STAGE_DRAFT,
    LIFECYCLE_STAGE_VERIFY,
    LIFECYCLE_STAGE_ONLINE,
)
DEFAULT_CONCURRENCY_LIFECYCLE_STAGE = LIFECYCLE_STAGE_ONLINE


def normalize_lifecycle_stage(stage: str | None) -> str:
    """Map a raw lifecycle stage to its concurrency-accounting bucket.

    Only ``draft`` and ``verify`` get dedicated buckets.  ``online``, ``eval``,
    ``all`` and unknown/missing values fall back to ``online`` (AC-1), so a
    single-bot global cap cannot be consumed by another lifecycle stage.
    """
    if isinstance(stage, str):
        normalized = stage.strip().lower()
        if normalized in (LIFECYCLE_STAGE_DRAFT, LIFECYCLE_STAGE_VERIFY):
            return normalized
    return DEFAULT_CONCURRENCY_LIFECYCLE_STAGE


def extract_queue_lifecycle_stage(meta: dict | None) -> str:
    """Extract the concurrency bucket from a queue work-item meta blob."""
    bot_options = (meta or {}).get("bot_options")
    if isinstance(bot_options, dict):
        return normalize_lifecycle_stage(bot_options.get("lifecycle_stage"))
    return normalize_lifecycle_stage(None)


def _parse_meta_json(raw: str | None) -> dict:
    """安全解析 meta JSON 字符串，失败返回空 dict。"""
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}


@dataclass(slots=True)
class ActiveBot:
    """一个有 PENDING 工作项的 bot 摘要。

    ``engine_type`` 来自该 bot 最新 PENDING 工作项的 queue meta，用于 Worker
    解析 engine-aware QPM 默认值；旧队列行缺字段时为 ``None``。
    ``lifecycle_stage`` 是该摘要所属的并发记账桶（draft/verify/online）。
    """

    bot_id: str
    engine_type: str | None = None
    lifecycle_stage: str = DEFAULT_CONCURRENCY_LIFECYCLE_STAGE


@dataclass(slots=True)
class BotRunQueueRecord:
    """Bot Run 队列工作项记录。"""

    id: int
    gmt_create: datetime | None
    gmt_modified: datetime | None
    run_id: str
    bot_id: str
    session_id: str | None
    status: str
    assigned_worker: str | None
    last_heartbeat: datetime | None
    meta: dict[str, Any] = field(default_factory=dict)
    env: str | None = None
    lifecycle_stage: str = DEFAULT_CONCURRENCY_LIFECYCLE_STAGE
