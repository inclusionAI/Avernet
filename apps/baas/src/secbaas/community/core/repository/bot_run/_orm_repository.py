import json
from typing import Any

from secbaas.community.core.repository import OrmConnectionMixin, with_orm_session
from secbaas.community.core.repository.connector_write_guard import (
    neutralize_mysql_script_delimiter_trigger,
)
from secbaas.community.logger import get_logger

from ._orm_model import BotRunModel
from ._protocol import BotRunRepository
from ._record import BotRunRecord

log = get_logger("orm")
_ERROR_CODE_MAX_BYTES = 65_535  # MySQL/MariaDB TEXT capacity.


def _storable_error_code(code: str | None) -> str | None:
    # 以下为安全注释COSEC：拒绝无法存储的原码，避免影响失败状态落库；不截断或记录原码。
    if (
        not isinstance(code, str)
        or len(code) > _ERROR_CODE_MAX_BYTES
        or not code.strip()
    ):
        return None
    try:
        return code if len(code.encode("utf-8")) <= _ERROR_CODE_MAX_BYTES else None
    except UnicodeEncodeError:
        return None


class OrmBotRunRepository(OrmConnectionMixin, BotRunRepository):
    def __init__(self, database) -> None:
        self._database = database

    @with_orm_session
    def insert_run(
        self,
        *,
        run_id: str,
        bot_id: str,
        api_key_prefix: str,
        message_long: str,
        metadata: dict[str, Any] | None,
    ) -> str:
        log.info(
            "insert_run: run_id=%s, bot_id=%s, api_key_prefix=%s",
            run_id,
            bot_id,
            api_key_prefix,
        )
        # message/metadata 携带用户自由文本；mysql-connector 预处理器对含
        # ``delimiter``+空白的语句文本有崩溃/静默改写缺陷（见
        # connector_write_guard 模块说明），入库前统一阻断，正常内容逐字节不变。
        safe_message_long = neutralize_mysql_script_delimiter_trigger(message_long)
        row = BotRunModel(
            run_id=run_id,
            bot_id=bot_id,
            api_key_prefix=api_key_prefix,
            message=safe_message_long[:256] if safe_message_long else "",
            message_long=safe_message_long,
            metadata_=neutralize_mysql_script_delimiter_trigger(
                json.dumps(metadata, ensure_ascii=False) if metadata else None
            ),
            status="PENDING",
        )
        self._session.add(row)
        self._session.flush()
        log.info("[bot-run:insert_run] result: run_id=%s", run_id)
        return run_id

    @with_orm_session
    def get_by_run_id(self, run_id: str) -> BotRunRecord | None:
        log.info("get_by_run_id: run_id=%s", run_id)
        row = (
            self._session.query(BotRunModel)
            .filter(BotRunModel.run_id == run_id)
            .first()
        )
        record = row.to_record() if row else None
        log.info("[bot-run:get_by_run_id] result: %s", record.id if record else "None")
        return record

    @with_orm_session
    def update_status(self, run_id: str, status: str) -> None:
        log.info("update_status: run_id=%s, status=%s", run_id, status)
        from sqlalchemy import func

        self._session.query(BotRunModel).filter(BotRunModel.run_id == run_id).update(
            {"status": status, "error_code": None, "gmt_modified": func.now()},
            synchronize_session=False,
        )
        log.info("[bot-run:update_status] result: done")

    @with_orm_session
    def mark_running(self, run_id: str) -> bool:
        log.info("mark_running: run_id=%s", run_id)
        from sqlalchemy import func

        updated = (
            self._session.query(BotRunModel)
            .filter(
                BotRunModel.run_id == run_id,
                BotRunModel.status.in_(("PENDING", "RUNNING")),
            )
            .update(
                {"status": "RUNNING", "error_code": None, "gmt_modified": func.now()},
                synchronize_session=False,
            )
        )
        log.info("[bot-run:mark_running] result: updated=%s", updated)
        return updated > 0

    @with_orm_session
    def update_result(
        self,
        run_id: str,
        content_long: str,
        extra: dict[str, Any] | None,
    ) -> None:
        log.info("update_result: run_id=%s", run_id)
        from sqlalchemy import func

        safe_content = neutralize_mysql_script_delimiter_trigger(content_long)
        updated = (
            self._session.query(BotRunModel)
            .filter(
                BotRunModel.run_id == run_id,
                BotRunModel.status.in_(("PENDING", "RUNNING")),
            )
            .update(
                {
                    "status": "COMPLETED",
                    "error_code": None,
                    # 终态结果与流式 chunk 同源，同样做 connector 触发词阻断；
                    # 无触发词时逐字节不变（见 connector_write_guard 说明）。
                    "result_content": safe_content[:256] if safe_content else "",
                    "result_content_long": safe_content,
                    "result_extra": neutralize_mysql_script_delimiter_trigger(
                        json.dumps(extra, ensure_ascii=False) if extra else None
                    ),
                    "completed_at": func.now(),
                    "gmt_modified": func.now(),
                },
                synchronize_session=False,
            )
        )
        if updated == 0:
            log.warning(
                "[bot-run:update_result] skipped (already terminal) run_id=%s", run_id
            )
        else:
            log.info("[bot-run:update_result] result: done")

    @with_orm_session
    def update_error(
        self,
        run_id: str,
        error: str,
        *,
        error_code: str | None = None,
    ) -> None:
        log.info("update_error: run_id=%s", run_id)
        from sqlalchemy import func

        updated = (
            self._session.query(BotRunModel)
            .filter(
                BotRunModel.run_id == run_id,
                BotRunModel.status.in_(("PENDING", "RUNNING")),
            )
            .update(
                {
                    "status": "FAILED",
                    # error 可携带内容摘录，同样做 connector 触发词阻断（见
                    # connector_write_guard 模块说明）。
                    "error": neutralize_mysql_script_delimiter_trigger(error),
                    "error_code": _storable_error_code(error_code),
                    "completed_at": func.now(),
                    "gmt_modified": func.now(),
                },
                synchronize_session=False,
            )
        )
        if updated == 0:
            log.warning(
                "[bot-run:update_error] skipped (already terminal) run_id=%s", run_id
            )
        else:
            log.info("[bot-run:update_error] result: done")

    @with_orm_session
    def update_aborted(self, run_id: str, reason: str) -> None:
        log.info("update_aborted: run_id=%s", run_id)
        from sqlalchemy import func

        updated = (
            self._session.query(BotRunModel)
            .filter(
                BotRunModel.run_id == run_id,
                BotRunModel.status.in_(("PENDING", "RUNNING")),
            )
            .update(
                {
                    "status": "ABORTED",
                    "error_code": None,
                    # reason 可携带内容摘录，同样做 connector 触发词阻断。
                    "error": neutralize_mysql_script_delimiter_trigger(reason),
                    "completed_at": func.now(),
                    "gmt_modified": func.now(),
                },
                synchronize_session=False,
            )
        )
        if updated == 0:
            log.warning(
                "[bot-run:update_aborted] skipped (already terminal) run_id=%s", run_id
            )
        else:
            log.info("[bot-run:update_aborted] result: done")

    @with_orm_session
    def begin_abort(self, run_id: str, reason: str) -> None:
        log.info("begin_abort: run_id=%s", run_id)
        from sqlalchemy import func

        row = (
            self._session.query(BotRunModel)
            .filter(
                BotRunModel.run_id == run_id,
                BotRunModel.status.in_(("PENDING", "RUNNING")),
            )
            .with_for_update()
            .first()
        )
        if row is None:
            return
        extra = json.loads(row.result_extra) if row.result_extra else {}
        # RUNNING is published only inside execution, after session serialization.
        # Persist ownership together with ABORTED so a restarted notifier can retry.
        extra["abort_requires_engine"] = row.status == "RUNNING"
        updated = (
            self._session.query(BotRunModel)
            .filter(
                BotRunModel.run_id == run_id,
                BotRunModel.status == row.status,
            )
            .update(
                {
                    "status": "ABORTED",
                    "result_extra": json.dumps(extra, ensure_ascii=False),
                    "error_code": None,
                    # 与 update_aborted 同口径：reason 走 connector 触发词阻断。
                    "error": neutralize_mysql_script_delimiter_trigger(reason),
                    "completed_at": func.now(),
                    "gmt_modified": func.now(),
                },
                synchronize_session=False,
            )
        )
        if updated == 0:
            log.warning(
                "[bot-run:update_aborted] skipped (already terminal) run_id=%s", run_id
            )
        else:
            log.info("[bot-run:update_aborted] result: done")

    @with_orm_session
    def mark_abort_dispatched(self, run_id: str) -> None:
        row = (
            self._session.query(BotRunModel)
            .filter(BotRunModel.run_id == run_id, BotRunModel.status == "ABORTED")
            .with_for_update()
            .first()
        )
        if row is None:
            return
        extra = json.loads(row.result_extra) if row.result_extra else {}
        extra["abort_dispatched"] = True
        row.result_extra = json.dumps(extra, ensure_ascii=False)

    @with_orm_session
    def update_timeout(self, run_id: str, error: str) -> None:
        log.info("update_timeout: run_id=%s", run_id)
        from sqlalchemy import func

        updated = (
            self._session.query(BotRunModel)
            .filter(
                BotRunModel.run_id == run_id,
                BotRunModel.status.in_(("PENDING", "RUNNING")),
            )
            .update(
                {
                    "status": "TIME_OUT",
                    "error_code": None,
                    # error 可携带内容摘录，同样做 connector 触发词阻断。
                    "error": neutralize_mysql_script_delimiter_trigger(error),
                    "completed_at": func.now(),
                    "gmt_modified": func.now(),
                },
                synchronize_session=False,
            )
        )
        if updated == 0:
            log.warning(
                "[bot-run:update_timeout] skipped (already terminal) run_id=%s", run_id
            )
        else:
            log.info("[bot-run:update_timeout] result: done")

    @with_orm_session
    def update_rate_limit(
        self,
        run_id: str,
        error: str,
        *,
        error_code: str | None = None,
    ) -> None:
        log.info("update_rate_limit: run_id=%s", run_id)
        from sqlalchemy import func

        updated = (
            self._session.query(BotRunModel)
            .filter(
                BotRunModel.run_id == run_id,
                BotRunModel.status.in_(("PENDING", "RUNNING")),
            )
            .update(
                {
                    "status": "RATE_LIMIT",
                    # error 可携带内容摘录，同样做 connector 触发词阻断。
                    "error": neutralize_mysql_script_delimiter_trigger(error),
                    "error_code": _storable_error_code(error_code),
                    "completed_at": func.now(),
                    "gmt_modified": func.now(),
                },
                synchronize_session=False,
            )
        )
        if updated == 0:
            log.warning(
                "[bot-run:update_rate_limit] skipped (already terminal) run_id=%s",
                run_id,
            )
        else:
            log.info("[bot-run:update_rate_limit] result: done")

    @with_orm_session
    def update_session_id(self, run_id: str, session_id: str) -> None:
        log.info("update_session_id: run_id=%s, session_id=%s", run_id, session_id)
        from sqlalchemy import func

        row = (
            self._session.query(BotRunModel)
            .filter(BotRunModel.run_id == run_id)
            .first()
        )
        if row is None:
            log.warning("update_session_id: run_id=%s not found", run_id)
            return

        # Merge session_id into result_extra JSON
        existing_extra: dict[str, Any] = {}
        if row.result_extra:
            try:
                existing_extra = json.loads(row.result_extra)
            except (json.JSONDecodeError, TypeError):
                existing_extra = {}
        existing_extra["session_id"] = session_id

        self._session.query(BotRunModel).filter(BotRunModel.run_id == run_id).update(
            {
                "result_extra": json.dumps(existing_extra, ensure_ascii=False),
                "gmt_modified": func.now(),
            },
            synchronize_session=False,
        )
        log.info("[bot-run:update_session_id] result: done")
