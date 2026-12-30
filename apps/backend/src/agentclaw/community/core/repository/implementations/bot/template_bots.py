import json
from typing import Any

from injector import inject
from sqlalchemy import (
    BigInteger,
    SQLColumnExpression,
    String,
    and_,
    case,
    cast,
    exists,
    func,
    literal,
    or_,
    select,
    union_all,
)
from sqlalchemy.orm import Session
from sqlalchemy.sql import ColumnElement, Subquery

from agentclaw.community.core.bot_management.repository.models import TemplateModel
from agentclaw.community.core.devices.repository.models import EntityDeviceBinding
from agentclaw.community.core.repository.implementations.bot.stage_catalog import (
    _binding_projection,
    _latest_id,
)
from agentclaw.community.core.repository.protocols.bot.template_bots import (
    TemplateBotRepositoryProtocol,
)
from agentclaw.community.core.service_bot.repository.models import BotPublishModel
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env


def _json_text(session: Session, document: SQLColumnExpression[str], path: str) -> ColumnElement[str]:
    safe = case((func.json_valid(document) == 1, document), else_='{}')
    extracted = func.json_extract(safe, path)
    if session.get_bind().dialect.name == 'sqlite':
        return case((func.json_type(safe, path) == 'text', extracted), else_=None)
    return case((func.json_type(extracted) == 'STRING', func.json_unquote(extracted)), else_=None)


def _version_id(
    session: Session,
    document: SQLColumnExpression[str],
    path: str = '$.template_version_id',
) -> ColumnElement[int]:
    safe = case((func.json_valid(document) == 1, document), else_='{}')
    extracted = func.json_extract(safe, path)
    if session.get_bind().dialect.name != 'sqlite':
        extracted = func.json_unquote(extracted)
    decimal = cast(extracted, String)
    return case((decimal.regexp_match(r'^[0-9]{1,15}$'), cast(decimal, BigInteger)), else_=None)


_KNOWN_STAGES = ('draft', 'online', 'prestable')
_QUERY_RESULT_KEYS = (
    'bot_id',
    'owner_id',
    'owner_name',
    'bot_name',
    'engine',
    'bot_type',
    'env',
    'status',
    'stage',
    'publication_id',
    'template_version_id',
    'template_version',
    'template_status',
)


class TemplateBotRepository(TemplateBotRepositoryProtocol):
    @inject
    def __init__(self, db: DatabasePlugin) -> None:
        self.db = db

    def _scope(self, session: Session, template_key: str) -> ColumnElement[bool]:
        return and_(
            BotModel.is_delete == 0,
            BotModel.env == get_current_env(),
            BotModel.avernet_tenant == get_current_avernet_tenant(),
            _json_text(session, TemplateModel.ext, '$.template_key') == template_key,
        )

    def _numbered_query(
        self,
        session: Session,
        *,
        template_key: str,
        search: str,
        stage: str,
        outdated_before: int | None,
    ) -> Subquery:
        env = get_current_env()
        version_id_expr = _version_id(session, TemplateModel.ext)
        base_filters: list[ColumnElement[bool]] = [
            self._scope(session, template_key),
            BotModel.status.in_(('ACTIVE', 'FAILED')),
        ]
        if search:
            base_filters.append(or_(
                *(getattr(BotModel, key).contains(search, autoescape=True)
                  for key in ('bot_id', 'bot_name', 'owner_id', 'owner_name'))
            ))
        if outdated_before is not None:
            base_filters.append(version_id_expr < outdated_before)

        common_prefix = (
            BotModel.bot_id,
            BotModel.owner_id,
            BotModel.owner_name,
            BotModel.bot_name,
            BotModel.active_engine.label('engine'),
            BotModel.bot_type,
            BotModel.env,
            BotModel.status,
        )
        common_suffix = (
            version_id_expr.label('template_version_id'),
            _json_text(session, TemplateModel.ext, '$.template_version').label('template_version'),
            _json_text(session, TemplateModel.ext, '$.bot_template_config.status').label('template_status'),
        )

        if stage == 'draft':
            stage_expr = literal('draft')
            pub_id_expr: ColumnElement[Any] = cast(literal(None), BigInteger)
            ordering: tuple[Any, ...] = (BotModel.owner_id, BotModel.bot_id)
            return (
                select(
                    *common_prefix,
                    stage_expr.label('stage'),
                    pub_id_expr.label('publication_id'),
                    *common_suffix,
                    func.row_number().over(order_by=ordering).label('row_no'),
                    func.count().over().label('total'),
                )
                .select_from(BotModel)
                .join(TemplateModel, TemplateModel.bot_id == BotModel.bot_id)
                .where(*base_filters)
                .subquery()
            )

        if stage == 'online':
            latest_online = _latest_id(BotModel.id, 'success', env, BotModel)
            online_binding, _ = _binding_projection(session, BotPublishModel.ext, 'online')
            ordering = (BotModel.owner_id, BotModel.bot_id, BotPublishModel.id)
            return (
                select(
                    *common_prefix,
                    literal('online').label('stage'),
                    BotPublishModel.id.label('publication_id'),
                    *common_suffix,
                    func.row_number().over(order_by=ordering).label('row_no'),
                    func.count().over().label('total'),
                )
                .select_from(BotModel)
                .join(TemplateModel, TemplateModel.bot_id == BotModel.bot_id)
                .join(BotPublishModel, BotPublishModel.id == latest_online)
                .where(
                    *base_filters,
                    BotModel.bot_type == 'service',
                    online_binding.is_not(None),
                )
                .subquery()
            )

        if stage == 'prestable':
            latest_online = _latest_id(BotModel.id, 'success', env, BotModel)
            latest_verify = _latest_id(BotModel.id, 'validating', env, BotModel)
            verify_binding, _ = _binding_projection(session, BotPublishModel.ext, 'verify')
            retained = exists(select(1).where(
                EntityDeviceBinding.id == verify_binding,
                EntityDeviceBinding.env == env,
                EntityDeviceBinding.status == 'ACTIVE',
            ).correlate(BotPublishModel))
            ordering = (BotModel.owner_id, BotModel.bot_id, BotPublishModel.id)
            return (
                select(
                    *common_prefix,
                    literal('prestable').label('stage'),
                    BotPublishModel.id.label('publication_id'),
                    *common_suffix,
                    func.row_number().over(order_by=ordering).label('row_no'),
                    func.count().over().label('total'),
                )
                .select_from(BotModel)
                .join(TemplateModel, TemplateModel.bot_id == BotModel.bot_id)
                .join(BotPublishModel, BotPublishModel.id == func.coalesce(latest_verify, latest_online))
                .where(
                    *base_filters,
                    BotModel.bot_type == 'service',
                    verify_binding.is_not(None),
                    or_(BotPublishModel.status == 'validating', retained),
                )
                .subquery()
            )

        stages = union_all(*(select(literal(name).label('name')) for name in _KNOWN_STAGES)).subquery()
        stage_col = func.coalesce(stages.c.name, 'draft')
        latest_online = _latest_id(BotModel.id, 'success', env, BotModel)
        latest_verify = _latest_id(BotModel.id, 'validating', env, BotModel)
        publication_id = case(
            (stages.c.name == 'online', latest_online),
            (stages.c.name == 'prestable', func.coalesce(latest_verify, latest_online)),
        )
        verify_binding, _ = _binding_projection(session, BotPublishModel.ext, 'verify')
        online_binding, _ = _binding_projection(session, BotPublishModel.ext, 'online')
        retained = exists(select(1).where(
            EntityDeviceBinding.id == verify_binding,
            EntityDeviceBinding.env == env,
            EntityDeviceBinding.status == 'ACTIVE',
        ).correlate(BotPublishModel))
        ordering = (BotModel.owner_id, BotModel.bot_id, stage_col, BotPublishModel.id)
        return (
            select(
                *common_prefix,
                stage_col.label('stage'),
                BotPublishModel.id.label('publication_id'),
                *common_suffix,
                func.row_number().over(order_by=ordering).label('row_no'),
                func.count().over().label('total'),
            )
            .select_from(BotModel)
            .join(TemplateModel, TemplateModel.bot_id == BotModel.bot_id)
            .outerjoin(stages, BotModel.bot_type == 'service')
            .outerjoin(BotPublishModel, BotPublishModel.id == publication_id)
            .where(
                *base_filters,
                or_(
                    stage_col == 'draft',
                    and_(stage_col == 'online', online_binding.is_not(None)),
                    and_(stage_col == 'prestable', verify_binding.is_not(None),
                         or_(BotPublishModel.status == 'validating', retained)),
                ),
            )
            .subquery()
        )

    def query(
        self,
        *,
        template_key: str,
        offset: int,
        limit: int,
        search: str = '',
        stage: str = '',
        outdated_before: int | None = None,
    ) -> dict[str, Any]:
        if stage and stage not in _KNOWN_STAGES:
            return {'total': 0, 'items': []}
        with self.db.orm_session() as session:
            numbered = self._numbered_query(
                session,
                template_key=template_key,
                search=search,
                stage=stage,
                outdated_before=outdated_before,
            )
            page = select(numbered).where(or_(
                numbered.c.row_no.between(offset + 1, offset + limit),
                and_(numbered.c.row_no == 1, numbered.c.total <= offset),
            )).order_by(numbered.c.row_no)
            records = session.execute(page).mappings().all()
            return {
                'total': records[0]['total'] if records else 0,
                'items': [{key: record[key] for key in _QUERY_RESULT_KEYS} for record in records if record['row_no'] > offset],
            }

    def snapshot(self, *, bot_id: str, owner_id: str, template_key: str) -> dict[str, Any] | None:
        with self.db.orm_session() as session:
            document = (
                session.query(TemplateModel.ext)
                .join(BotModel, BotModel.bot_id == TemplateModel.bot_id)
                .filter(
                    self._scope(session, template_key),
                    BotModel.bot_id == bot_id,
                    BotModel.owner_id == owner_id,
                )
                .one_or_none()
            )
            return json.loads(document.ext) if document else None

    def statuses(self, *, template_key: str, targets: list[tuple[str, str]]) -> list[dict[str, Any]]:
        addresses = list(dict.fromkeys(targets))
        if not addresses:
            return []
        restart_fields = ('operation_id', 'phase', 'failure_phase', 'backup_warning')
        with self.db.orm_session() as session:
            statement = (
                select(
                    BotModel.bot_id,
                    BotModel.owner_id,
                    BotModel.status,
                    BotModel.active_engine,
                    BotModel.template_type,
                    BotModel.binding_id,
                    BotModel.device_id,
                    EntityDeviceBinding.status.label('binding_status'),
                    EntityDeviceBinding.device_provider.label('device_provider'),
                    _json_text(session, BotModel.ext, '$.start_status').label('start_status'),
                    _json_text(session, BotModel.ext, '$.start_message').label('start_message'),
                    *(
                        _json_text(session, BotModel.ext, '$.coding_restart.' + field).label('restart_' + field)
                        for field in restart_fields
                    ),
                )
                .join(TemplateModel, TemplateModel.bot_id == BotModel.bot_id)
                .outerjoin(EntityDeviceBinding, and_(
                    EntityDeviceBinding.id == BotModel.binding_id,
                    EntityDeviceBinding.env == get_current_env(),
                ))
                .where(
                    self._scope(session, template_key),
                    or_(*(
                        and_(BotModel.bot_id == bot_id, BotModel.owner_id == owner_id)
                        for bot_id, owner_id in addresses
                    )),
                )
                .order_by(BotModel.owner_id, BotModel.bot_id)
            )
            items = []
            for row in session.execute(statement).mappings():
                bot = {key: row[key] for key in (
                    'bot_id', 'owner_id', 'status', 'active_engine', 'template_type', 'binding_id', 'device_id',
                )}
                bot['ext'] = {
                    'start_status': row['start_status'],
                    'start_message': row['start_message'],
                    'coding_restart': {field: row['restart_' + field] for field in restart_fields},
                }
                if row['binding_status'] is not None:
                    bot['device_binding'] = {
                        'status': row['binding_status'],
                        'device_provider': row['device_provider'],
                    }
                items.append(bot)
            return items
