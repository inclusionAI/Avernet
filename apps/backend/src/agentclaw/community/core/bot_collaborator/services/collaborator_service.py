"""Bot 协作者管理服务。

提供协作者的 CRUD 操作和权限检查功能。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, List, Optional, Dict, Any

from agentclaw.community.core.bot_collaborator.models import (
    CollaboratorRecord,
    CollaboratorRole,
    PermissionLevel,
)
from agentclaw.community.core.bot_collaborator.errors import (
    BotNotFoundError,
    BotNotServiceTypeError,
    CannotRemoveSelfError,
    CollaboratorAlreadyExistsError,
    CollaboratorNotFoundError,
    CollaboratorServiceError,
    CollaboratorSpaceMembershipError,
    InvalidCollaboratorRoleError,
    PermissionDeniedError,
)
from agentclaw.community.core.repository.protocols.bot import (
    CollaboratorRepositoryProtocol,
)
from agentclaw.community.core.bot_collaborator.services.member_management_capability import (
    MemberManagementCapabilityService,
)
from agentclaw.community.core.bot_collaborator.services.explicit_standing import (
    ExplicitStandingMixin,
)
from agentclaw.community.core.bot_collaborator.services.editor_policy import (
    EditorPolicy,
)
from agentclaw.community.core.bot_collaborator.services.collaborator_query_mixin import (
    CollaboratorQueryMixin,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.bot_collaborator.services.collaboration_effects import (
    CollaborationEffects,
)
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.api.bot_manager_sync import BotManagerSyncProtocol
from agentclaw.community.core.bot_collaborator.manager_sync.notifications import (
    notify_bot_manager_sync,
)
from agentclaw.community.kernel.bot_manager_sync import SyncReason
from agentclaw.community.log import get_logger
from agentclaw.community.core.bot_collaborator.collaborator_service_protocol import CollaboratorServiceProtocol

if TYPE_CHECKING:
    from agentclaw.community.plugins.passport import PassportPlugin
    from agentclaw.community.core.bot_collaborator.services.credentials_admins_writer import (
        DeviceCredentialsAdminsWriter,
    )
    from agentclaw.community.core.bot_management.services.accs_registry_service import (
        AccsBotRegistryService,
    )

logger = get_logger()

__all__ = [
    "BotNotFoundError",
    "BotNotServiceTypeError",
    "CannotRemoveSelfError",
    "CollaboratorAlreadyExistsError",
    "CollaboratorNotFoundError",
    "CollaboratorService",
    "CollaboratorServiceError",
    "CollaboratorSpaceMembershipError",
    "InvalidCollaboratorRoleError",
    "PermissionDeniedError",
]

# 运行设备 .credentials 的 ADMINS= 同步由 ``DeviceCredentialsAdminsWriter`` 负责
# (``core/bot_collaborator/services/credentials_admins_writer.py``):对 service bot 解析
# 在线 binding (ext.binding.online)、对其它 bot 回退 resolve_for_bot,read-modify-write
# 既有文件。本模块不再直接解析设备 / 读写 .credentials。


# ============================================================================
# 服务实现
# ============================================================================
class CollaboratorService(
    ExplicitStandingMixin,
    CollaboratorQueryMixin,
    CollaboratorServiceProtocol,
):
    """Bot 协作者管理服务。

    提供协作者的 CRUD 操作和权限检查功能。
    """

    def __init__(
        self,
        collaborator_repo: CollaboratorRepositoryProtocol,
        bot_repo: BotRepository,
        passport_plugin: PassportPlugin,
        credentials_admins_writer: "DeviceCredentialsAdminsWriter",
        space_access_service: SpaceAccessServiceProtocol,
        manager_sync: BotManagerSyncProtocol,
        member_management_capability_service: MemberManagementCapabilityService
        | None = None,
        # accs S2S 客户端：生产经 DI 显式注入；None（直构造的测试/无同步
        # 部署）时全量推送挂载点 no-op，与"未配置 accs"同语义。
        accs_registry: "AccsBotRegistryService | None" = None,
    ) -> None:
        """初始化服务。

        Args:
            collaborator_repo: 协作者数据访问接口
            bot_repo: Bot 数据访问接口
            passport_plugin: Passport 插件，用于协作者变更时同步 admins 到 Passport 服务
            credentials_admins_writer: 把 admin 工号同步到运行设备 ``.credentials`` 的
                写入器（对 service bot 解析在线 binding、对其它 bot 回退
                ``resolve_for_bot``）。read-modify-write 既有文件，失败只 warning。
            space_access_service: Team Space 解析和成员校验服务。
            manager_sync: BCS 管理集同步旁路的必填入口
                （``BotManagerSyncProtocol``）。只在业务提交成功后的回调里
                送出，失败绝不上抛、也绝不包住仓储写；未启用时注入
                ``DisabledBotManagerSync``。
            accs_registry: OCB → accs S2S 客户端。同样只在提交成功后的
                回调里使用（全量收敛推协作者授权），best-effort 失败不上抛；
                未配置 accs（``base_url`` 空）时服务层自身跳过。
            member_management_capability_service: 成员管理能力服务，用于协调通用能力与各引擎定制逻辑。
        """
        self._collaborator_repo = collaborator_repo
        self._bot_repo = bot_repo
        self._passport_plugin = passport_plugin
        self._creds_writer = credentials_admins_writer
        self._manager_sync = manager_sync
        self._accs_registry = accs_registry
        self._effects = CollaborationEffects(
            passport_plugin=passport_plugin,
            credentials_admins_writer=credentials_admins_writer,
        )
        self._member_management_capability_service = (
            member_management_capability_service or MemberManagementCapabilityService()
        )
        self._editor_policy = EditorPolicy(
            bot_repo=bot_repo,
            collaborator_repo=collaborator_repo,
            space_access_service=space_access_service,
            member_management_capability_service=(
                self._member_management_capability_service
            ),
        )

    @staticmethod
    def _normalize_role(role: str | CollaboratorRole) -> str:
        try:
            return CollaboratorRole(role).value
        except ValueError as exc:
            raise InvalidCollaboratorRoleError("unsupported collaborator role") from exc

    # ========================================================================
    # 权限检查
    # ========================================================================

    def get_permission_level(
        self,
        bot_pk: int,
        user_id: str,
        owner_id: str,
        env: Optional[str] = None,
    ) -> PermissionLevel:
        """获取用户在 Bot 中的权限级别。

        Args:
            bot_pk: Bot 主键
            user_id: 用户工号
            owner_id: Bot 拥有者工号
            env: 环境标识，默认当前环境

        Returns:
            PermissionLevel 权限级别
        """
        if env is None:
            env = get_current_env()

        # 1. 检查是否是 owner
        if user_id == owner_id:
            return PermissionLevel.OWNER

        # 2. 检查是否是协作者
        role = self._collaborator_repo.get_user_role(bot_pk, user_id, env)
        if role == CollaboratorRole.ADMIN:
            return PermissionLevel.ADMIN
        elif role == CollaboratorRole.MEMBER:
            return PermissionLevel.MEMBER

        # 3. 无权限
        return PermissionLevel.NONE

    def get_operable_permission_level(
        self,
        *,
        bot: Mapping[str, Any],
        user_id: str,
        env: Optional[str] = None,
    ) -> PermissionLevel:
        """Return the effective Bot level after live Space membership policy."""
        level = self.get_permission_level(
            int(bot.get("id") or 0),
            user_id,
            str(bot.get("owner_id") or ""),
            env,
        )
        if level is PermissionLevel.NONE:
            # The space-derived grant: a Bot assigned to a Space is under that
            # Space's collaboration contract, so a member of the Space works
            # on it at MEMBER without an explicit collaborator row. Granted at
            # exactly the level an explicit MEMBER row would give — no ADMIN,
            # no way around the editor face's own ADMIN bars — and answered
            # by the same live membership read, so leaving the Space revokes
            # it on the next request.
            if self._editor_policy.space_member(bot=bot, user_id=user_id):
                return PermissionLevel.MEMBER
            return level
        if level is PermissionLevel.OWNER:
            return level
        # COSEC: a Team Space editor relation is necessary but not sufficient.
        # Removing the user from the Space revokes operation immediately, while
        # Bot Owners intentionally retain ownership even after Space removal.
        if not self._editor_policy.allows_editor(bot=bot, user_id=user_id):
            return PermissionLevel.NONE
        return level

    def get_operable_permission_levels(
        self,
        *,
        bots: Sequence[Mapping[str, Any]],
        user_id: str,
        env: Optional[str] = None,
    ) -> Dict[int, PermissionLevel]:
        """Resolve effective levels for an inventory page without N+1 role reads."""
        resolved_env = env or get_current_env()
        records = self._collaborator_repo.list_by_user(user_id, resolved_env)
        roles = {record.bot_pk: record.role for record in records}
        space_cache: dict[str, bool] = {}
        result: Dict[int, PermissionLevel] = {}
        for bot in bots:
            bot_pk = int(bot.get("id") or 0)
            if bot_pk <= 0:
                continue
            if user_id == str(bot.get("owner_id") or ""):
                result[bot_pk] = PermissionLevel.OWNER
                continue
            role = roles.get(bot_pk)
            level = (
                PermissionLevel.ADMIN
                if role == CollaboratorRole.ADMIN
                else PermissionLevel.MEMBER
                if role == CollaboratorRole.MEMBER
                else PermissionLevel.NONE
            )
            # The bulk twin of the single resolve's space-derived grant: a
            # member of the bot's Space reads the page with MEMBER where no
            # collaborator row exists, from the same live membership reads the
            # per-page cache already pays for. The COSEC recheck below is
            # skipped for the granted answer as in the single resolve — the
            # grant *is* the live membership read.
            granted = level is PermissionLevel.NONE
            if granted:
                granted = self._editor_policy.space_member(
                    bot=bot, user_id=user_id, cache=space_cache
                )
                if granted:
                    level = PermissionLevel.MEMBER
            if not granted and (
                level is not PermissionLevel.NONE
                and not self._editor_policy.allows_editor(
                    bot=bot, user_id=user_id, cache=space_cache
                )
            ):
                level = PermissionLevel.NONE
            result[bot_pk] = level
        return result

    def _check_operable_permission(
        self,
        *,
        bot: Mapping[str, Any],
        user_id: str,
        required_level: PermissionLevel,
        env: Optional[str] = None,
    ) -> None:
        """Refuse a caller below *required_level* on the resolved bot.

        **Kept even though the five editor rows are ``Check`` in
        ``openapi_v1/authorization.py``.** These calls were deleted on the
        reasoning that ``bot_access`` adjudicates first and only
        ``openapi_v1/editors/router.py`` reaches these methods — both true, and
        neither sufficient. ``AGENTS.md`` says delivery adapters translate
        protocol details and do not own domain policy; who may remove an editor
        is collaboration policy, not a transport concern, so an HTTP table
        cannot be its only home. Raised as a P2 in #1366 round 5, after the same
        argument had already been made for
        ``ServicePublicationFacadeProtocol`` in round 4.

        The row still migrates and still means what it says: for
        ``/openapi/v1`` the seam is the *declared* authority and refuses first,
        at this same bar. This is the gate every other caller gets. Fourth
        instance of one rule in this feature — see
        ``docs/openapi-v1/README.md``.
        """
        level = self.get_operable_permission_level(bot=bot, user_id=user_id, env=env)
        if level < required_level:
            raise PermissionDeniedError(
                f"权限不足: 需要 {required_level.name} 权限，当前用户 {user_id} 权限为 {level.name}"
            )

    def check_permission(
        self,
        bot_pk: int,
        user_id: str,
        owner_id: str,
        required_level: PermissionLevel,
        env: Optional[str] = None,
    ) -> None:
        """检查用户是否有足够的权限。

        行阶梯（owner 短路 + 角色映射）：编辑器管理面（add/list/update 的
        ADMIN 档）与内部便捷检的门。空间授予的上限是 MEMBER，任何
        required_level 超过它的调用在此与在有效阶梯处同答，故不在此扩大
        依赖面；需要有效阶梯语义的调用方（如 ``list_collaborators`` 的
        名单门，锁信息路径依赖它）手边有记录，走
        ``_check_operable_permission``。

        Args:
            bot_pk: Bot 主键
            user_id: 用户工号
            owner_id: Bot 拥有者工号
            required_level: 需要的权限级别
            env: 环境标识
            explicit: 编辑/操作域的调用置 True —— 权限必须立足于显式协
                作者行或所有权，Space 成员身份合成的 MEMBER 在该域没有
                发言权（迭代11 编辑权限申请审批策略 §3.1）。读类面保持
                默认：合成 MEMBER 正是空间成员的查看与对话所依。

        Raises:
            PermissionDeniedError: 权限不足
        """
        level = self.get_permission_level(bot_pk, user_id, owner_id, env)
        if level < required_level:
            raise PermissionDeniedError(
                f"权限不足: 需要 {required_level.name} 权限，当前用户 {user_id} 权限为 {level.name}"
            )

    # ========================================================================
    # 添加协作者
    # ========================================================================

    def add_collaborator(
        self,
        bot_id: str,
        owner_id: str,
        user_id: str,
        operator_id: str,
        user_name: Optional[str] = None,
        role: str = CollaboratorRole.ADMIN,
        env: Optional[str] = None,
    ) -> CollaboratorRecord:
        """添加协作者。

        Args:
            bot_id: Bot ID
            owner_id: Bot 拥有者工号
            user_id: 协作者工号
            operator_id: 操作者工号
            user_name: 协作者花名（可选）
            role: 角色（admin/member，默认 admin）
            env: 环境标识

        Returns:
            创建的 CollaboratorRecord

        Raises:
            BotNotFoundError: Bot 不存在
            BotNotServiceTypeError: Bot 不是服务型
            PermissionDeniedError: 操作者权限不足
            CollaboratorAlreadyExistsError: 协作者已存在
        """
        if env is None:
            env = get_current_env()
        role = self._normalize_role(role)

        # 1. 查询 Bot 信息
        bot = self._editor_policy.resolve_bot(bot_id=bot_id, owner_id=owner_id)
        if not bot:
            raise BotNotFoundError(f"Bot 不存在: bot_id={bot_id}, owner_id={owner_id}")

        # 2. 检查 Bot 类型 / 成员管理能力（委托 EditorPolicy 单点判定）
        #    与公开 Editors API 工同一规则:Team Space 归属的 Bot 按空间契约
        #    放行,其余 Bot 仍走引擎能力判定;详情见 EditorPolicy.require_capability。
        self._editor_policy.require_capability(bot=bot, bot_id=bot_id)

        bot_pk = bot["id"]
        owner_id_from_bot = bot["owner_id"]

        # 3. 检查操作者权限（需要 ADMIN 或 OWNER）
        self.check_permission(
            bot_pk=bot_pk,
            user_id=operator_id,
            owner_id=owner_id_from_bot,
            required_level=PermissionLevel.ADMIN,
            env=env,
        )

        # 4. 不能添加 owner 为协作者
        if user_id == owner_id_from_bot:
            raise CollaboratorAlreadyExistsError(
                f"不能添加 Bot 拥有者为协作者: user_id={user_id}"
            )

        # 5. 检查是否已存在
        existing = self._collaborator_repo.get_by_bot_and_user(bot_pk, user_id, env)
        if existing:
            raise CollaboratorAlreadyExistsError(
                f"协作者已存在: bot_pk={bot_pk}, user_id={user_id}"
            )

        # 6. 创建协作者记录
        record = self._collaborator_repo.insert(
            {
                "bot_pk": bot_pk,
                "bot_id": bot_id,
                "owner_id": owner_id_from_bot,
                "user_id": user_id,
                "user_name": user_name,
                "role": role,
                "operator_id": operator_id,
                "env": env,
            }
        )

        logger.info(
            "[add_collaborator] Added: bot_id=%s, user_id=%s, role=%s, operator=%s",
            bot_id,
            user_id,
            role,
            operator_id,
        )

        # 7. 触发协作关系变更回调
        self.on_collaboration_changed(bot_id, owner_id_from_bot, env)

        return record

    # ========================================================================
    # Public bot-first Editors API
    # ========================================================================

    def add_editor(
        self,
        bot_id: str,
        owner_id: str,
        user_id: str,
        operator_id: str,
        user_name: Optional[str] = None,
        role: str = CollaboratorRole.MEMBER,
        env: Optional[str] = None,
    ) -> CollaboratorRecord:
        """Add an editor after enforcing the public Team Space invariant."""
        resolved_env = env or get_current_env()
        bot = self._editor_policy.resolve_bot(bot_id=bot_id, owner_id=owner_id)
        self._check_operable_permission(
            bot=bot,
            user_id=operator_id,
            required_level=PermissionLevel.ADMIN,
            env=resolved_env,
        )
        self._editor_policy.require_capability(bot=bot, bot_id=bot_id)
        self._editor_policy.require_team_space_member(bot=bot, user_id=user_id)
        return self.add_collaborator(
            bot_id=bot_id,
            owner_id=owner_id,
            user_id=user_id,
            operator_id=operator_id,
            user_name=user_name,
            role=self._normalize_role(role),
            env=resolved_env,
        )

    def list_editors(
        self,
        bot_id: str,
        owner_id: str,
        user_id: str,
        role: Optional[str] = None,
        env: Optional[str] = None,
    ) -> List[CollaboratorRecord]:
        """List editors on an addressed Bot for a member-level caller."""
        resolved_env = env or get_current_env()
        bot = self._editor_policy.resolve_bot(bot_id=bot_id, owner_id=owner_id)
        normalized_role = self._normalize_role(role) if role is not None else None
        self._check_operable_permission(
            bot=bot,
            user_id=user_id,
            required_level=PermissionLevel.MEMBER,
            env=resolved_env,
        )
        self._editor_policy.require_capability(bot=bot, bot_id=bot_id)
        return self._collaborator_repo.list_by_bot(
            bot_id=bot_id,
            owner_id=bot["owner_id"],
            env=resolved_env,
            role=normalized_role,
        )

    def update_editor(
        self,
        bot_id: str,
        owner_id: str,
        collaborator_id: int,
        operator_id: str,
        role: str,
        env: Optional[str] = None,
    ) -> CollaboratorRecord:
        """Update one editor role after exact Bot/owner/env rebinding."""
        resolved_env = env or get_current_env()
        normalized_role = self._normalize_role(role)
        bot = self._editor_policy.resolve_bot(bot_id=bot_id, owner_id=owner_id)
        self._check_operable_permission(
            bot=bot,
            user_id=operator_id,
            required_level=PermissionLevel.ADMIN,
            env=resolved_env,
        )
        self._editor_policy.require_capability(bot=bot, bot_id=bot_id)
        record = self._editor_policy.resolve_record(
            bot=bot,
            bot_id=bot_id,
            collaborator_id=collaborator_id,
            env=resolved_env,
        )
        self._editor_policy.require_team_space_member(bot=bot, user_id=record.user_id)
        updated = self._collaborator_repo.update(
            collaborator_id,
            {"operator_id": operator_id, "role": normalized_role},
        )
        if updated is None:
            raise CollaboratorNotFoundError(f"协作者不存在: id={collaborator_id}")
        self.on_collaboration_changed(bot_id, bot["owner_id"], resolved_env)
        return updated

    def remove_editor(
        self,
        bot_id: str,
        owner_id: str,
        collaborator_id: int,
        operator_id: str,
        env: Optional[str] = None,
    ) -> bool:
        """Remove one editor after exact Bot/owner/env rebinding."""
        resolved_env = env or get_current_env()
        bot = self._editor_policy.resolve_bot(bot_id=bot_id, owner_id=owner_id)
        # Resolved rather than delegated to _check_operable_permission because
        # it answers a second question below: an ADMIN may not remove
        # *themselves* while an OWNER may.
        operator_level = self.get_operable_permission_level(
            bot=bot, user_id=operator_id, env=resolved_env
        )
        if operator_level < PermissionLevel.ADMIN:
            raise PermissionDeniedError("权限不足: 需要 ADMIN 权限才能移除协作者")
        self._editor_policy.require_capability(bot=bot, bot_id=bot_id)
        record = self._editor_policy.resolve_record(
            bot=bot,
            bot_id=bot_id,
            collaborator_id=collaborator_id,
            env=resolved_env,
        )
        if record.user_id == operator_id and operator_level != PermissionLevel.OWNER:
            raise CannotRemoveSelfError("不能移除自己")
        if not self._collaborator_repo.delete(collaborator_id):
            raise CollaboratorNotFoundError(f"协作者不存在: id={collaborator_id}")
        self.on_collaboration_changed(bot_id, bot["owner_id"], resolved_env)
        return True

    def leave_editors(
        self,
        bot_id: str,
        owner_id: str,
        user_id: str,
        env: Optional[str] = None,
    ) -> bool:
        """Leave the addressed Bot's editor set as the current member."""
        resolved_env = env or get_current_env()
        bot = self._editor_policy.resolve_bot(bot_id=bot_id, owner_id=owner_id)
        # A member removing themselves is the one editor operation whose caller
        # is not an admin, so this bar is MEMBER and must stay MEMBER — drifting
        # it upward would trap a member on the Bot.
        self.check_permission(
            bot_pk=bot["id"],
            user_id=user_id,
            owner_id=bot["owner_id"],
            required_level=PermissionLevel.MEMBER,
            env=resolved_env,
        )
        self._editor_policy.require_capability(bot=bot, bot_id=bot_id)
        return self.leave_collaboration(
            bot_id=bot_id,
            owner_id=owner_id,
            user_id=user_id,
            env=resolved_env,
        )

    # ========================================================================
    # 更新协作者
    # ========================================================================

    def update_collaborator(
        self,
        collaborator_id: int,
        operator_id: str,
        user_id: Optional[str] = None,
        user_name: Optional[str] = None,
        role: Optional[str] = None,
        env: Optional[str] = None,
    ) -> CollaboratorRecord:
        """更新协作者信息。

        Args:
            collaborator_id: 协作者记录 ID
            operator_id: 操作者工号
            user_id: 新的协作者工号（可选）
            user_name: 新的协作者花名（可选）
            role: 新的角色（可选）
            env: 环境标识

        Returns:
            更新后的 CollaboratorRecord

        Raises:
            CollaboratorNotFoundError: 协作者不存在
            PermissionDeniedError: 操作者权限不足
            CollaboratorAlreadyExistsError: 新 user_id 已存在于该 Bot
        """
        if env is None:
            env = get_current_env()

        # 1. 查询协作者记录
        collaborator = self._collaborator_repo.get_by_id(collaborator_id)
        if not collaborator:
            raise CollaboratorNotFoundError(f"协作者不存在: id={collaborator_id}")

        bot_pk = collaborator.bot_pk

        # 2. 查询 Bot 信息获取 owner_id
        # 注意：collaborator 记录中有 owner_id，可以直接使用
        owner_id = collaborator.owner_id

        # 3. 检查操作者权限（需要 ADMIN 或 OWNER）
        self.check_permission(
            bot_pk=bot_pk,
            user_id=operator_id,
            owner_id=owner_id,
            required_level=PermissionLevel.ADMIN,
            env=env,
        )

        # 4. 如果要更新 user_id，检查是否冲突
        if user_id and user_id != collaborator.user_id:
            existing = self._collaborator_repo.get_by_bot_and_user(bot_pk, user_id, env)
            if existing:
                raise CollaboratorAlreadyExistsError(
                    f"协作者已存在: bot_pk={bot_pk}, user_id={user_id}"
                )

        # 5. 更新记录
        update_data = {"operator_id": operator_id}
        if user_id is not None:
            update_data["user_id"] = user_id
        if user_name is not None:
            update_data["user_name"] = user_name
        if role is not None:
            update_data["role"] = self._normalize_role(role)

        record = self._collaborator_repo.update(collaborator_id, update_data)
        if record is None:
            raise CollaboratorNotFoundError(f"协作者不存在: id={collaborator_id}")

        logger.info(
            "[update_collaborator] Updated: id=%s, operator=%s",
            collaborator_id,
            operator_id,
        )

        # 6. 触发协作关系变更回调
        self.on_collaboration_changed(collaborator.bot_id, owner_id, env)

        return record

    # ========================================================================
    # 移除协作者
    # ========================================================================

    def remove_collaborator(
        self,
        collaborator_id: int,
        operator_id: str,
        env: Optional[str] = None,
    ) -> bool:
        """移除协作者。

        Args:
            collaborator_id: 协作者记录 ID
            operator_id: 操作者工号
            env: 环境标识

        Returns:
            是否成功移除

        Raises:
            CollaboratorNotFoundError: 协作者不存在
            PermissionDeniedError: 操作者权限不足
            CannotRemoveSelfError: 不能移除自己
        """
        if env is None:
            env = get_current_env()

        # 1. 查询协作者记录
        collaborator = self._collaborator_repo.get_by_id(collaborator_id)
        if not collaborator:
            raise CollaboratorNotFoundError(f"协作者不存在: id={collaborator_id}")

        bot_pk = collaborator.bot_pk
        user_id = collaborator.user_id
        owner_id = collaborator.owner_id

        # 2. 检查操作者权限
        operator_level = self.get_permission_level(bot_pk, operator_id, owner_id, env)

        # 3. 不能移除自己（除非是 owner）
        if user_id == operator_id and operator_level != PermissionLevel.OWNER:
            raise CannotRemoveSelfError("不能移除自己")

        # 4. 需要管理员权限
        if operator_level < PermissionLevel.ADMIN:
            raise PermissionDeniedError("权限不足: 需要 ADMIN 权限才能移除协作者")

        # 5. 删除记录
        success = self._collaborator_repo.delete(collaborator_id)
        if not success:
            raise CollaboratorNotFoundError(f"协作者不存在: id={collaborator_id}")

        logger.info(
            "[remove_collaborator] Removed: id=%s, user_id=%s, operator=%s",
            collaborator_id,
            user_id,
            operator_id,
        )

        # 6. 触发协作关系变更回调
        self.on_collaboration_changed(collaborator.bot_id, owner_id, env)

        return success

    def leave_collaboration(
        self,
        bot_id: str,
        owner_id: str,
        user_id: str,
        env: Optional[str] = None,
    ) -> bool:
        """当前成员主动退出 Bot 协作。

        与 ``remove_collaborator`` 不同，退出协作只允许删除当前登录用户
        自己的协作者记录，不需要 ADMIN 权限，也不允许用它删除其他成员。

        Args:
            bot_id: Bot ID
            owner_id: Bot 拥有者工号
            user_id: 当前登录用户工号
            env: 环境标识

        Returns:
            是否成功退出

        Raises:
            BotNotFoundError: Bot 不存在
            CollaboratorNotFoundError: 当前用户不是该 Bot 协作者
        """
        if env is None:
            env = get_current_env()

        # 1. 查询 Bot 信息，避免仅凭 owner_id/bot_id 删除跨 Bot 记录。
        bot = self._editor_policy.resolve_bot(bot_id=bot_id, owner_id=owner_id)
        if not bot:
            raise BotNotFoundError(f"Bot 不存在: bot_id={bot_id}, owner_id={owner_id}")

        bot_pk = bot["id"]
        owner_id_from_bot = bot["owner_id"]

        # Owner 不是协作者记录，不能通过“退出协作”退出自己的 Bot。
        if user_id == owner_id_from_bot:
            raise CollaboratorNotFoundError(
                f"当前用户不是该 Bot 协作者: bot_id={bot_id}, user_id={user_id}"
            )

        # 2. 只查当前用户自己的协作者记录。
        collaborator = self._collaborator_repo.get_by_bot_and_user(bot_pk, user_id, env)
        if not collaborator:
            raise CollaboratorNotFoundError(
                f"当前用户不是该 Bot 协作者: bot_id={bot_id}, user_id={user_id}"
            )

        # 3. 删除自己的协作者记录。
        success = self._collaborator_repo.delete(collaborator.id)

        logger.info(
            "[leave_collaboration] Left: bot_id=%s, user_id=%s", bot_id, user_id
        )

        # 4. 触发协作关系变更回调。删除失败的 False 保持原返回值语义，
        # 不再往下走：无真实变更不写成功同步，也不强制远端投影操作。
        if success:
            self.on_collaboration_changed(bot_id, owner_id_from_bot, env)

        return success

    # ========================================================================
    # 用户参与的 Bot 列表
    # ========================================================================

    def list_user_collaborations(
        self,
        user_id: str,
        env: Optional[str] = None,
    ) -> List[CollaboratorRecord]:
        """获取用户参与的所有 Bot 协作者记录。

        Args:
            user_id: 用户工号
            env: 环境标识

        Returns:
            CollaboratorRecord 列表
        """
        if env is None:
            env = get_current_env()

        return self._collaborator_repo.list_by_user(user_id, env)

    # ========================================================================
    # 检查用户权限
    # ========================================================================

    def check_collaborator_permission(
        self,
        bot_id: str,
        owner_id: str,
        user_id: str,
        required_level: PermissionLevel,
        env: Optional[str] = None,
        explicit: bool = False,
    ) -> Dict[str, Any]:
        """检查用户在 Bot 中的协作权限。

        这是一个便捷方法，用于 API 层的权限检查。

        Args:
            bot_id: Bot ID
            owner_id: Bot 拥有者工号
            user_id: 要检查的用户工号
            required_level: 需要的权限级别
            env: 环境标识

        Returns:
            包含检查结果的字典：
            - has_permission: bool
            - level: str (权限级别名称)
            - level_value: int (权限级别数值)

        Raises:
            BotNotFoundError: Bot 不存在
        """
        if env is None:
            env = get_current_env()

        logger.info(
            "[check_collaborator_permission] Start: bot_id=%s, owner_id=%s, user_id=%s, required_level=%s, env=%s",
            bot_id,
            owner_id,
            user_id,
            required_level.name,
            env,
        )

        # 1. 查询 Bot 信息
        bot = self._editor_policy.resolve_bot(bot_id=bot_id, owner_id=owner_id)
        if not bot:
            raise BotNotFoundError(f"Bot 不存在: bot_id={bot_id}, owner_id={owner_id}")

        # 2. 获取权限级别 — the *operable* ladder, not the raw one: this is
        # the internal faces' judgment (the interceptor, skill center), so it
        # answers the same question the seam's gate answers — row, then the
        # space-derived grant for members, then the COSEC revocation recheck
        # for row answers. Using the raw ladder here left the internal faces
        # both granting nothing to Team Space members and still admitting
        # editors whose Space membership had been revoked.
        # ``explicit`` callers (the edit/operations domain) resolve on the
        # explicit ladder instead: one row read, the Space synthesis silent,
        # COSEC still applying — the same source split the openapi rows'
        # ``Check … explicit=True`` publish.
        if explicit:
            level = self.get_explicit_permission_level(
                bot=bot, user_id=user_id, env=env
            )
        else:
            level = self.get_operable_permission_level(
                bot=bot, user_id=user_id, env=env
            )

        result = {
            "has_permission": level >= required_level,
            "level": level.name,
            "level_value": level.value,
        }
        logger.info(
            "[check_collaborator_permission] Result: has_permission=%s, level=%s, user_id=%s, bot_id=%s",
            result["has_permission"],
            result["level"],
            user_id,
            bot_id,
        )

        return result

    # ========================================================================
    # 协作关系变更回调
    # ========================================================================

    def on_collaboration_changed(
        self,
        bot_id: str,
        owner_id: str,
        env: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """协作关系变更回调。

        当 Bot 协作关系发生变更时调用此方法，用于处理相关后续逻辑。

        Args:
            bot_id: Bot ID
            owner_id: Bot 拥有者工号
            env: 环境标识

        Returns:
            处理结果列表，每个元素包含：
            - user_id: 协作者工号
            - notified: 是否通知成功

        Raises:
            BotNotFoundError: Bot 不存在
        """
        if env is None:
            env = get_current_env()

        # 1. 查询 Bot 信息
        bot = self._editor_policy.resolve_bot(bot_id=bot_id, owner_id=owner_id)
        if not bot:
            raise BotNotFoundError(f"Bot 不存在: bot_id={bot_id}, owner_id={owner_id}")

        owner_id_from_bot = bot["owner_id"]

        # 2. 提交一次 BCS 管理集同步旁路（统一通知点）。
        # 在 Bot 解析成功后、读取完整 roster 与执行旧副作用之前送出 —— 此时
        # 调用方的仓储写已提交（本回调只在业务提交成功后到达），PK 复用已解
        # 析出的 bot["id"]，不为此新增 SQL。捕获范围只有本 notifier：仓储的
        # insert/update/delete 不在 try 内，notifier 失败绝不能改变业务结果，
        # 也不打印 exception body。
        notify_bot_manager_sync(
            self._manager_sync,
            bot_pk=bot["id"],
            env=env,
            avernet_tenant=get_current_avernet_tenant(),
            reason=SyncReason.COLLABORATOR_CHANGED,
        )

        # 3. 获取所有协作者
        collaborators = self._collaborator_repo.list_by_bot(
            bot_id=bot_id,
            owner_id=owner_id_from_bot,
            env=env,
        )
        logger.info(
            "[on_collaboration_changed] Collaborators: %s",
            [{"user_id": c.user_id, "role": c.role} for c in collaborators],
        )

        # 3.5 accs 授权全量收敛推送（唯一挂载点，覆盖 add/update/remove/leave
        # 全部写入入口 —— 本回调只在仓储写提交后到达，全量推即把 accs 的
        # grants 集合推平为本地源真理）。best-effort：失败只记结构化日志，
        # 绝不改变业务结果；未配置 accs 或 Bot 尚未登记（not_registered）
        # 由服务层静默跳过，待 register 后的下一次协作者变更自然收敛。
        self._sync_collaborators_to_accs(
            bot_id=bot_id,
            owner_workno=owner_id_from_bot,
            collaborators=[(c.user_id, c.role) for c in collaborators],
        )

        # 4. 结果列表 + Passport / .credentials 同步（原第 2-5 段，原样提取）。
        return self._effects.apply(bot_id, owner_id_from_bot, collaborators)

    def _sync_collaborators_to_accs(
        self,
        *,
        bot_id: str,
        owner_workno: str,
        collaborators: List[tuple[str, str]],
    ) -> None:
        """协作者授权全量推送到 accs（best-effort，视角与 manager_sync 一致）。"""
        accs_registry = getattr(self, "_accs_registry", None)
        if accs_registry is None:
            return
        try:
            accs_registry.sync_grants(
                bot_id=bot_id,
                owner_workno=owner_workno,
                collaborators=collaborators,
            )
        except Exception as e:
            logger.error(
                "event=accs_grants_sync_failed bot_id=%s owner=%s error_type=%s error=%s",
                bot_id, owner_workno, type(e).__name__, e,
            )
