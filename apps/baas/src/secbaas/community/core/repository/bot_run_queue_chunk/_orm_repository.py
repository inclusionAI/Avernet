from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from secbaas.community.core.repository import OrmConnectionMixin, with_orm_session
from secbaas.community.core.repository.connector_write_guard import (
    neutralize_mysql_script_delimiter_trigger,
)
from secbaas.community.logger import get_logger

from ._orm_model import BotRunQueueChunkModel
from ._record import BotRunQueueChunkRecord

log = get_logger("orm")


class OrmBotRunQueueChunkRepository(OrmConnectionMixin):
    """baas_bot_run_queue_chunk ORM 仓库实现。"""

    def __init__(self, database) -> None:
        self._database = database

    @with_orm_session
    def insert_chunk(
        self,
        *,
        run_id: str,
        seq: int,
        chunk_type: str,
        content: str | None = None,
        metadata: str | None = None,
    ) -> bool:
        # 内容/元数据携带引擎流式自由文本；mysql-connector 预处理器对含
        # ``delimiter``+空白的语句文本有崩溃/静默改写缺陷（见
        # connector_write_guard 模块说明），入库前统一阻断，正常内容逐字节不变。
        row = BotRunQueueChunkModel(
            run_id=run_id,
            seq=seq,
            chunk_type=chunk_type,
            content=neutralize_mysql_script_delimiter_trigger(content),
            metadata_=neutralize_mysql_script_delimiter_trigger(metadata),
        )
        self._session.add(row)
        try:
            self._session.flush()
        except IntegrityError as exc:
            # (run_id, seq) conflicts are expected during read-allocate-write
            # races.  Roll this short transaction back and report the lost
            # insert so the caller can retry with the new maximum sequence.
            log.warning(
                "insert_chunk conflict run_id=%s seq=%s: %s",
                run_id,
                seq,
                exc.orig,
            )
            self._session.rollback()
            return False
        return True

    @with_orm_session
    def get_chunks_after(
        self, run_id: str, last_seq: int, *, limit: int = 50
    ) -> list[BotRunQueueChunkRecord]:
        rows = (
            self._session.query(BotRunQueueChunkModel)
            .filter(
                BotRunQueueChunkModel.run_id == run_id,
                BotRunQueueChunkModel.seq > last_seq,
            )
            .order_by(BotRunQueueChunkModel.seq.asc())
            .limit(limit)
            .all()
        )
        return [r.to_record() for r in rows]

    @with_orm_session
    def get_max_seq(self, run_id: str) -> int | None:
        result = (
            self._session.query(func.max(BotRunQueueChunkModel.seq))
            .filter(BotRunQueueChunkModel.run_id == run_id)
            .scalar()
        )
        return int(result) if result is not None else None

    @with_orm_session
    def delete_chunks_by_run(self, run_id: str) -> None:
        self._session.query(BotRunQueueChunkModel).filter(
            BotRunQueueChunkModel.run_id == run_id
        ).delete(synchronize_session=False)
