"""CLI membership and installation commands under the canonical Bot fence."""

from __future__ import annotations

from sqlalchemy.orm import Session

from agentclaw.community.core.bot_collaborator.models import BotCollabLockModel
from agentclaw.community.core.caller_identity.contracts import (
    CallerIdentityPermissionError,
    CallerLockEpochError,
)
from agentclaw.community.core.bot_management.addressing import stable_resource_owner_id
from agentclaw.community.core.mcp.services.cli_defaults import ACLI_ENGINES, default_cli_items
from agentclaw.community.core.models.skill import SkillSet
from agentclaw.community.core.repository.capability_desired_state_types import CliSetScope, DesiredStateMutation
from agentclaw.community.core.repository.implementations.skill_center.bot_mutation_fence import (
    _begin_sqlite_write,
    require_locked_capability_bot,
)
from agentclaw.community.core.service_bot.types import PublishStage

from agentclaw.community.core.skill_center.cli_models import (
    BotCliInstallation,
    DefaultSkillSetCliExclusion,
    SkillSetCli,
)
from agentclaw.community.core.skill_center.errors import (
    CliSkillSetOwner,
    SkillSetControlPlaneConflictError,
    SkillSetControlPlaneNotFoundError,
)
from agentclaw.community.core.skill_center.policies.capability_ownership import (
    require_can_join_set,
    require_direct_cli_control_allowed,
)
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env

from .cli_delivery_model import BotCliDelivery
from .default_skillset_projection import global_default_scope


def cli_installations(session, *, bot_id: str, owner_id: str, env: str | None = None):
    return session.query(BotCliInstallation).filter_by(
        avernet_tenant=get_current_avernet_tenant(), env=env or get_current_env(),
        bot_id=bot_id, owner_id=owner_id,
    )


def cli_members(session, set_id: int):
    return session.query(SkillSetCli).filter_by(
        avernet_tenant=get_current_avernet_tenant(), env=get_current_env(), skill_set_id=set_id,
    )


def cli_exclusions(session, *, bot_id: str, owner_id: str):
    return session.query(DefaultSkillSetCliExclusion).filter_by(
        avernet_tenant=get_current_avernet_tenant(), user_id=owner_id, bot_id=bot_id,
    )


def read_default_cli_exclusions(session, scope: CliSetScope, *, set_id: int | None = None) -> set[str]:
    query = cli_exclusions(session, bot_id=scope.bot_id, owner_id=scope.owner_id)
    if set_id is not None:
        return {row.cli_code for row in query.filter_by(skill_set_id=set_id)}
    sets = session.query(SkillSet.id).filter_by(
        avernet_tenant=get_current_avernet_tenant(), env=get_current_env(), is_default=True,
    )
    selected = {
        row[0] for row in sets.filter_by(
            bolt_id=scope.bot_id, user_id=scope.owner_id, engine_type=scope.engine_type,
        )
    }
    for engine in scope.default_engine_types:
        defaults = sets.filter(global_default_scope((engine,))).all()
        if defaults:
            selected.update(row[0] for row in defaults)
            break
    return {row.cli_code for row in query.filter(DefaultSkillSetCliExclusion.skill_set_id.in_(selected))}


def set_cli_installed(session, *, bot_id: str, owner_id: str, cli_code: str, installed: bool) -> bool:
    existing = cli_installations(session, bot_id=bot_id, owner_id=owner_id).filter_by(
        cli_code=cli_code,
    ).one_or_none()
    if installed and existing is None:
        session.add(BotCliInstallation(
            avernet_tenant=get_current_avernet_tenant(), env=get_current_env(),
            bot_id=bot_id, owner_id=owner_id, cli_code=cli_code,
        ))
        return True
    if not installed and existing is not None:
        session.delete(existing)
        return True
    return False


def supersede_cli_deliveries(
    session: Session, bot_pk: int, changed_codes: set[str],
) -> None:
    """Retire unfinished intents for CLI supply that changed under the Bot fence."""
    if not changed_codes:
        return
    rows = session.query(BotCliDelivery).filter_by(
        env=get_current_env(), bot_pk=bot_pk, stage=PublishStage.DRAFT,
    ).filter(BotCliDelivery.cli_code.in_(changed_codes), BotCliDelivery.status != "succeeded")
    for row in rows:
        row.mark_superseded()


class CliControlPlaneCommands:
    def _ordinary_cli_claims(self, session, scope: CliSetScope, cli_code: str) -> list[CliSkillSetOwner]:
        # A dormant Set, including one left by an engine change, retains its claim.
        return [
            CliSkillSetOwner(id=int(set_id), name=name, is_active=bool(active))
            for set_id, name, active in self._scope(
                session.query(SkillSet.id, SkillSet.name, SkillSet.is_active), SkillSet,
            )
            .join(SkillSetCli, SkillSet.id == SkillSetCli.skill_set_id)
            .filter(
                self._owned_set_scope(bot_id=scope.bot_id, owner_id=scope.owner_id, engine_type=None),
                SkillSet.is_default == 0,
                SkillSetCli.avernet_tenant == get_current_avernet_tenant(),
                SkillSetCli.env == get_current_env(),
                SkillSetCli.cli_code == cli_code,
            )
            .order_by(SkillSet.id)
            .all()
        ]

    def excluded_default_cli_codes(self, *, scope: CliSetScope, set_id: int | None = None) -> set[str]:
        with self._db.orm_session() as session:
            return self._excluded_cli_codes(session, scope, set_id=set_id)

    def _excluded_cli_codes(self, session, scope: CliSetScope, *, set_id: int | None = None) -> set[str]:
        return read_default_cli_exclusions(session, scope, set_id=set_id)

    def list_set_clis(self, *, scope: CliSetScope, set_id: str, default_items: dict[str, dict]) -> list[dict]:
        with self._db.orm_session() as session:
            target = self._set(session, set_id=set_id, **scope.set_arguments())
            if target.is_default:
                excluded = self._excluded_cli_codes(session, scope, set_id=int(target.id))
                return [
                    {"cli_code": code, "name": item.get("cli_name"), "description": item.get("cli_desc")}
                    for code, item in sorted(default_items.items()) if code not in excluded
                ]
            return [
                {
                    "cli_code": member.cli_code, "name": member.name, "command": member.command,
                    "description": member.description, "icon": member.icon,
                }
                for member in cli_members(session, int(target.id)).order_by(SkillSetCli.cli_code)
            ]

    def list_installed_clis(self, *, bot_id: str, owner_id: str) -> set[str]:
        with self._db.orm_session() as session:
            return {str(row.cli_code) for row in cli_installations(session, bot_id=bot_id, owner_id=owner_id)}

    def mutate_set_cli(
        self, *, scope: CliSetScope, set_id: str, cli_code: str, present: bool,
        user_id: str, metadata: dict,
    ) -> DesiredStateMutation:
        with self._skill_mutation_session() as session:
            bot = require_locked_capability_bot(session, bot_id=scope.bot_id, entity_id=scope.owner_id)
            if bot.active_engine != scope.engine_type:
                raise SkillSetControlPlaneConflictError("SKILL_SET_STATE_CHANGED_RETRY")
            target = self._set(session, set_id=set_id, locked=True, **scope.set_arguments())
            before = self._snapshot(session, scope.bot_id, scope.owner_id, engine_type=scope.engine_type)
            defaults = default_cli_items(bot.to_dict())
            supply_changed = False
            if target.is_default:
                installed = self._cli_installed(session, scope, cli_code)
                was_desired = installed or (
                    cli_code in defaults and cli_code not in self._excluded_cli_codes(session, scope)
                )
                changed = self._mutate_default_cli(session, scope, int(target.id), cli_code, present, defaults)
                active_changed = changed
                if changed:
                    still_desired = installed or cli_code not in self._excluded_cli_codes(session, scope)
                    supply_changed = was_desired != still_desired
            else:
                changed = self._mutate_ordinary_cli(
                    session, scope, int(target.id), cli_code, present, user_id, metadata, defaults,
                )
                active_changed = bool(target.is_active and changed)
                if active_changed:
                    supply_changed = set_cli_installed(
                        session, bot_id=scope.bot_id, owner_id=scope.owner_id,
                        cli_code=cli_code, installed=present,
                    )
            if supply_changed:
                supersede_cli_deliveries(session, int(bot.id), {cli_code})
            deliver = active_changed and scope.engine_type in ACLI_ENGINES
            return DesiredStateMutation(
                {"cli_code": cli_code}, changed, before,
                cli_actions=((cli_code, "install" if present else "uninstall"),) if deliver else (),
            )

    def _mutate_default_cli(self, session, scope, set_id, cli_code, present, defaults) -> bool:
        if cli_code not in defaults:
            raise SkillSetControlPlaneNotFoundError()
        exclusion = cli_exclusions(session, bot_id=scope.bot_id, owner_id=scope.owner_id).filter_by(
            skill_set_id=set_id, cli_code=cli_code,
        ).one_or_none()
        if present and exclusion is not None:
            sets = self._ordinary_cli_claims(session, scope, cli_code)
            require_can_join_set(
                is_directly_active=(
                    not any(owner.is_active for owner in sets)
                    and self._cli_installed(session, scope, cli_code)
                ),
                is_in_another_set=bool(sets),
                cli_owner=next(iter(sets), None),
            )
            session.delete(exclusion)
            return True
        if not present and exclusion is None:
            session.add(DefaultSkillSetCliExclusion(
                avernet_tenant=get_current_avernet_tenant(), user_id=scope.owner_id,
                bot_id=scope.bot_id, skill_set_id=set_id, cli_code=cli_code,
            ))
            return True
        return False

    def _mutate_ordinary_cli(self, session, scope, set_id, cli_code, present, user_id, metadata, defaults) -> bool:
        member = cli_members(session, set_id).filter_by(cli_code=cli_code).one_or_none()
        if present and member is None:
            sets = self._ordinary_cli_claims(session, scope, cli_code)
            require_can_join_set(
                is_directly_active=(
                    not any(owner.is_active for owner in sets)
                    and self._cli_installed(session, scope, cli_code)
                ),
                is_in_another_set=bool(sets) or (
                    cli_code in defaults and cli_code not in self._excluded_cli_codes(session, scope)
                ),
                cli_owner=next(iter(sets), None),
            )
            session.add(SkillSetCli(
                avernet_tenant=get_current_avernet_tenant(), env=get_current_env(),
                skill_set_id=set_id, cli_code=cli_code, user_id=user_id, **metadata,
            ))
            return True
        if not present and member is not None:
            session.delete(member)
            return True
        return False

    @staticmethod
    def _cli_installed(session, scope: CliSetScope, cli_code: str) -> bool:
        return cli_installations(session, bot_id=scope.bot_id, owner_id=scope.owner_id).filter_by(
            cli_code=cli_code,
        ).count() > 0

    def mutate_direct_cli(
        self, *, bot: dict, cli_code: str, installed: bool, actor_id: str, lock_epoch: int | None,
    ) -> bool:
        bot_id = str(bot["bot_id"])
        owner_id = stable_resource_owner_id(bot)
        with self._db.transactional_orm_session() as session:
            # Match the existing Caller identity writer's edit-lock → Bot order.
            _begin_sqlite_write(session)
            lock = session.query(BotCollabLockModel).filter_by(
                lock_key=f"{bot_id}:{owner_id}", env=get_current_env(),
            ).with_for_update().one_or_none()
            if lock is None:
                if lock_epoch is not None:
                    raise CallerLockEpochError
            elif lock.id != lock_epoch or lock.holder_user_id != actor_id:
                raise CallerLockEpochError
            locked = require_locked_capability_bot(session, bot_id=bot_id, entity_id=owner_id)
            if locked.owner_id != actor_id:
                raise CallerIdentityPermissionError
            if locked.id != bot["id"] or locked.active_engine != bot["active_engine"]:
                raise SkillSetControlPlaneConflictError("SKILL_SET_STATE_CHANGED_RETRY")
            scope = CliSetScope(bot_id, owner_id, str(locked.active_engine), ())
            set_claims = self._ordinary_cli_claims(session, scope, cli_code)
            # ADR 0018: an existing Direct installation (e.g. exclusion + Installation
            # created by Manifest) may be updated or removed via Direct API, while
            # creating a Direct installation of a platform default from scratch stays blocked.
            already_direct = not set_claims and self._cli_installed(session, scope, cli_code)
            require_direct_cli_control_allowed(
                platform_default=cli_code in default_cli_items(locked.to_dict()) and not already_direct,
                set_managed=bool(set_claims),
            )
            changed = set_cli_installed(
                session, bot_id=bot_id, owner_id=owner_id, cli_code=cli_code, installed=installed,
            )
            if changed:
                supersede_cli_deliveries(session, int(locked.id), {cli_code})
            return changed
