"""Publish repository ORM implementation."""

from dataclasses import asdict
from typing import Any

from secbaas.community.core.repository.publish_batch import PublishBatchModel
from secbaas.community.core.repository.publish_record import (
    PublishRecordExtraConfig,
    PublishRecordModel,
    is_cleanup_record,
)
from secbaas.community.logger import get_logger

from .. import OrmConnectionMixin, with_orm_session
from ._orm_model import PublishModel
from ._protocol import PublishRepository
from ._record import PublishRecord

log = get_logger("orm")


class OrmPublishRepository(OrmConnectionMixin, PublishRepository):
    def __init__(self, database) -> None:
        self._database = database

    @with_orm_session
    def insert_publish(
        self,
        *,
        tenant: str,
        env: str,
        domain: str,
        bot_id: int,
        publish_type: str,
        status: str,
        creator: str,
        modifier: str,
        name: str | None = None,
        description: str | None = None,
        publisher: str | None = None,
        replica_desired: int | None = None,
        batch_capacity: int | None = None,
        batch_number: int | None = None,
        cooldown_seconds: int | None = None,
        config_version: str | None = None,
        last_publish_id: int | None = None,
        changelog: str | None = None,
        extra_config: dict | None = None,
    ) -> int:
        log.info(
            "insert_publish: bot_id=%s, tenant=%s, env=%s, publish_type=%s",
            bot_id,
            tenant,
            env,
            publish_type,
        )
        import json

        row = PublishModel(
            tenant=tenant,
            env=env,
            domain=domain,
            bot_id=bot_id,
            publish_type=publish_type,
            name=name if name is not None else f"Publish-{publish_type}",
            description=description,
            publisher=publisher if publisher is not None else creator,
            replica_desired=replica_desired if replica_desired is not None else 1,
            batch_capacity=batch_capacity if batch_capacity is not None else 5,
            batch_number=batch_number if batch_number is not None else 1,
            cooldown_seconds=cooldown_seconds if cooldown_seconds is not None else 0,
            config_version=config_version,
            status=status,
            last_publish_id=last_publish_id,
            changelog=changelog,
            extra_config=json.dumps(extra_config, ensure_ascii=False)
            if extra_config
            else None,
            creator=creator,
            modifier=modifier,
            is_deleted=0,
        )
        self._session.add(row)
        self._session.flush()
        result = int(row.id)
        log.info("[publish:insert_publish] result: id=%s", result)
        return result

    @with_orm_session
    def get_by_id(self, publish_id: int, tenant: str, env: str) -> PublishRecord | None:
        log.info("get_by_id: publish_id=%s, tenant=%s, env=%s", publish_id, tenant, env)
        row = (
            self._session.query(PublishModel)
            .filter(
                PublishModel.id == publish_id,
                PublishModel.tenant == tenant,
                PublishModel.env == env,
                PublishModel.is_deleted == 0,
            )
            .first()
        )
        record = row.to_record() if row else None
        log.info("[publish:get_by_id] result: %s", record.id if record else "None")
        return record

    @with_orm_session
    def update_status(
        self,
        *,
        publish_id: int,
        tenant: str,
        env: str,
        status: str,
        modifier: str | None = None,
        expected_status: str | None = None,
    ) -> bool:
        log.info(
            "update_status: publish_id=%s, tenant=%s, env=%s, status=%s, expected_status=%s",
            publish_id,
            tenant,
            env,
            status,
            expected_status,
        )
        from sqlalchemy import func

        values = {"status": status, "gmt_modified": func.now()}
        if modifier is not None:
            values["modifier"] = modifier
        query = self._session.query(PublishModel).filter(
            PublishModel.id == publish_id,
            PublishModel.tenant == tenant,
            PublishModel.env == env,
            PublishModel.is_deleted == 0,
        )
        if expected_status is not None:
            query = query.filter(PublishModel.status == expected_status)
        updated = query.update(values, synchronize_session=False)
        result = int(updated) > 0
        log.info("[publish:update_status] result: %s", result)
        return result

    def _lock_failed_update(
        self, publish_id: int, tenant: str, env: str
    ) -> PublishModel | None:
        query_publish = self._session.query(PublishModel).filter(
            PublishModel.id == publish_id,
            PublishModel.tenant == tenant,
            PublishModel.env == env,
            PublishModel.is_deleted == 0,
            PublishModel.publish_type == "UPDATE",
            PublishModel.status == "FAILED",
        )
        row: PublishModel | None = query_publish.with_for_update().first()
        return row

    @staticmethod
    def _restore_update(
        publish: Any,
        records: list[PublishRecordModel],
        status: str,
        modifier: str,
    ) -> None:
        import json

        for row in records:
            config = dict(row.to_record().extra_config or {})
            config.pop("cleanup_reason", None)
            row.extra_config = json.dumps(config)
            row.result_status = "PENDING"
            row.result_message = None
            row.modifier = modifier
        config = dict(publish.to_record().extra_config or {})
        config.pop("failed_from_status", None)
        publish.extra_config = json.dumps(config)
        publish.status = status
        publish.modifier = modifier

    def _lock_retry_records(
        self, publish_id: int, tenant: str, env: str, expected_counts: dict[int, int]
    ) -> tuple[
        list[tuple[Any, PublishRecordExtraConfig, Any]], list[PublishRecordModel]
    ]:
        batches = (
            self._session.query(PublishBatchModel)
            .filter(
                PublishBatchModel.tenant == tenant,
                PublishBatchModel.env == env,
                PublishBatchModel.publish_id == publish_id,
                PublishBatchModel.is_deleted == 0,
            )
            .with_for_update()
            .all()
        )
        failed = {batch.id: batch for batch in batches if batch.status == "FAILED"}
        pending = {batch.id for batch in batches if batch.status == "PENDING"}
        records = (
            self._session.query(PublishRecordModel)
            .filter(
                PublishRecordModel.tenant == tenant,
                PublishRecordModel.env == env,
                PublishRecordModel.publish_id == publish_id,
                PublishRecordModel.is_deleted == 0,
                PublishRecordModel.result_status == "FAILED",
            )
            .with_for_update()
            .all()
        )
        cleanup = []
        claims = []
        for row in records:
            record = row.to_record()
            if is_cleanup_record(record):
                if row.batch_id in pending:
                    cleanup.append(row)
            elif row.id in expected_counts and row.batch_id in failed:
                state = PublishRecordExtraConfig(**(record.extra_config or {}))
                if state.publish_manual_retry_count == expected_counts[row.id]:
                    claims.append((row, state, failed[row.batch_id]))
        return claims, cleanup

    @with_orm_session
    def claim_failed_update(
        self,
        *,
        publish_id: int,
        tenant: str,
        env: str,
        modifier: str,
        attempt_started_at: str,
        expected_counts: dict[int, int],
    ) -> bool:
        """Claim the selected failed devices and reopen their UPDATE atomically."""
        import json

        if not expected_counts:
            return False
        publish = self._lock_failed_update(publish_id, tenant, env)
        if publish is None:
            return False
        newer = self._session.query(PublishModel.id).filter(
            PublishModel.tenant == tenant,
            PublishModel.env == env,
            PublishModel.is_deleted == 0,
            PublishModel.bot_id == publish.bot_id,
            PublishModel.id > publish_id,
            PublishModel.status.in_(("PENDING", "ACTIVE", "APPROVING", "SUCCESS")),
        )
        if newer.with_for_update().first() is not None:
            log.warning("claim_failed_update: superseded publish_id=%s", publish_id)
            return False

        claims, cleanup = self._lock_retry_records(
            publish_id, tenant, env, expected_counts
        )
        # Validate the entire selection before changing any row. An early False
        # commits the session, so partial writes here would strand devices.
        if len(claims) != len(expected_counts):
            log.info("claim_failed_update: stale selection publish_id=%s", publish_id)
            return False
        for row, state, batch in claims:
            attempt = state.manual_attempt(attempt_started_at, modifier)
            row.extra_config = json.dumps(asdict(attempt), ensure_ascii=False)
            row.result_status = "PROCESSING"
            row.result_message = None
            row.modifier = modifier
            batch.status = "RUNNING"
            batch.modifier = modifier
            batch.gmt_complete = None
            batch.error_message = None
        self._restore_update(publish, cleanup, "ACTIVE", modifier)
        log.info(
            "claim_failed_update: publish_id=%s claimed=%s requeued=%s",
            publish_id,
            len(claims),
            len(cleanup),
        )
        return True

    @with_orm_session
    def resume_failed_update(
        self,
        *,
        publish_id: int,
        tenant: str,
        env: str,
        modifier: str,
        status: str,
        record_ids: list[int],
    ) -> bool:
        """Restore the publish and its never-started records in one transaction."""
        publish = self._lock_failed_update(publish_id, tenant, env)
        if publish is None:
            return False
        query_records = self._session.query(PublishRecordModel).filter(
            PublishRecordModel.publish_id == publish_id,
            PublishRecordModel.tenant == tenant,
            PublishRecordModel.env == env,
            PublishRecordModel.is_deleted == 0,
            PublishRecordModel.id.in_(record_ids),
            PublishRecordModel.result_status == "FAILED",
        )
        records = query_records.with_for_update().all()
        if len(records) != len(record_ids):
            raise RuntimeError(
                f"UPDATE {publish_id} cleanup records changed during retry"
            )
        self._restore_update(publish, records, status, modifier)
        log.info(
            "resume_failed_update: publish_id=%s requeued=%s", publish_id, len(records)
        )
        return True

    @with_orm_session
    def update_publish(
        self,
        *,
        publish_id: int,
        tenant: str,
        env: str,
        extra_config: dict | None = None,
        modifier: str | None = None,
    ) -> int:
        log.info(
            "update_publish: publish_id=%s, tenant=%s, env=%s", publish_id, tenant, env
        )
        from sqlalchemy import func

        values: dict = {"gmt_modified": func.now()}
        if extra_config is not None:
            import json

            values["extra_config"] = json.dumps(extra_config, ensure_ascii=False)
        if modifier is not None:
            values["modifier"] = modifier
        if len(values) <= 1:
            return 0
        result = (
            self._session.query(PublishModel)
            .filter(
                PublishModel.id == publish_id,
                PublishModel.tenant == tenant,
                PublishModel.env == env,
                PublishModel.is_deleted == 0,
            )
            .update(values, synchronize_session=False)
        )
        result = int(result)
        log.info("[publish:update_publish] result: %s rows", result)
        return result

    @with_orm_session
    def list_by_bot_id(self, bot_id: int, tenant: str, env: str) -> list[PublishRecord]:
        log.info("list_by_bot_id: bot_id=%s, tenant=%s, env=%s", bot_id, tenant, env)
        rows = (
            self._session.query(PublishModel)
            .filter(
                PublishModel.bot_id == bot_id,
                PublishModel.tenant == tenant,
                PublishModel.env == env,
                PublishModel.is_deleted == 0,
            )
            .order_by(PublishModel.id.desc())
            .all()
        )
        items = [r.to_record() for r in rows]
        log.info("[publish:list_by_bot_id] result: %s rows", len(items))
        return items

    @with_orm_session
    def get_active_by_bot_id(
        self, bot_id: int, tenant: str, env: str
    ) -> PublishRecord | None:
        log.info(
            "get_active_by_bot_id: bot_id=%s, tenant=%s, env=%s", bot_id, tenant, env
        )
        row = (
            self._session.query(PublishModel)
            .filter(
                PublishModel.bot_id == bot_id,
                PublishModel.tenant == tenant,
                PublishModel.env == env,
                PublishModel.status.notin_(
                    ["SUCCESS", "FAILED", "REJECTED", "REVOKED"]
                ),
                PublishModel.is_deleted == 0,
            )
            .order_by(PublishModel.id.desc())
            .first()
        )
        record = row.to_record() if row else None
        log.info(
            "[publish:get_active_by_bot_id] result: %s", record.id if record else "None"
        )
        return record

    @with_orm_session
    def list_active_by_bot_ids(
        self, bot_ids: list[int], tenant: str, env: str
    ) -> list[PublishRecord]:
        log.info(
            "list_active_by_bot_ids: bot_ids=%s, tenant=%s, env=%s",
            bot_ids,
            tenant,
            env,
        )
        if not bot_ids:
            log.info("[publish:list_active_by_bot_ids] result: 0 rows")
            return []
        rows = (
            self._session.query(PublishModel)
            .filter(
                PublishModel.bot_id.in_(bot_ids),
                PublishModel.tenant == tenant,
                PublishModel.env == env,
                PublishModel.status.notin_(
                    ["SUCCESS", "FAILED", "REJECTED", "REVOKED"]
                ),
                PublishModel.is_deleted == 0,
            )
            .order_by(PublishModel.id.desc())
            .all()
        )
        items = [r.to_record() for r in rows]
        log.info("[publish:list_active_by_bot_ids] result: %s rows", len(items))
        return items

    @with_orm_session
    def soft_delete(
        self, *, publish_id: int, tenant: str, env: str, modifier: str
    ) -> None:
        log.info(
            "soft_delete: publish_id=%s, tenant=%s, env=%s", publish_id, tenant, env
        )
        from sqlalchemy import func

        row = (
            self._session.query(PublishModel)
            .filter(
                PublishModel.id == publish_id,
                PublishModel.tenant == tenant,
                PublishModel.env == env,
                PublishModel.is_deleted == 0,
            )
            .first()
        )
        if row is None:
            log.info("[publish:soft_delete] result: not found")
            return
        self._session.query(PublishModel).filter(
            PublishModel.id == publish_id,
            PublishModel.tenant == tenant,
            PublishModel.env == env,
            PublishModel.is_deleted == 0,
        ).update(
            {
                "is_deleted": publish_id,
                "modifier": modifier,
                "gmt_modified": func.now(),
            },
            synchronize_session=False,
        )
        log.info("[publish:soft_delete] result: done")
