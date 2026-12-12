import json
from datetime import datetime, timedelta

from sqlalchemy import func

from secbaas.community.core.repository import OrmConnectionMixin, with_orm_session
from secbaas.community.core.utils.env_utils import get_current_env
from secbaas.community.logger import get_logger

from ._orm_model import BotRunQueueModel
from ._protocol import BotRunQueueRepository
from ._record import (
    ActiveBot,
    BotRunQueueRecord,
    _parse_meta_json,
    extract_queue_lifecycle_stage,
)

log = get_logger("orm")


class OrmBotRunQueueRepository(OrmConnectionMixin, BotRunQueueRepository):
    def __init__(self, database) -> None:
        self._database = database

    @with_orm_session
    def insert_queue(
        self,
        *,
        run_id: str,
        bot_id: str,
        session_id: str | None = None,
        meta: dict | None = None,
    ) -> str:
        meta_json = json.dumps(meta, ensure_ascii=False) if meta else None
        env = get_current_env()
        row = BotRunQueueModel(
            run_id=run_id,
            bot_id=bot_id,
            session_id=session_id,
            status="PENDING",
            lifecycle_stage=extract_queue_lifecycle_stage(meta),
            meta=meta_json,
            env=env,
        )
        self._session.add(row)
        self._session.flush()
        log.info(
            "[bot-run-queue:insert] run_id=%s bot_id=%s session_id=%s "
            "lifecycle_stage=%s env=%s",
            run_id,
            bot_id,
            session_id,
            row.lifecycle_stage,
            env,
        )
        return run_id

    @with_orm_session
    def get_by_run_id(self, run_id: str) -> BotRunQueueRecord | None:
        row = (
            self._session.query(BotRunQueueModel)
            .filter(BotRunQueueModel.run_id == run_id)
            .first()
        )
        return row.to_record() if row else None

    @with_orm_session
    def discover_active_bots(self, limit: int = 50) -> list[ActiveBot]:
        """发现有 PENDING 工作项的 (bot, lifecycle_stage) 摘要（确定性顺序）。

        拆成两条简单查询（有意避免 join/子查询/开窗等单条复杂 SQL）：
        1. GROUP BY (bot_id, lifecycle_stage) 取每个记账桶最新一条 PENDING
           的 id（MAX(id)），按 bot_id + lifecycle_stage 排序 + LIMIT；
        2. 按主键 IN 批量取这几行的 meta，解析 engine_type。
        同一 bot 的不同阶段各自成桶，线上/草稿互不占用认领机会。业务上保证
        同一 bot_id 的 engine_type 一致，取最新一条即可；旧行缺 meta 字段时
        engine_type 仍走既有通配回退。
        """
        env = get_current_env()
        latest_ids = [
            row[0]
            for row in self._session.query(func.max(BotRunQueueModel.id))
            .filter(
                BotRunQueueModel.status == "PENDING",
                BotRunQueueModel.env == env,
            )
            .group_by(BotRunQueueModel.bot_id, BotRunQueueModel.lifecycle_stage)
            .order_by(
                BotRunQueueModel.bot_id.asc(),
                BotRunQueueModel.lifecycle_stage.asc(),
            )
            .limit(limit)
            .all()
        ]
        if not latest_ids:
            return []
        rows = (
            self._session.query(
                BotRunQueueModel.bot_id,
                BotRunQueueModel.lifecycle_stage,
                BotRunQueueModel.meta,
            )
            .filter(BotRunQueueModel.id.in_(latest_ids))
            .order_by(
                BotRunQueueModel.bot_id.asc(),
                BotRunQueueModel.lifecycle_stage.asc(),
            )
            .all()
        )
        return [self._to_active_bot(row) for row in rows]

    @staticmethod
    def _to_active_bot(row) -> ActiveBot:
        bot_id, lifecycle_stage, raw_meta = row
        engine_type = _parse_meta_json(raw_meta).get("engine_type")
        if not isinstance(engine_type, str) or not engine_type:
            engine_type = None
        return ActiveBot(
            bot_id=bot_id,
            engine_type=engine_type,
            lifecycle_stage=lifecycle_stage or "online",
        )

    def _count_running(
        self, bot_id: str, env: str | None, lifecycle_stage: str | None = None
    ) -> int:
        """统计某 (bot, lifecycle_stage) 当前 RUNNING 在途数。"""
        query = self._session.query(func.count(BotRunQueueModel.id)).filter(
            BotRunQueueModel.bot_id == bot_id,
            BotRunQueueModel.status == "RUNNING",
            BotRunQueueModel.env == env,
        )
        if lifecycle_stage is not None:
            query = query.filter(BotRunQueueModel.lifecycle_stage == lifecycle_stage)
        return query.scalar() or 0

    @with_orm_session
    def claim_pending_by_bot(
        self,
        bot_id: str,
        worker_id: str,
        *,
        candidates: int = 5,
        max_running: int | None = None,
        lifecycle_stage: str | None = None,
    ) -> BotRunQueueRecord | None:
        """无锁乐观认领指定 (bot, lifecycle_stage) 的一个 PENDING 工作项。

        用条件 UPDATE + affected rows 实现行级出队互斥（OB/SQLite 同语义）；
        ``max_running`` 为 None 时不限并发，否则按同桶 RUNNING 数强制全局上限；
        ``lifecycle_stage`` 为 None 保留旧的全阶段聚合语义。同 session 串行由
        上层 DistributedLockService 负责。
        """
        env = get_current_env()
        if (
            max_running is not None
            and self._count_running(bot_id, env, lifecycle_stage) >= max_running
        ):
            return None
        for run_id in self._pending_run_ids(bot_id, env, lifecycle_stage, candidates):
            if not self._claim_run_id(run_id, worker_id):
                continue
            row = (
                self._session.query(BotRunQueueModel)
                .filter(BotRunQueueModel.run_id == run_id)
                .first()
            )
            log.info(
                "[bot-run-queue:claim] worker=%s claimed run_id=%s bot_id=%s "
                "lifecycle_stage=%s",
                worker_id,
                run_id,
                bot_id,
                lifecycle_stage,
            )
            return row.to_record() if row else None
        return None

    def _pending_run_ids(
        self,
        bot_id: str,
        env: str | None,
        lifecycle_stage: str | None,
        candidates: int,
    ) -> list[str]:
        query = self._session.query(BotRunQueueModel.run_id).filter(
            BotRunQueueModel.bot_id == bot_id,
            BotRunQueueModel.status == "PENDING",
            BotRunQueueModel.env == env,
        )
        if lifecycle_stage is not None:
            query = query.filter(BotRunQueueModel.lifecycle_stage == lifecycle_stage)
        rows = query.order_by(BotRunQueueModel.gmt_create.asc()).limit(candidates).all()
        return [run_id for (run_id,) in rows]

    def _claim_run_id(self, run_id: str, worker_id: str) -> bool:
        updated = (
            self._session.query(BotRunQueueModel)
            .filter(
                BotRunQueueModel.run_id == run_id,
                BotRunQueueModel.status == "PENDING",
            )
            .update(
                {
                    "status": "RUNNING",
                    "assigned_worker": worker_id,
                    "last_heartbeat": datetime.now(),
                    "gmt_modified": func.now(),
                },
                synchronize_session=False,
            )
        )
        return updated == 1

    @with_orm_session
    def touch_heartbeat(self, run_id: str, worker_id: str) -> None:
        """刷新当前 Worker 持有的 RUNNING 工作项心跳（供宕机恢复判活）。"""
        self._session.query(BotRunQueueModel).filter(
            BotRunQueueModel.run_id == run_id,
            BotRunQueueModel.status == "RUNNING",
            BotRunQueueModel.assigned_worker == worker_id,
        ).update({"last_heartbeat": datetime.now()}, synchronize_session=False)

    @with_orm_session
    def release_to_pending(self, run_id: str, worker_id: str) -> int:
        """把已置 RUNNING 但未能开跑（抢锁/限流失败）的工作项放回 PENDING。

        仅当当前 Worker 仍持有该 RUNNING 行时生效，返回受影响行数。
        """
        updated = (
            self._session.query(BotRunQueueModel)
            .filter(
                BotRunQueueModel.run_id == run_id,
                BotRunQueueModel.status == "RUNNING",
                BotRunQueueModel.assigned_worker == worker_id,
            )
            .update(
                {
                    "status": "PENDING",
                    "assigned_worker": None,
                    "last_heartbeat": None,
                    "gmt_modified": func.now(),
                },
                synchronize_session=False,
            )
        )
        affected = int(updated)
        if affected == 0:
            row = (
                self._session.query(BotRunQueueModel)
                .filter(BotRunQueueModel.run_id == run_id)
                .first()
            )
            cur_status = row.status if row else "NOT_FOUND"
            log.warning(
                "[bot-run-queue:release] run_id=%s worker=%s updated=0 cur_status=%s "
                "(expected RUNNING owned by worker, may have been reset/reclaimed/DONE)",
                run_id,
                worker_id,
                cur_status,
            )
        else:
            log.info(
                "[bot-run-queue:release] run_id=%s worker=%s RUNNING->PENDING",
                run_id,
                worker_id,
            )
        return affected

    @with_orm_session
    def mark_done(self, run_id: str, worker_id: str) -> int:
        """执行写入终态后标记工作项 DONE（仅当当前 Worker 仍持有 RUNNING 时生效）。

        DONE 行不再被发现/认领/恢复触碰，等待 TTL 清理。结果正文已落
        ``baas_bot_run``，本表只留工作轨迹。
        """
        updated = (
            self._session.query(BotRunQueueModel)
            .filter(
                BotRunQueueModel.run_id == run_id,
                BotRunQueueModel.status == "RUNNING",
                BotRunQueueModel.assigned_worker == worker_id,
            )
            .update(
                {"status": "DONE", "gmt_modified": func.now()},
                synchronize_session=False,
            )
        )
        affected = int(updated)
        if affected == 0:
            row = (
                self._session.query(BotRunQueueModel)
                .filter(BotRunQueueModel.run_id == run_id)
                .first()
            )
            cur_status = row.status if row else "NOT_FOUND"
            log.warning(
                "[bot-run-queue:mark_done] run_id=%s worker=%s updated=0 cur_status=%s "
                "(expected RUNNING owned by worker, executor may have released/reclaimed)",
                run_id,
                worker_id,
                cur_status,
            )
        else:
            log.info(
                "[bot-run-queue:mark_done] run_id=%s worker=%s RUNNING->DONE",
                run_id,
                worker_id,
            )
        return affected

    @with_orm_session
    def force_done(self, run_id: str) -> int:
        """无论 PENDING/RUNNING 直接标记 DONE（超时终结用）。"""
        updated = (
            self._session.query(BotRunQueueModel)
            .filter(
                BotRunQueueModel.run_id == run_id,
                BotRunQueueModel.status.in_(("PENDING", "RUNNING")),
            )
            .update(
                {"status": "DONE", "gmt_modified": func.now()},
                synchronize_session=False,
            )
        )
        return int(updated)

    @with_orm_session
    def reset_stale_running(self, stale_seconds: int) -> int:
        """心跳过期的 RUNNING 工作项重置为 PENDING，供其他 Worker 重新认领。

        判活基于 ``last_heartbeat``（Worker 执行期间周期刷新），不与"最长
        响应时间"耦合。返回重置的行数。
        """
        threshold = datetime.now() - timedelta(seconds=stale_seconds)
        updated = (
            self._session.query(BotRunQueueModel)
            .filter(
                BotRunQueueModel.status == "RUNNING",
                BotRunQueueModel.env == get_current_env(),
                BotRunQueueModel.last_heartbeat.isnot(None),
                BotRunQueueModel.last_heartbeat < threshold,
            )
            .update(
                {
                    "status": "PENDING",
                    "assigned_worker": None,
                    "last_heartbeat": None,
                    "gmt_modified": func.now(),
                },
                synchronize_session=False,
            )
        )
        count = int(updated)
        if count:
            log.warning(
                "[bot-run-queue:reset_stale_running] reset %s stale RUNNING -> "
                "PENDING (stale_seconds=%s)",
                count,
                stale_seconds,
            )
        return count

    @with_orm_session
    def count_pending_by_bot(self, bot_id: str) -> int:
        """统计某 bot 的 PENDING 队列深度（供入口背压判断）。"""
        return int(
            self._session.query(BotRunQueueModel)
            .filter(
                BotRunQueueModel.bot_id == bot_id,
                BotRunQueueModel.status == "PENDING",
                BotRunQueueModel.env == get_current_env(),
            )
            .count()
        )

    @with_orm_session
    def count_running_by_bot(
        self, bot_id: str, lifecycle_stage: str | None = None
    ) -> int:
        """统计某 (bot, lifecycle_stage) 当前 RUNNING 在途数（供上限观测）。"""
        return self._count_running(bot_id, get_current_env(), lifecycle_stage)

    @with_orm_session
    def update_meta(self, run_id: str, updates: dict) -> bool:
        """合并更新队列工作项的 meta JSON 字段。

        读取当前 meta，用 ``updates`` 合并后写回。若行不存在返回 False。
        """
        row = (
            self._session.query(BotRunQueueModel)
            .filter(BotRunQueueModel.run_id == run_id)
            .first()
        )
        if row is None:
            return False
        current = {}
        if row.meta:
            try:
                current = json.loads(row.meta)
            except (json.JSONDecodeError, TypeError):
                current = {}
        current.update(updates)
        row.meta = json.dumps(current, ensure_ascii=False)
        row.gmt_modified = func.now()
        self._session.flush()
        return True

    @with_orm_session
    def request_abort(self, run_id: str) -> bool:
        """写入 abort 请求信号（meta 层）。返回是否成功写入。"""
        row = (
            self._session.query(BotRunQueueModel)
            .filter(BotRunQueueModel.run_id == run_id)
            .first()
        )
        if row is None:
            return False
        current = {}
        if row.meta:
            try:
                current = json.loads(row.meta)
            except (json.JSONDecodeError, TypeError):
                current = {}
        current["abort_requested"] = True
        row.meta = json.dumps(current, ensure_ascii=False)
        row.gmt_modified = func.now()
        self._session.flush()
        return True

    @with_orm_session
    def is_abort_requested(self, run_id: str) -> bool:
        """查询指定 run 是否已被请求 abort。"""
        row = (
            self._session.query(BotRunQueueModel)
            .filter(BotRunQueueModel.run_id == run_id)
            .first()
        )
        if row is None or not row.meta:
            return False
        try:
            meta = json.loads(row.meta)
        except (json.JSONDecodeError, TypeError):
            return False
        return bool(meta.get("abort_requested"))

    @with_orm_session
    def scan_timeout(self, limit: int = 200) -> list[BotRunQueueRecord]:
        """扫描 PENDING/RUNNING 中已超时的工作项。

        查询非终态行，在 Python 层解析 meta.timeout 判断是否超时
        （meta 是 JSON Text，跨数据库 JSON 函数兼容性差）。
        """
        env = get_current_env()
        rows = (
            self._session.query(BotRunQueueModel)
            .filter(
                BotRunQueueModel.status.in_(("PENDING", "RUNNING")),
                BotRunQueueModel.env == env,
            )
            .order_by(BotRunQueueModel.gmt_create.asc())
            .limit(limit)
            .all()
        )
        now = datetime.now()
        result: list[BotRunQueueRecord] = []
        for row in rows:
            meta = json.loads(row.meta) if row.meta else {}
            timeout = meta.get("timeout")
            if timeout is None or row.gmt_create is None:
                continue
            deadline = row.gmt_create + timedelta(seconds=float(timeout))
            if now > deadline:
                result.append(row.to_record())
        return result

    @with_orm_session
    def find_running_by_session(self, session_id: str) -> list[BotRunQueueRecord]:
        """按 session_id 查询所有未终结（PENDING/RUNNING）的工作项。"""
        if not session_id:
            return []
        rows = (
            self._session.query(BotRunQueueModel)
            .filter(
                BotRunQueueModel.session_id == session_id,
                BotRunQueueModel.status.in_(("PENDING", "RUNNING")),
                BotRunQueueModel.env == get_current_env(),
            )
            .order_by(BotRunQueueModel.gmt_create.asc())
            .all()
        )
        return [row.to_record() for row in rows]

    @with_orm_session
    def find_terminal_by_session(self, session_id: str) -> list[BotRunQueueRecord]:
        """按 session_id 查询所有已终结（DONE）的队列工作项。"""
        if not session_id:
            return []
        rows = (
            self._session.query(BotRunQueueModel)
            .filter(
                BotRunQueueModel.session_id == session_id,
                BotRunQueueModel.status == "DONE",
                BotRunQueueModel.env == get_current_env(),
            )
            .order_by(BotRunQueueModel.gmt_create.asc())
            .all()
        )
        return [row.to_record() for row in rows]

    @with_orm_session
    def find_running_by_bot_session(
        self, session_id: str, bot_id: str
    ) -> list[BotRunQueueRecord]:
        """按 (bot_id, session_id) 维度查询所有 RUNNING 的队列工作项。

        供 ``chat.abort`` 在群聊多 bot 共享同一 ``session_id`` 时精确定位目标 bot 的
        RUNNING run，避免误杀同 session 下其它 bot 的 run。``session_id`` 与
        ``bot_id`` 任一为空（首条消息入队前 session_id 可能为 NULL）时返回空，
        调用方按 best-effort 处理。PENDING 工作项不在此处命中，由
        ``_timeout_scan_once`` 超时路径兜底。
        """
        if not session_id or not bot_id:
            return []
        rows = (
            self._session.query(BotRunQueueModel)
            .filter(
                BotRunQueueModel.bot_id == bot_id,
                BotRunQueueModel.session_id == session_id,
                BotRunQueueModel.status == "RUNNING",
                BotRunQueueModel.env == get_current_env(),
            )
            .order_by(BotRunQueueModel.gmt_create.asc())
            .all()
        )
        return [row.to_record() for row in rows]

    @with_orm_session
    def find_terminal_by_bot_session(
        self, session_id: str, bot_id: str
    ) -> list[BotRunQueueRecord]:
        """按 (bot_id, session_id) 维度查询所有已终结（DONE）的队列工作项。

        用于 ``chat.abort`` 在群聊场景区分"该 bot 在该 session 下存在已终结记录"
        与"该 session 无该 bot 的任何 run 记录"：前者返回 410 ``run_terminated``，
        后者返回 200 ``{aborted: false}``。维度收窄到目标 bot，避免其它 bot 的
        终态记录影响判定。
        """
        if not session_id or not bot_id:
            return []
        rows = (
            self._session.query(BotRunQueueModel)
            .filter(
                BotRunQueueModel.bot_id == bot_id,
                BotRunQueueModel.session_id == session_id,
                BotRunQueueModel.status == "DONE",
                BotRunQueueModel.env == get_current_env(),
            )
            .order_by(BotRunQueueModel.gmt_create.asc())
            .all()
        )
        return [row.to_record() for row in rows]
