"""并发记账按 (bot_id, lifecycle_stage) 拆分的真实 SQLite 测试。

覆盖 admission AC-1 / AC-2 / AC-3 / AC-4：
- 入队 meta 的 lifecycle_stage 归一化并持久化；
- 发现按 (bot_id, lifecycle_stage) 确定性分组；
- 认领/在途计数按新键隔离，同键仍受全局上限约束；
- 多阶段混合时不丢活、不重复。
"""

from __future__ import annotations

from uuid import uuid4

import pytest

import secbaas.community.core.repository.bot_run_queue._orm_model  # noqa: F401
from secbaas.community.core.database import DatabaseManager
from secbaas.community.core.repository.bot_run_queue import (
    OrmBotRunQueueRepository,
)
from secbaas.community.plugins.database.sqlite.sqlite_orm import SqliteOrmPlugin


@pytest.fixture
def db() -> DatabaseManager:
    plugin = SqliteOrmPlugin("sqlite:///:memory:")
    plugin.create_all()
    mgr = DatabaseManager()
    mgr.init_plugin(plugin)
    return mgr


@pytest.fixture
def repo(db: DatabaseManager) -> OrmBotRunQueueRepository:
    return OrmBotRunQueueRepository(database=db)


def _insert(
    repo: OrmBotRunQueueRepository,
    bot_id: str,
    stage: str | None = "online",
) -> str:
    run_id = uuid4().hex
    meta = None if stage is None else {"bot_options": {"lifecycle_stage": stage}}
    repo.insert_queue(run_id=run_id, bot_id=bot_id, meta=meta)
    return run_id


# ---------------------------------------------------------------------------
# AC-1: 入队 meta -> 持久化规范化 lifecycle_stage
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_stage", "expected"),
    [
        ("draft", "draft"),
        ("verify", "verify"),
        ("online", "online"),
        ("eval", "online"),
        ("all", "online"),
        ("unknown", "online"),
        ("DRAFT", "draft"),
        (None, "online"),
    ],
)
def test_insert_normalizes_lifecycle_stage(
    repo: OrmBotRunQueueRepository, raw_stage: str | None, expected: str
):
    run_id = _insert(repo, "bot-1", raw_stage)
    record = repo.get_by_run_id(run_id)
    assert record is not None
    assert record.lifecycle_stage == expected


# ---------------------------------------------------------------------------
# AC-4: discover 按 (bot_id, lifecycle_stage) 分组且顺序确定
# ---------------------------------------------------------------------------


def test_discover_groups_by_bot_and_stage_deterministically(
    repo: OrmBotRunQueueRepository,
):
    online_a = _insert(repo, "bot-a", "online")
    draft_a = _insert(repo, "bot-a", "draft")
    draft_a_2 = _insert(repo, "bot-a", "draft")
    online_b = _insert(repo, "bot-b", "online")

    discovered = repo.discover_active_bots()
    assert [(b.bot_id, b.lifecycle_stage) for b in discovered] == [
        ("bot-a", "draft"),
        ("bot-a", "online"),
        ("bot-b", "online"),
    ]
    # 同组取最新一条 PENDING 代表，重复发现结果稳定。
    assert repo.discover_active_bots() == discovered
    inserted = {online_a, draft_a, draft_a_2, online_b}
    assert len(inserted) == 4


# ---------------------------------------------------------------------------
# AC-2 / AC-3: 同一 (bot, stage) 限流；不同 stage 互不影响
# ---------------------------------------------------------------------------


def test_same_stage_enforces_global_cap(repo: OrmBotRunQueueRepository):
    _insert(repo, "bot-1", "online")
    _insert(repo, "bot-1", "online")

    first = repo.claim_pending_by_bot(
        "bot-1", "w", max_running=1, lifecycle_stage="online"
    )
    assert first is not None
    assert (
        repo.claim_pending_by_bot("bot-1", "w", max_running=1, lifecycle_stage="online")
        is None
    )
    assert repo.count_running_by_bot("bot-1", lifecycle_stage="online") == 1


def test_online_full_does_not_block_draft(repo: OrmBotRunQueueRepository):
    _insert(repo, "bot-1", "online")
    _insert(repo, "bot-1", "online")
    draft_run = _insert(repo, "bot-1", "draft")

    assert (
        repo.claim_pending_by_bot("bot-1", "w", max_running=1, lifecycle_stage="online")
        is not None
    )
    # online 已达上限，但 draft 独立桶仍可认领（AC-2 正向）。
    claimed = repo.claim_pending_by_bot(
        "bot-1", "w", max_running=1, lifecycle_stage="draft"
    )
    assert claimed is not None
    assert claimed.run_id == draft_run
    assert repo.count_running_by_bot("bot-1", lifecycle_stage="online") == 1
    assert repo.count_running_by_bot("bot-1", lifecycle_stage="draft") == 1
    assert repo.count_running_by_bot("bot-1") == 2


def test_draft_full_does_not_block_online(repo: OrmBotRunQueueRepository):
    draft_run = _insert(repo, "bot-1", "draft")
    online_run = _insert(repo, "bot-1", "online")

    assert (
        repo.claim_pending_by_bot(
            "bot-1", "w", max_running=1, lifecycle_stage="draft"
        ).run_id
        == draft_run
    )
    # draft 已达上限，online 仍可认领（AC-2 反向）。
    claimed = repo.claim_pending_by_bot(
        "bot-1", "w", max_running=1, lifecycle_stage="online"
    )
    assert claimed is not None
    assert claimed.run_id == online_run


def test_claim_without_stage_keeps_legacy_aggregate(repo: OrmBotRunQueueRepository):
    _insert(repo, "bot-1", "online")
    _insert(repo, "bot-1", "draft")
    claimed = repo.claim_pending_by_bot("bot-1", "w", max_running=1)
    assert claimed is not None
    assert repo.count_running_by_bot("bot-1") == 1
    assert repo.claim_pending_by_bot("bot-1", "w", max_running=1) is None


# ---------------------------------------------------------------------------
# AC-4: 多阶段混合时不丢活
# ---------------------------------------------------------------------------


def test_mixed_stages_drain_without_lost_or_duplicate_work(
    repo: OrmBotRunQueueRepository,
):
    expected = {
        _insert(repo, "bot-1", "draft"),
        _insert(repo, "bot-1", "draft"),
        _insert(repo, "bot-1", "online"),
        _insert(repo, "bot-1", "verify"),
        _insert(repo, "bot-2", "online"),
        _insert(repo, "bot-2", "draft"),
    }

    claimed: list[str] = []
    for _ in range(20):
        bots = repo.discover_active_bots()
        if not bots:
            break
        progressed = False
        for bot in bots:
            record = repo.claim_pending_by_bot(
                bot.bot_id,
                "w",
                candidates=5,
                max_running=100,
                lifecycle_stage=bot.lifecycle_stage,
            )
            if record is not None:
                claimed.append(record.run_id)
                progressed = True
        if not progressed:
            break

    assert len(claimed) == len(set(claimed))
    assert set(claimed) == expected
    assert repo.discover_active_bots() == []
