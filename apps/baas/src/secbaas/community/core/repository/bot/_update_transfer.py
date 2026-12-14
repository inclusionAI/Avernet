"""Guard UPDATE ownership changes inside the caller's ORM transaction."""

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from secbaas.community.core.repository.publish import PublishModel
from secbaas.community.logger import get_logger

from ._orm_model import BotModel

log = get_logger("orm")


def switch_update_bots(
    session: Session,
    old_bot_id: int,
    new_bot_id: int,
    tenant: str,
    env: str,
    modifier: str,
    publish_id: int | None,
) -> None:
    scope = (BotModel.tenant == tenant, BotModel.env == env)
    source = session.query(BotModel).filter(
        *scope,
        BotModel.id == old_bot_id,
        BotModel.is_deleted == 0,
        BotModel.status.in_(("ACTIVE", "STOPPED", "FAILED")),
    )
    uuid = source.with_entities(BotModel.bot_uuid).with_for_update().scalar()
    if not uuid:
        raise RuntimeError(f"UPDATE source {old_bot_id} is no longer eligible")

    target = session.query(BotModel).filter(
        *scope,
        BotModel.id == new_bot_id,
        BotModel.bot_uuid == uuid,
        BotModel.status == "PENDING",
    )
    if publish_id is not None:
        # Reclaim the PENDING slot first. Its unique key prevents a retry from
        # superseding a newer live clone, even if it was created concurrently.
        try:
            restored = target.filter(BotModel.is_deleted == new_bot_id).update(
                {"modifier": modifier, "is_deleted": 0}, synchronize_session=False
            )
        except IntegrityError as exc:
            raise RuntimeError(
                f"UPDATE {publish_id} cannot reclaim PENDING bot {new_bot_id}"
            ) from exc
        log.info(
            "UPDATE publish_id=%s target=%s restored=%s",
            publish_id,
            new_bot_id,
            restored,
        )

    retired = source.update(
        {"modifier": modifier, "status": "RELEASED", "is_deleted": old_bot_id},
        synchronize_session=False,
    )
    if retired != 1:
        raise RuntimeError(f"UPDATE could not retire source {old_bot_id}")
    activated = target.filter(BotModel.is_deleted == 0).update(
        {"modifier": modifier, "status": "ACTIVE"}, synchronize_session=False
    )
    if activated != 1:
        raise RuntimeError(f"UPDATE could not activate target {new_bot_id}")


def finish_update_publish(
    session: Session,
    publish_id: int,
    old_bot_id: int,
    new_bot_id: int,
    tenant: str,
    env: str,
    modifier: str,
) -> None:
    publish = session.query(PublishModel).filter(
        PublishModel.id == publish_id,
        PublishModel.bot_id == old_bot_id,
        PublishModel.publish_type == "UPDATE",
        PublishModel.tenant == tenant,
        PublishModel.env == env,
        PublishModel.is_deleted == 0,
        PublishModel.status.in_(("PENDING", "ACTIVE", "APPROVING")),
    )
    row = publish.with_for_update().first()
    if row is None or row.to_record().extra_config.get("target_bot_id") != new_bot_id:
        raise RuntimeError(
            f"UPDATE publish {publish_id} cannot activate target {new_bot_id}"
        )
    updated = publish.update(
        {"status": "SUCCESS", "modifier": modifier, "gmt_modified": func.now()},
        synchronize_session=False,
    )
    if updated != 1:
        raise RuntimeError(f"UPDATE publish {publish_id} could not be completed")
