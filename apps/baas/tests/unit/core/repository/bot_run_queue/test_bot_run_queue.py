"""OrmBotRunQueueRepository 真实 SQLite 测试（阶段一，双表）。

直接用 SqliteOrmPlugin 构造内存 SQLite，真实执行 SQL，
验证认领原子性、FIFO、宕机恢复、终态标记、背压计数、BCN 去重等队列语义。
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from uuid import uuid4

import pytest

# 导入 ORM 模型以填充 Base.metadata，供 create_all 建表。
import secbaas.community.core.repository.bot_run_queue._orm_model  # noqa: F401
from secbaas.community.core.database import DatabaseManager
from secbaas.community.core.repository.bot_run_queue import (
    ActiveBot,
    OrmBotRunQueueRepository,
)
from secbaas.community.core.repository.bot_run_queue._orm_model import BotRunQueueModel
from secbaas.community.plugins.database.sqlite.sqlite_orm import SqliteOrmPlugin


@pytest.fixture
def db() -> DatabaseManager:
    """全新的内存 SQLite DatabaseManager（每个用例独立、干净）。"""
    plugin = SqliteOrmPlugin("sqlite:///:memory:")
    plugin.create_all()
    mgr = DatabaseManager()
    mgr.init_plugin(plugin)
    return mgr


@pytest.fixture
def repo(db: DatabaseManager) -> OrmBotRunQueueRepository:
    return OrmBotRunQueueRepository(database=db)


def _insert(repo: OrmBotRunQueueRepository, bot_id: str, **kw) -> str:
    run_id = uuid4().hex
    repo.insert_queue(
        run_id=run_id,
        bot_id=bot_id,
        session_id=kw.get("session_id"),
        meta=kw.get("meta"),
    )
    return run_id


def _force_heartbeat(db: DatabaseManager, run_id: str, when: datetime) -> None:
    with db.orm_session() as s:
        s.query(BotRunQueueModel).filter(BotRunQueueModel.run_id == run_id).update(
            {"last_heartbeat": when}, synchronize_session=False
        )


# ---------------------------------------------------------------------------
# insert_queue 持久化 session_id
# ---------------------------------------------------------------------------


def test_insert_persists_session_id(repo: OrmBotRunQueueRepository):
    run_id = _insert(repo, "bot-1", session_id="sess-9")
    rec = repo.get_by_run_id(run_id)
    assert rec is not None
    assert rec.session_id == "sess-9"
    assert rec.status == "PENDING"
    assert rec.assigned_worker is None
    assert rec.last_heartbeat is None
    assert rec.meta == {}


def test_insert_without_session_id_defaults_none(repo: OrmBotRunQueueRepository):
    run_id = _insert(repo, "bot-1")
    rec = repo.get_by_run_id(run_id)
    assert rec is not None and rec.session_id is None


def test_insert_with_meta(repo: OrmBotRunQueueRepository):
    run_id = uuid4().hex
    repo.insert_queue(
        run_id=run_id,
        bot_id="bot-1",
        meta={"callback_function": "bcn_uplink", "foo": "bar"},
    )
    rec = repo.get_by_run_id(run_id)
    assert rec is not None
    assert rec.meta.get("callback_function") == "bcn_uplink"
    assert rec.meta.get("foo") == "bar"


# ---------------------------------------------------------------------------
# claim_pending_by_bot —— 行级出队原子性 + FIFO
# ---------------------------------------------------------------------------


def test_claim_sets_running_and_worker(repo: OrmBotRunQueueRepository):
    run_id = _insert(repo, "bot-1")
    claimed = repo.claim_pending_by_bot("bot-1", "worker-A")
    assert claimed is not None
    assert claimed.run_id == run_id
    assert claimed.status == "RUNNING"
    assert claimed.assigned_worker == "worker-A"
    assert claimed.last_heartbeat is not None


def test_claim_is_fifo_by_gmt_create(repo: OrmBotRunQueueRepository):
    first = _insert(repo, "bot-1")
    time.sleep(0.01)
    second = _insert(repo, "bot-1")
    assert repo.claim_pending_by_bot("bot-1", "w").run_id == first
    assert repo.claim_pending_by_bot("bot-1", "w").run_id == second


def test_claim_each_row_only_once(repo: OrmBotRunQueueRepository):
    _insert(repo, "bot-1")
    a = repo.claim_pending_by_bot("bot-1", "worker-A")
    b = repo.claim_pending_by_bot("bot-1", "worker-B")
    assert a is not None
    assert b is None  # 已无 PENDING，第二个 Worker 捞空


def test_claim_distinct_rows_across_workers(repo: OrmBotRunQueueRepository):
    ids = {_insert(repo, "bot-1") for _ in range(3)}
    claimed = {repo.claim_pending_by_bot("bot-1", f"w{i}").run_id for i in range(3)}
    assert claimed == ids
    assert repo.claim_pending_by_bot("bot-1", "w-extra") is None


def test_claim_returns_none_when_empty(repo: OrmBotRunQueueRepository):
    assert repo.claim_pending_by_bot("bot-none", "w") is None


def test_claim_isolated_per_bot(repo: OrmBotRunQueueRepository):
    _insert(repo, "bot-1")
    assert repo.claim_pending_by_bot("bot-2", "w") is None


# ---------------------------------------------------------------------------
# discover_active_bots
# ---------------------------------------------------------------------------


def test_discover_active_bots_distinct_sorted(repo: OrmBotRunQueueRepository):
    _insert(repo, "bot-b")
    _insert(repo, "bot-b")
    _insert(repo, "bot-a")
    discovered = repo.discover_active_bots()
    assert [b.bot_id for b in discovered] == ["bot-a", "bot-b"]
    assert all(b.engine_type is None for b in discovered)


def test_discover_extracts_engine_type_from_latest_pending(
    repo: OrmBotRunQueueRepository,
):
    _insert(repo, "bot-1", meta={"engine_type": "teclaw"})
    _insert(repo, "bot-1", meta={"engine_type": "openclaw"})
    assert repo.discover_active_bots() == [
        ActiveBot(bot_id="bot-1", engine_type="openclaw")
    ]


def test_discover_active_bots_respects_limit(
    repo: OrmBotRunQueueRepository,
):
    _insert(repo, "bot-c")
    _insert(repo, "bot-b")
    _insert(repo, "bot-a")
    discovered = repo.discover_active_bots(limit=2)
    assert [b.bot_id for b in discovered] == ["bot-a", "bot-b"]


def test_discover_excludes_running(repo: OrmBotRunQueueRepository):
    _insert(repo, "bot-1")
    repo.claim_pending_by_bot("bot-1", "w")
    assert repo.discover_active_bots() == []


# ---------------------------------------------------------------------------
# 宕机恢复 reset_stale_running / release_to_pending / touch_heartbeat / mark_done
# ---------------------------------------------------------------------------


def test_reset_stale_running_resets_old_heartbeat(
    repo: OrmBotRunQueueRepository, db: DatabaseManager
):
    run_id = _insert(repo, "bot-1")
    repo.claim_pending_by_bot("bot-1", "dead-worker")
    _force_heartbeat(db, run_id, datetime.now() - timedelta(seconds=600))

    reset = repo.reset_stale_running(stale_seconds=150)
    assert reset == 1
    rec = repo.get_by_run_id(run_id)
    assert rec.status == "PENDING"
    assert rec.assigned_worker is None
    assert rec.last_heartbeat is None


def test_reset_stale_running_keeps_fresh(
    repo: OrmBotRunQueueRepository, db: DatabaseManager
):
    _insert(repo, "bot-1")
    repo.claim_pending_by_bot("bot-1", "alive-worker")  # heartbeat ~ now
    assert repo.reset_stale_running(stale_seconds=150) == 0


def test_touch_heartbeat_refreshes(repo: OrmBotRunQueueRepository, db: DatabaseManager):
    run_id = _insert(repo, "bot-1")
    repo.claim_pending_by_bot("bot-1", "w")
    _force_heartbeat(db, run_id, datetime.now() - timedelta(seconds=600))
    repo.touch_heartbeat(run_id, "w")
    assert repo.reset_stale_running(stale_seconds=150) == 0


def test_release_to_pending(repo: OrmBotRunQueueRepository):
    run_id = _insert(repo, "bot-1")
    repo.claim_pending_by_bot("bot-1", "w")
    assert repo.release_to_pending(run_id, "w") == 1
    rec = repo.get_by_run_id(run_id)
    assert rec.status == "PENDING"
    assert rec.assigned_worker is None
    assert repo.release_to_pending(run_id, "w") == 0


def test_mark_done(repo: OrmBotRunQueueRepository):
    run_id = _insert(repo, "bot-1")
    repo.claim_pending_by_bot("bot-1", "w")
    assert repo.mark_done(run_id, "w") == 1
    assert repo.get_by_run_id(run_id).status == "DONE"
    # 已 DONE 再次 mark 无效果
    assert repo.mark_done(run_id, "w") == 0


def test_owner_fencing_prevents_old_worker_from_marking_reclaimed_row_done(
    repo: OrmBotRunQueueRepository,
):
    run_id = _insert(repo, "bot-1")
    first = repo.claim_pending_by_bot("bot-1", "worker-A")
    assert first is not None

    assert repo.release_to_pending(run_id, "worker-A") == 1
    second = repo.claim_pending_by_bot("bot-1", "worker-B")
    assert second is not None
    assert second.assigned_worker == "worker-B"

    # worker-A 的 finally/延迟清理不能误把 worker-B 新认领的 RUNNING 行置 DONE。
    assert repo.mark_done(run_id, "worker-A") == 0
    rec = repo.get_by_run_id(run_id)
    assert rec.status == "RUNNING"
    assert rec.assigned_worker == "worker-B"

    assert repo.mark_done(run_id, "worker-B") == 1
    assert repo.get_by_run_id(run_id).status == "DONE"


def test_mark_done_not_discoverable(repo: OrmBotRunQueueRepository):
    run_id = _insert(repo, "bot-1")
    repo.claim_pending_by_bot("bot-1", "w")
    repo.mark_done(run_id, "w")
    # DONE 行不被发现 / 不被认领
    assert repo.discover_active_bots() == []
    assert repo.claim_pending_by_bot("bot-1", "w") is None


# ---------------------------------------------------------------------------
# count_pending_by_bot / update_meta
# ---------------------------------------------------------------------------


def test_count_pending_by_bot(repo: OrmBotRunQueueRepository):
    _insert(repo, "bot-1")
    _insert(repo, "bot-1")
    claimed = _insert(repo, "bot-1")
    repo.claim_pending_by_bot("bot-1", "w")  # 认领最早一条
    assert repo.count_pending_by_bot("bot-1") == 2
    assert repo.count_pending_by_bot("bot-other") == 0
    _ = claimed


def test_update_meta_merges_json(repo: OrmBotRunQueueRepository):
    run_id = _insert(repo, "bot-1")
    assert repo.update_meta(run_id, {"bcn_callback_sent": True}) is True
    assert repo.get_by_run_id(run_id).meta.get("bcn_callback_sent") is True
    # 再次合并，保留已有字段
    assert repo.update_meta(run_id, {"extra": 42}) is True
    rec = repo.get_by_run_id(run_id)
    assert rec.meta.get("bcn_callback_sent") is True
    assert rec.meta.get("extra") == 42
    # 不存在的 run_id
    assert repo.update_meta("nonexistent", {}) is False


# ---------------------------------------------------------------------------
# find_running_by_session / find_terminal_by_session —— chat.abort 按 session 查询
# ---------------------------------------------------------------------------


def test_find_running_by_session_returns_pending_and_running(
    repo: OrmBotRunQueueRepository,
):
    """PENDING + RUNNING of the session are returned; other sessions excluded."""
    _insert(repo, "bot-1", session_id="sess-other")
    r1 = _insert(repo, "bot-1", session_id="sess-abort")
    r2 = _insert(repo, "bot-1", session_id="sess-abort")
    # claim is per-bot FIFO; with sess-other inserted first it gets claimed first,
    # so claim sess-other out of the way before exercising sess-abort.
    claimed_other = repo.claim_pending_by_bot("bot-1", "worker-A")
    assert claimed_other is not None and claimed_other.session_id == "sess-other"
    # now claim the two sess-abort records -> RUNNING
    claimed1 = repo.claim_pending_by_bot("bot-1", "worker-A")
    claimed2 = repo.claim_pending_by_bot("bot-1", "worker-A")
    assert {claimed1.run_id, claimed2.run_id} == {r1, r2}

    r3 = _insert(repo, "bot-1", session_id="sess-abort")  # stays PENDING

    running = repo.find_running_by_session("sess-abort")
    run_ids = {r.run_id for r in running}
    assert run_ids == {r1, r2, r3}, run_ids
    assert all(r.status in ("PENDING", "RUNNING") for r in running)
    # sess-other is RUNNING but a different session -> not included in the
    # sess-abort result (already enforced by run_ids above); querying its own
    # session returns its own RUNNING record, proving the filter is session-scoped.
    other = repo.find_running_by_session("sess-other")
    assert [r.run_id for r in other] == [claimed_other.run_id], other
    assert all(r.status == "RUNNING" for r in other)


def test_find_running_by_session_empty_session_returns_empty(
    repo: OrmBotRunQueueRepository,
):
    assert repo.find_running_by_session("") == []
    assert repo.find_running_by_session("no-such-session") == []


def test_find_running_by_session_excludes_done(
    repo: OrmBotRunQueueRepository,
):
    r1 = _insert(repo, "bot-1", session_id="sess-abort")
    claimed = repo.claim_pending_by_bot("bot-1", "worker-A")
    assert claimed is not None and claimed.run_id == r1
    assert repo.mark_done(r1, "worker-A") == 1

    assert repo.find_running_by_session("sess-abort") == []


def test_find_terminal_by_session_returns_done_only(
    repo: OrmBotRunQueueRepository,
):
    r1 = _insert(repo, "bot-1", session_id="sess-abort")
    r2 = _insert(repo, "bot-1", session_id="sess-abort")
    claimed = repo.claim_pending_by_bot("bot-1", "worker-A")
    assert claimed is not None and claimed.run_id == r1
    # force_done r1 -> DONE; r2 stays PENDING
    assert repo.force_done(r1) == 1

    terminals = repo.find_terminal_by_session("sess-abort")
    run_ids = {r.run_id for r in terminals}
    assert run_ids == {r1}, run_ids
    assert all(r.status == "DONE" for r in terminals)

    # no-terminal session -> empty
    assert repo.find_terminal_by_session("no-such-session") == []
    assert repo.find_terminal_by_session("") == []


# ---------------------------------------------------------------------------
# find_running_by_bot_session / find_terminal_by_bot_session —— 群聊 bot 维度
# ---------------------------------------------------------------------------


def test_find_running_by_bot_session_only_returns_target_bot_running(
    repo: OrmBotRunQueueRepository,
):
    """群聊多 bot 共 session：仅返回目标 bot 的 RUNNING，其它 bot 的 PENDING/RUNNING 不命中。"""
    ra = _insert(repo, "bot-A", session_id="sess-group")
    rb = _insert(repo, "bot-B", session_id="sess-group")
    rc = _insert(repo, "bot-A", session_id="sess-group")  # 第二个 bot-A PENDING
    # claim 各 bot 的第一条 -> RUNNING
    claimed_a = repo.claim_pending_by_bot("bot-A", "wA")
    claimed_b = repo.claim_pending_by_bot("bot-B", "wB")
    assert claimed_a is not None and claimed_a.run_id == ra
    assert claimed_b is not None and claimed_b.run_id == rb

    running_a = repo.find_running_by_bot_session("sess-group", "bot-A")
    assert [r.run_id for r in running_a] == [ra]
    assert all(r.status == "RUNNING" for r in running_a)

    running_b = repo.find_running_by_bot_session("sess-group", "bot-B")
    assert [r.run_id for r in running_b] == [rb]

    # 不存在的 bot
    assert repo.find_running_by_bot_session("sess-group", "bot-none") == []
    # 空入参
    assert repo.find_running_by_bot_session("", "bot-A") == []
    assert repo.find_running_by_bot_session("sess-group", "") == []


def test_find_running_by_bot_session_excludes_pending_and_done(
    repo: OrmBotRunQueueRepository,
):
    """find_running_by_bot_session 仅命中 RUNNING；PENDING 不动，DONE 不命中。"""
    r_pending = _insert(repo, "bot-1", session_id="sess-abort")
    r_running = _insert(repo, "bot-1", session_id="sess-abort")
    r_done = _insert(repo, "bot-1", session_id="sess-abort")
    # claim 顺序 FIFO：r_pending 先入队，先被 claim → RUNNING
    claimed1 = repo.claim_pending_by_bot("bot-1", "w")
    assert claimed1 is not None and claimed1.run_id == r_pending
    claimed2 = repo.claim_pending_by_bot("bot-1", "w")
    assert claimed2 is not None and claimed2.run_id == r_running
    claimed3 = repo.claim_pending_by_bot("bot-1", "w")
    assert claimed3 is not None and claimed3.run_id == r_done
    # 把 r_done 置 DONE
    assert repo.mark_done(r_done, "w") == 1

    running = repo.find_running_by_bot_session("sess-abort", "bot-1")
    run_ids = {r.run_id for r in running}
    # 仅 RUNNING（r_pending, r_running），DONE 排除；PENDING 在此例被 claim 走了
    assert run_ids == {r_pending, r_running}
    assert all(r.status == "RUNNING" for r in running)


def test_find_running_by_bot_session_pending_only_returns_empty(
    repo: OrmBotRunQueueRepository,
):
    """PENDING-only record (not claimed) 命中空：超时扫描兜底，abort 不处理 PENDING。"""
    _insert(repo, "bot-1", session_id="sess-abort")  # PENDING

    assert repo.find_running_by_bot_session("sess-abort", "bot-1") == []


def test_find_terminal_by_bot_session_returns_target_bot_done_only(
    repo: OrmBotRunQueueRepository,
):
    """find_terminal_by_bot_session 维度收窄到目标 bot；其它 bot 的 DONE 不命中。"""
    r_a = _insert(repo, "bot-A", session_id="sess-group")
    r_b = _insert(repo, "bot-B", session_id="sess-group")
    claimed_a = repo.claim_pending_by_bot("bot-A", "wA")
    claimed_b = repo.claim_pending_by_bot("bot-B", "wB")
    assert claimed_a is not None and claimed_a.run_id == r_a
    assert claimed_b is not None and claimed_b.run_id == r_b
    assert repo.mark_done(r_a, "wA") == 1
    assert repo.mark_done(r_b, "wB") == 1

    terminals_a = repo.find_terminal_by_bot_session("sess-group", "bot-A")
    assert [r.run_id for r in terminals_a] == [r_a]
    terminals_b = repo.find_terminal_by_bot_session("sess-group", "bot-B")
    assert [r.run_id for r in terminals_b] == [r_b]
    # 不存在 / 空入参
    assert repo.find_terminal_by_bot_session("sess-group", "bot-none") == []
    assert repo.find_terminal_by_bot_session("", "bot-A") == []
    assert repo.find_terminal_by_bot_session("sess-group", "") == []


@pytest.mark.parametrize(
    "method", ["dispatch_send", "dispatch_inject", "dispatch_send_stream"]
)
async def test_same_session_is_independent_across_eval_targets(repo, method):
    from unittest.mock import Mock

    from secbaas.community.api.bot_runtime import BotBindingInfo
    from secbaas.community.api.eval_env import EvalEnvContext
    from secbaas.community.core.service.bot_run._queue_task_message_dispatcher import (
        QueueTaskMessageDispatcher,
    )

    async def chunks(*args, **kwargs):
        yield "done"

    dispatcher = QueueTaskMessageDispatcher(Mock(), repo, Mock(), Mock())
    dispatcher._poll_chunks = chunks
    targets = [["a", 1, "BOT-a"], ["b", 2, "BOT-b"], [None, 3, "BOT-main"]]
    for idx, target in enumerate(targets):
        call = getattr(dispatcher, method)(
            bot_service=Mock(),
            run_id=f"run-{idx}",
            bot_id="bot:owner",
            session_id="shared",
            message="hello",
            binding_info=BotBindingInfo(
                bot_id="bot",
                entity_id="owner",
                binding_id=target[1],
                device_id=target[2],
            ),
            run_metadata=EvalEnvContext(
                default_tag="eval" if target[0] else "default", env_id=target[0]
            ).to_metadata(),
        )
        if method == "dispatch_send_stream":
            assert [chunk async for chunk in call] == ["done"]
        else:
            await call

    for idx, target in enumerate(targets):
        row = repo.get_by_run_id(f"run-{idx}")
        assert row.session_id == "shared"
        assert row.meta["eval_target"] == target
