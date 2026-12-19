"""Transactional persistence for Default Skill allowlist operator commands."""

from collections.abc import Callable

from injector import inject
from sqlalchemy.orm import Session

from agentclaw.community.core.common_config.models import DEFAULT_SKILL_ALLOWLIST_KEY
from agentclaw.community.core.models.skill import BotSkillInstallation, Skill
from agentclaw.community.core.models.skill_installation_source import (
    BotSkillInstallationSource,
    SkillInstallationSourceKind,
)
from agentclaw.community.core.models.space_skill import SkillVersion, SkillVersionStatus
from agentclaw.community.core.repository.default_skill_allowlist_types import (
    AllowlistSkillInventory,
)
from agentclaw.community.core.repository.implementations.config.common_config import (
    CommonConfigRepository,
)
from agentclaw.community.core.repository.protocols.default_skill_allowlist import (
    DefaultSkillAllowlistOpsRepositoryProtocol,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.plugin_api.models import BotModel, CommonConfig


class DefaultSkillAllowlistOpsRepository(DefaultSkillAllowlistOpsRepositoryProtocol):
    @inject
    def __init__(self, db: DatabasePlugin) -> None:
        self._db = db

    def edit(
        self,
        *,
        env: str,
        tenant: str,
        skill_id: int,
        mutate: Callable[
            [str, bool, Callable[[bool], AllowlistSkillInventory | None]], str
        ],
    ) -> None:
        business, param = DEFAULT_SKILL_ALLOWLIST_KEY
        with self._db.transactional_orm_session() as session:
            row = CommonConfigRepository.find_in_session(
                session, business_code=business, param_code=param, env=env, locked=True
            )
            if row is None:
                reserve_default_allowlist_config(session, env=env)
                row = CommonConfigRepository.find_in_session(
                    session,
                    business_code=business,
                    param_code=param,
                    env=env,
                    locked=True,
                )
                if row is None:
                    raise RuntimeError(
                        "Default Skill allowlist config reservation failed"
                    )
            row.param_value = mutate(
                row.param_value or "",
                row.enable == "1",
                lambda include_installations: self._inspect(
                    session,
                    env=env,
                    tenant=tenant,
                    skill_id=skill_id,
                    include_installations=include_installations,
                ),
            )

    @staticmethod
    def _inspect(
        session: Session,
        *,
        env: str,
        tenant: str,
        skill_id: int,
        include_installations: bool,
    ) -> AllowlistSkillInventory | None:
        skill = (
            session.query(Skill)
            .filter(
                Skill.id == skill_id, Skill.env == env, Skill.avernet_tenant == tenant
            )
            .with_for_update()
            .one_or_none()
        )
        if skill is None or str(skill.status or "").upper() == "DELETED":
            return None
        git_path = str(skill.git_path or "")
        published = (
            not git_path.startswith("center://")
            or session.query(SkillVersion.id)
            .filter(
                SkillVersion.skill_id == skill_id,
                SkillVersion.env == env,
                SkillVersion.avernet_tenant == tenant,
                SkillVersion.status == SkillVersionStatus.PUBLISHED.value,
            )
            .first()
            is not None
        )
        if not published or not include_installations:
            return AllowlistSkillInventory(skill.name, git_path, published, 0, ())

        installation = BotSkillInstallation
        installations = (
            session.query(installation.id, installation.bot_id, installation.owner_id)
            .filter(
                installation.skill_id == skill_id,
                installation.env == env,
                installation.avernet_tenant == tenant,
            )
            .all()
        )
        if not installations:
            return AllowlistSkillInventory(skill.name, git_path, published, 0, ())

        # The source table inherits env through its Installation foreign key.
        # Compare strings only to parameters so table collations can differ.
        source = BotSkillInstallationSource
        sources = dict(
            session.query(source.installation_id, source.source_kind)
            .filter(
                source.installation_id.in_([row.id for row in installations]),
                source.avernet_tenant == tenant,
            )
            .all()
        )
        unknown = sum(row.id not in sources for row in installations)
        if unknown:
            return AllowlistSkillInventory(skill.name, git_path, published, unknown, ())

        default_addresses = [
            (row.bot_id, row.owner_id)
            for row in installations
            if sources[row.id] == SkillInstallationSourceKind.DEFAULT
        ]
        if not default_addresses:
            return AllowlistSkillInventory(skill.name, git_path, published, 0, ())

        bots = (
            session.query(BotModel.bot_id, BotModel.entity_id, BotModel.owner_id)
            .filter(
                BotModel.bot_id.in_({bot_id for bot_id, _ in default_addresses}),
                BotModel.env == env,
                BotModel.avernet_tenant == tenant,
                BotModel.is_delete == 0,
            )
            .all()
        )
        owners_by_address = {
            (bot_id, entity_id): owner for bot_id, entity_id, owner in bots
        }
        owners = tuple(owners_by_address.get(address) for address in default_addresses)
        return AllowlistSkillInventory(skill.name, git_path, published, 0, owners)


def reserve_default_allowlist_config(session, *, env: str) -> None:
    """Serialize concurrent first writes using the existing environment key."""
    business, param = DEFAULT_SKILL_ALLOWLIST_KEY
    table = CommonConfig.__table__
    values = {
        "business_code": business,
        "param_code": param,
        "env": env,
        "param_name": "Default Skill owner allowlist",
        "enable": "1",
        "param_value": '{"schema_version":1,"revision":0,"tenants":{}}',
    }
    dialect = session.get_bind().dialect.name
    if dialect in ("mysql", "mariadb"):
        from sqlalchemy.dialects.mysql import insert

        statement = (
            insert(table).values(**values).on_duplicate_key_update(id=table.c.id)
        )
    else:
        if dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert

        statement = (
            insert(table)
            .values(**values)
            .on_conflict_do_nothing(
                index_elements=["business_code", "param_code", "env"],
            )
        )
    session.execute(statement)
