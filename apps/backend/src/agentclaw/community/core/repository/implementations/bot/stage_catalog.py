"""Database-side stage predicates and bounded display-safe publication reads."""

from typing import Any, Sequence

from sqlalchemy import BigInteger, String, and_, case, cast, func, or_, select
from sqlalchemy.orm import Query, Session, aliased

from agentclaw.community.core.devices.repository.models import EntityDeviceBinding
from agentclaw.community.core.engine_runtime.stage import require_known_stage
from agentclaw.community.core.service_bot.repository.models import BotPublishModel, PublishStatus
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.utils.env_utils import get_current_env

logger = get_logger()


def _latest_id(source_pk, status: str, env: str, correlate):
    """Same exact identity and deterministic order as runtime stage selection."""
    latest = aliased(BotPublishModel)
    return select(latest.id).where(
        latest.source_bot_pk == source_pk, latest.env == env, latest.status == status,
    ).order_by(latest.gmt_create.desc(), latest.id.desc()).limit(1).correlate(correlate).scalar_subquery()


def _binding_projection(session: Session, ext, stage: str):
    """Extract just an ID in SQL, guarding malformed JSON and scalar types.

    SQLite and MySQL/OceanBase expose different JSON scalar/type conventions.
    Accept integer IDs and decimal strings, never prefix-cast malformed strings.
    """
    document = func.coalesce(func.nullif(ext, ""), "{}")
    valid_json = func.json_valid(document) == 1
    safe_document = case((valid_json, document), else_="{}")
    path = f"$.binding.{stage}"
    extracted = func.json_extract(safe_document, path)
    if session.get_bind().dialect.name == "sqlite":
        scalar = extracted
        supported_type = func.json_type(safe_document, path).in_(("integer", "text"))
    else:
        scalar = func.json_unquote(extracted)
        supported_type = func.json_type(extracted).in_(("INTEGER", "STRING"))
    decimal = func.trim(cast(scalar, String))
    numeric = and_(supported_type, decimal.regexp_match(r"^[+]?[0-9]+$"))
    # Keep CAST inside CASE so invalid values do not reach strict conversion.
    identifier = case((numeric, cast(decimal, BigInteger)), else_=None)
    positive_id = case((identifier > 0, identifier), else_=None)
    malformed = or_(~valid_json, and_(extracted.is_not(None), positive_id.is_(None)))
    return positive_id, malformed


def _binding_released(binding, env: str):
    return select(1).where(
        EntityDeviceBinding.id == binding, EntityDeviceBinding.env == env,
        EntityDeviceBinding.status == "RELEASED",
    ).exists()


def _published_available(session: Session, model, stage: str, *, retained: bool = False):
    record = aliased(BotPublishModel)
    env = get_current_env()
    status = PublishStatus.SUCCESS.value if stage == "online" or retained else PublishStatus.VALIDATING.value
    binding, _ = _binding_projection(session, record.ext, stage)
    predicates = [
        record.source_bot_pk == model.id, record.env == env, record.status == status,
        record.id == _latest_id(model.id, status, env, model), binding.is_not(None),
    ]
    if stage == "online":
        predicates.append(~_binding_released(binding, env))
    if retained:
        predicates.append(select(1).where(
            EntityDeviceBinding.id == binding, EntityDeviceBinding.env == env,
            EntityDeviceBinding.status == "ACTIVE",
        ).correlate(record).exists())
    return select(1).where(*predicates).correlate(model).exists()


def apply_stage_filter(session: Session, query: Query, model: type[BotModel], stage: str) -> Query:
    """Filter before COUNT/LIMIT without materializing candidate Bots/history."""
    require_known_stage(stage)
    other_kind = or_(model.bot_type.is_(None), model.bot_type != "service")
    if stage == "draft":
        available = model.binding_id > 0
    elif stage == "online":
        available = _published_available(session, model, stage)
    else:
        validating_exists = select(1).where(
            BotPublishModel.source_bot_pk == model.id,
            BotPublishModel.env == get_current_env(),
            BotPublishModel.status == PublishStatus.VALIDATING.value,
        ).correlate(model).exists()
        available = or_(
            _published_available(session, model, stage),
            and_(~validating_exists, _published_available(session, model, stage, retained=True)),
        )
    return query.filter(or_(other_kind, available))


def stage_views(session: Session, bots: list[BotModel]) -> dict[int, dict[str, Any]]:
    """Project at most one latest-success row per service Bot on this page.

    Bad data only makes its own Bot unavailable, never falls back to an older
    release, and never leaks raw configuration into responses or diagnostics.
    """
    ids = [bot.id for bot in bots if bot.bot_type == "service"]
    if not ids:
        return {}
    env = get_current_env()
    binding, malformed = _binding_projection(session, BotPublishModel.ext, "online")
    rows = session.query(
        BotPublishModel.id, BotPublishModel.source_bot_pk, BotPublishModel.version,
        binding.label("online_binding"), malformed.label("malformed"),
        _binding_released(binding, env).label("released"),
    ).filter(
        BotPublishModel.source_bot_pk.in_(ids), BotPublishModel.env == env,
        BotPublishModel.status == PublishStatus.SUCCESS.value,
        BotPublishModel.id == _latest_id(
            BotPublishModel.source_bot_pk, PublishStatus.SUCCESS.value, env, BotPublishModel,
        ),
    ).all()
    views = {}
    for row in rows:
        if row.malformed:
            logger.warning("stage catalog invalid publication binding bot_pk=%s publish_id=%s", row.source_bot_pk, row.id)
        online = row.online_binding is not None and not row.released
        views[row.source_bot_pk] = {
            "online_available": online, "live_version": row.version if online else None,
        }
    return views


def attach_stage_metadata(session: Session, bots: list[BotModel]) -> list[dict[str, Any]]:
    views = stage_views(session, bots)
    return [{
        **bot.to_dict(),
        "online_available": views.get(bot.id, {}).get("online_available", False) if bot.bot_type == "service" else None,
        "live_version": views.get(bot.id, {}).get("live_version"),
        "conversation_stage": "online" if bot.bot_type == "service" else "draft",
    } for bot in bots]


def resolve_classification_stages(
    session: Session, bot_pks: Sequence[int]
) -> dict[int, str]:
    """The current effective stage of each Bot, for classification surfaces.

    Same runtime-identity rule as ``engine_runtime.published_stage_record``
    (and so with cron's targeting and the relay's device resolution), reduced
    to the one value a group member list is allowed to see, by precedence
    ``online > verify > draft``:

    - ``online`` — the newest SUCCESS record carries a valid
      ``ext.binding.online``.
    - ``verify`` — the newest VALIDATING record carries a valid
      ``ext.binding.verify``; with nothing validating, the newest SUCCESS
      record's verify binding still counts while its device row is ACTIVE
      (the pre-prod runtime promotion leaves behind, "retained verify").
    - ``draft`` — anything else, including a service Bot without any publish
      record. Bad data keeps its own Bot at the lower stage and never leaks
      raw configuration into responses or diagnostics.

    Bounded by ``bot_pks``: two single IN queries (newest SUCCESS and newest
    VALIDATING per Bot) plus at most one ACTIVE-check query for the retained
    candidates. A caller that only needs "is it online" should keep using
    ``stage_views``; this resolver exists because classification answers the
    three-way question.
    """
    pks: list[int] = [int(pk) for pk in dict.fromkeys(bot_pks) if pk]
    if not pks:
        return {}
    env = get_current_env()

    online_binding, malformed_online = _binding_projection(session, BotPublishModel.ext, "online")
    success_verify, malformed_success_verify = _binding_projection(session, BotPublishModel.ext, "verify")
    success_rows = session.query(
        BotPublishModel.id, BotPublishModel.source_bot_pk,
        online_binding.label("online_binding"), success_verify.label("verify_binding"),
        malformed_online.label("malformed_online"), malformed_success_verify.label("malformed_verify"),
    ).filter(
        BotPublishModel.source_bot_pk.in_(pks), BotPublishModel.env == env,
        BotPublishModel.status == PublishStatus.SUCCESS.value,
        BotPublishModel.id == _latest_id(
            BotPublishModel.source_bot_pk, PublishStatus.SUCCESS.value, env, BotPublishModel,
        ),
    ).all()

    validating_verify, malformed_validating = _binding_projection(session, BotPublishModel.ext, "verify")
    validating_rows = session.query(
        BotPublishModel.id, BotPublishModel.source_bot_pk,
        validating_verify.label("verify_binding"), malformed_validating.label("malformed"),
    ).filter(
        BotPublishModel.source_bot_pk.in_(pks), BotPublishModel.env == env,
        BotPublishModel.status == PublishStatus.VALIDATING.value,
        BotPublishModel.id == _latest_id(
            BotPublishModel.source_bot_pk, PublishStatus.VALIDATING.value, env, BotPublishModel,
        ),
    ).all()

    stages = {pk: "draft" for pk in pks}
    online_pks: set[int] = set()
    verifying_pks: set[int] = set()
    retained_candidates: dict[int, int] = {}
    validating_exists = {row.source_bot_pk for row in validating_rows}

    for row in validating_rows:
        if row.malformed:
            logger.warning("stage catalog invalid publication binding bot_pk=%s publish_id=%s", row.source_bot_pk, row.id)
            continue
        if row.verify_binding is not None:
            verifying_pks.add(row.source_bot_pk)

    for row in success_rows:
        if row.malformed_online or row.malformed_verify:
            logger.warning("stage catalog invalid publication binding bot_pk=%s publish_id=%s", row.source_bot_pk, row.id)
        if not row.malformed_online and row.online_binding is not None:
            online_pks.add(row.source_bot_pk)
        # Retained verify only applies when the whole VALIDATING shelf is
        # empty for this Bot — a validating row (bound or not) means the
        # newest pre-prod release is the verify runtime, and the retained
        # check must not answer for it.
        elif (
            row.source_bot_pk not in validating_exists
            and not row.malformed_verify and row.verify_binding is not None
        ):
            retained_candidates[row.source_bot_pk] = row.verify_binding

    if retained_candidates:
        active_ids = {
            row[0] for row in session.query(EntityDeviceBinding.id).filter(
                EntityDeviceBinding.id.in_(list(retained_candidates.values())),
                EntityDeviceBinding.env == env,
                EntityDeviceBinding.status == "ACTIVE",
            ).all()
        }
        verifying_pks.update(pk for pk, bind_id in retained_candidates.items() if bind_id in active_ids)

    for pk in verifying_pks:
        stages[pk] = "verify"
    for pk in online_pks:
        stages[pk] = "online"
    return stages
