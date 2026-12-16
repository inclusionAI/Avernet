"""SkillAuthService - 按 Skill / SkillSet 维度鉴权 & 批量申请

Migrated from: services/openclawserver/server/services/skill_auth_service.py

将 Skill 的 mcp_dependencies 展开，对每个 MCP server 进行鉴权/申请。
支持 SkillSet 级别：汇总所有 Skill 的 MCP 依赖，去重后统一鉴权/申请。
"""

from typing import Any

from injector import inject

from agentclaw.community.core.bot_management.addressing import BotAddressResolver, ResolvedBotContext
from agentclaw.community.core.bot_management.errors import (
    BotAddressNotFoundError,
    BotLookupAmbiguousError,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.skill_center.authorization_hook import BotCapabilityAuthorizationHookProtocol
from agentclaw.community.core.skill_center.errors import McpOwnerRequiredError, SkillSetAccessDeniedError
from agentclaw.community.core.skill_center.default_skill_allowlist import (
    DefaultSkillAllowlistConfig,
    DefaultSkillEligibility,
    UNRESTRICTED,
    is_platform_default_view,
)
from agentclaw.community.core.mcp.services.auth_service import MCPAuthService
from agentclaw.community.core.repository.protocols.skill_center import (
    SkillRepository,
    SkillSetRepository,
    SkillVersionRepositoryProtocol,
)
from agentclaw.community.core.skill_center.mcp_dependency_scope import (
    mcp_dependency_codes_from_version_metadata,
)
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.mcp_center import MCPCenterPlugin
from agentclaw.community.core.skill_center.skill_auth_service_protocol import SkillAuthServiceProtocol
from agentclaw.community.utils.env_utils import get_current_env


logger = get_logger()


class SkillAuthService(SkillAuthServiceProtocol):
    """Skill 维度的鉴权与权限申请服务。

    复用 MCPCenterPlugin.check_mcp_permission_detail 做单 MCP 鉴权,
    复用 MCPAuthService.apply_permission 做单 MCP 申请。
    """

    @inject
    def __init__(
        self,
        skill_repo: SkillRepository,
        skill_set_repo: SkillSetRepository,
        skill_version_repo: SkillVersionRepositoryProtocol,
        mcp_center: MCPCenterPlugin,
        mcp_auth_service: MCPAuthService,
        bot_repo: BotRepository,
        authorization: BotCapabilityAuthorizationHookProtocol,
        default_skill_allowlist: DefaultSkillAllowlistConfig = None,
    ):
        self.skill_repo = skill_repo
        self.skill_set_repo = skill_set_repo
        self.skill_version_repo = skill_version_repo
        self.mcp_center = mcp_center
        self.mcp_auth_service = mcp_auth_service
        self._default_skill_allowlist = default_skill_allowlist
        self._resolver = BotAddressResolver(bot_repo)
        self._authorization = authorization

    # ----------------------------------------------------------
    # 内部方法
    # ----------------------------------------------------------

    @staticmethod
    def _extract_server_codes(skill: dict) -> list[str]:
        """从单个 skill dict 的 mcp_dependencies 提取去重的 server_code 列表。"""
        deps = skill.get("mcp_dependencies") or []
        seen = set()
        codes = []
        for dep in deps:
            if not isinstance(dep, dict):
                continue
            code = dep.get("code") or dep.get("name") or ""
            code = code.strip()
            if code and code not in seen:
                seen.add(code)
                codes.append(code)
        return codes

    def _get_mcp_server_codes(self, skill_id: str) -> tuple[dict, list[str]]:
        """从 skill 的 mcp_dependencies 提取去重后的 server_code 列表。

        Returns:
            (skill_dict, server_codes)

        Raises:
            ValueError: skill 不存在
        """
        skill = self.skill_repo.get_by_id(skill_id)
        if not skill:
            raise ValueError(f"Skill not found: {skill_id}")
        return skill, self._effective_server_codes(skill)

    def _effective_server_codes(self, skill: dict) -> list[str]:
        """Read dependencies from the same source as Runtime resolution."""

        if not str(skill.get("git_path") or "").startswith("center://"):
            return self._extract_server_codes(skill)
        try:
            numeric_skill_id = int(skill["id"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Center Skill has no stable identity") from exc
        versions = self.skill_version_repo.list_latest_published(
            env=get_current_env(), skill_ids=(numeric_skill_id,)
        )
        if len(versions) != 1:
            raise ValueError("Center Skill has no PUBLISHED Version")
        return list(
            dict.fromkeys(
                mcp_dependency_codes_from_version_metadata(
                    versions[0].get("metadata_json")
                )
            )
        )

    # ----------------------------------------------------------
    # 公开方法
    # ----------------------------------------------------------

    def check_skill_permission(self, user_id: str, skill_id: str) -> dict[str, Any]:
        """检查用户对 Skill 所有 MCP 依赖的权限状态。

        Returns:
            {
                "skill_id": str,
                "skill_name": str,
                "authorized": bool,          # 所有 MCP 都有权限时为 True
                "mcp_details": {
                    "<server_code>": {
                        "has_permission": bool,
                        "access_level": str,
                        "tool_permissions": { ... },
                    }
                }
            }
        """
        skill, server_codes = self._get_mcp_server_codes(skill_id)
        skill_name = skill.get("name", "")

        if not server_codes:
            return {
                "skill_id": skill_id,
                "skill_name": skill_name,
                "authorized": True,
                "mcp_details": {},
            }

        mcp_details: dict[str, Any] = {}
        all_authorized = True

        for code in server_codes:
            try:
                detail = self.mcp_auth_service.check_mcp_permission_detail(user_id, code)
                mcp_details[code] = detail
                if not detail.get("has_permission"):
                    all_authorized = False
            except Exception:
                logger.exception("[SkillAuth] check failed for server_code=%s", code)
                mcp_details[code] = {
                    "has_permission": False,
                    "access_level": "",
                    "tool_permissions": {},
                    "error": f"查询失败: {code}",
                }
                all_authorized = False

        return {
            "skill_id": skill_id,
            "skill_name": skill_name,
            "authorized": all_authorized,
            "mcp_details": mcp_details,
        }

    def apply_skill_permission(
        self,
        user_id: str,
        skill_id: str,
        reason: str = "",
    ) -> dict[str, Any]:
        """为用户批量申请 Skill 所有 MCP 依赖的权限。

        Returns:
            {
                "skill_id": str,
                "skill_name": str,
                "all_authorized": bool,
                "apply_results": {
                    "<server_code>": {
                        "success": bool,
                        "process_url": str | None,
                        "error": str | None,
                        "already_authorized": bool,
                    }
                }
            }
        """

        skill, server_codes = self._get_mcp_server_codes(skill_id)
        skill_name = skill.get("name", "")

        if not server_codes:
            return {
                "skill_id": skill_id,
                "skill_name": skill_name,
                "all_authorized": True,
                "apply_results": {},
            }

        auth_svc = self.mcp_auth_service
        apply_results: dict[str, Any] = {}
        all_ok = True

        for code in server_codes:
            try:
                # 获取 MCP 详情以确定 is_public 和 tool_list
                mcp_data = self.mcp_center.get_mcp_detail(code)
                if not mcp_data:
                    apply_results[code] = {
                        "success": False,
                        "process_url": None,
                        "error": f"MCP server not found: {code}",
                        "already_authorized": False,
                    }
                    all_ok = False
                    continue

                access_level = mcp_data.get("accessLevel", "")
                is_public = access_level == "PUBLIC"
                tools = mcp_data.get("tools", [])
                tool_names = [t["name"] for t in tools if isinstance(t, dict) and t.get("name")]

                result = auth_svc.apply_permission(
                    staff_no=user_id,
                    service_code=code,
                    tool_list=tool_names,
                    is_public=is_public,
                    reason=reason,
                )

                already_authorized = (
                    result.get("success") and result.get("process_url") is None
                )
                apply_results[code] = {
                    "success": result.get("success", False),
                    "process_url": result.get("process_url"),
                    "error": result.get("error"),
                    "already_authorized": already_authorized,
                }
                if not result.get("success"):
                    all_ok = False

            except Exception:
                logger.exception("[SkillAuth] apply failed for server_code=%s", code)
                apply_results[code] = {
                    "success": False,
                    "process_url": None,
                    "error": f"申请失败: {code}",
                    "already_authorized": False,
                }
                all_ok = False

        return {
            "skill_id": skill_id,
            "skill_name": skill_name,
            "all_authorized": all_ok,
            "apply_results": apply_results,
        }

    # ----------------------------------------------------------
    # Bot 级别
    # ----------------------------------------------------------

    def _authorized_bot(
        self, user_id: str, bot_id: str, *, entity_id: str | None = None, apply: bool = False
    ) -> ResolvedBotContext:
        try:
            if entity_id:
                address = self._resolver.resolve(bot_id=bot_id, entity_id=entity_id)
            else:
                try:
                    address = self._resolver.resolve(bot_id=bot_id, legacy_owner_id=user_id)
                except BotAddressNotFoundError:
                    address = self._resolver.resolve(bot_id=bot_id, allow_unique_bot_id=True)
        except BotAddressNotFoundError as exc:
            raise ValueError(f"No skill_set found for bot: {bot_id}") from exc
        except BotLookupAmbiguousError as exc:
            raise ValueError("Bot not found or ambiguous") from exc
        if not self._authorization.can_manage_bot(
            bot_id=address.bot_id, owner_id=address.current_owner_id, actor_id=user_id
        ):
            raise SkillSetAccessDeniedError()
        if apply and user_id != address.current_owner_id:
            raise McpOwnerRequiredError()
        return address

    def _set_owner(self, user_id: str, skill_set_id: str, *, apply: bool = False) -> str | None:
        row = self.skill_set_repo.get_by_id(skill_set_id)
        if row is None:
            # Legacy callers expect an empty projection without any membership lookup.
            return None
        # Shared defaults have no unique owner. Resolve them via the Bot endpoint.
        if is_platform_default_view(row) or not row.get("user_id") or not row.get("bolt_id"):
            raise ValueError("SkillSet has no associated Bot")
        return self._authorized_bot(
            user_id, str(row["bolt_id"]), entity_id=str(row["user_id"]), apply=apply
        ).current_owner_id

    def _collect_bot_mcp_codes(
        self, address: ResolvedBotContext
    ) -> tuple[list[dict], list[str]]:
        """Include shared platform Defaults and only this entity's private sets."""
        bot_id = address.bot_id
        rows = self.skill_set_repo.list_all(user_id=address.entity_id, bolt_id=bot_id)
        # list_all also returns defaults and builtins belonging to other Bots.
        skill_sets = [
            row for row in rows
            if is_platform_default_view(row)
            or (row.get("user_id") == address.entity_id and row.get("bolt_id") == bot_id)
        ]
        if not skill_sets:
            raise ValueError(f"No skill_set found for bot: {bot_id}")

        eligibility = UNRESTRICTED
        if self._default_skill_allowlist is not None and any(map(is_platform_default_view, skill_sets)):
            snapshot = self._default_skill_allowlist.load()
            if snapshot.rules:
                eligibility = DefaultSkillEligibility(
                    snapshot, address.current_owner_id
                )

        seen: set[str] = set()
        all_codes: list[str] = []

        for ss in skill_sets:
            ss_id = str(ss.get("id", ""))

            # 路径 1: skill_set 直接关联的 MCP
            mcp_servers = self.skill_set_repo.get_mcp_servers_in_set(ss_id)
            for mcp in mcp_servers:
                code = (mcp.get("server_code") or "").strip()
                if code and code not in seen:
                    seen.add(code)
                    all_codes.append(code)

            # 路径 2: skill_set 内 skill 的 mcp_dependencies
            skills = self.skill_set_repo.get_skills_in_set(ss_id)
            if eligibility.snapshot.rules and is_platform_default_view(ss):
                skills = [skill for skill in (skills or []) if eligibility.is_allowed(int(skill["id"]))]
            for sk in (skills or []):
                for code in self._effective_server_codes(sk):
                    if code not in seen:
                        seen.add(code)
                        all_codes.append(code)

        return skill_sets, all_codes

    def check_bot_permission(self, user_id: str, bot_id: str) -> dict[str, Any]:
        """查询 Bot 当前所有者对 Bot 所有 MCP 依赖的权限状态。

        Args:
            user_id: 用户工号
            bot_id: Bot 标识 (对应 ac_skill_set.bolt_id)

        Returns:
            {
                "bot_id": str,
                "authorized": bool,          # 所有 MCP 都有权限时为 True
                "mcp_details": {
                    "<server_code>": {
                        "has_permission": bool,
                        "access_level": str,
                        "tool_permissions": { ... },
                    }
                }
            }
        """
        address = self._authorized_bot(user_id, bot_id)
        _skill_sets, server_codes = self._collect_bot_mcp_codes(address)

        if not server_codes:
            return {
                "bot_id": bot_id,
                "authorized": True,
                "mcp_details": {},
            }

        mcp_details: dict[str, Any] = {}
        all_authorized = True

        for code in server_codes:
            try:
                detail = self.mcp_auth_service.check_mcp_permission_detail(address.current_owner_id, code)
                mcp_details[code] = detail
                if not detail.get("has_permission"):
                    all_authorized = False
            except Exception:
                logger.exception("[SkillAuth][bot] check failed for server_code=%s", code)
                mcp_details[code] = {
                    "has_permission": False,
                    "access_level": "",
                    "tool_permissions": {},
                    "error": f"查询失败: {code}",
                }
                all_authorized = False

        return {
            "bot_id": bot_id,
            "authorized": all_authorized,
            "mcp_details": mcp_details,
        }

    def apply_bot_permission(
        self,
        user_id: str,
        bot_id: str,
        reason: str = "",
    ) -> dict[str, Any]:
        """仅允许 Bot 当前所有者批量申请 Bot 所有 MCP 依赖的权限。

        每个 MCP server 只申请一次。

        Args:
            user_id: 用户工号
            bot_id: Bot 标识 (对应 ac_skill_set.bolt_id)
            reason: 申请原因

        Returns:
            {
                "bot_id": str,
                "all_authorized": bool,
                "apply_results": {
                    "<server_code>": {
                        "success": bool,
                        "process_url": str | None,
                        "error": str | None,
                        "already_authorized": bool,
                    }
                }
            }
        """

        address = self._authorized_bot(user_id, bot_id, apply=True)
        _skill_sets, server_codes = self._collect_bot_mcp_codes(address)

        if not server_codes:
            return {
                "bot_id": bot_id,
                "all_authorized": True,
                "apply_results": {},
            }

        auth_svc = self.mcp_auth_service
        apply_results: dict[str, Any] = {}
        all_ok = True

        for code in server_codes:
            try:
                mcp_data = self.mcp_center.get_mcp_detail(code)
                if not mcp_data:
                    apply_results[code] = {
                        "success": False,
                        "process_url": None,
                        "error": f"MCP server not found: {code}",
                        "already_authorized": False,
                    }
                    all_ok = False
                    continue

                access_level = mcp_data.get("accessLevel", "")
                is_public = access_level == "PUBLIC"
                tools = mcp_data.get("tools", [])
                tool_names = [t["name"] for t in tools if isinstance(t, dict) and t.get("name")]

                result = auth_svc.apply_permission(
                    staff_no=address.current_owner_id,
                    service_code=code,
                    tool_list=tool_names,
                    is_public=is_public,
                    reason=reason,
                )

                already_authorized = (
                    result.get("success") and result.get("process_url") is None
                )
                apply_results[code] = {
                    "success": result.get("success", False),
                    "process_url": result.get("process_url"),
                    "error": result.get("error"),
                    "already_authorized": already_authorized,
                }
                if not result.get("success"):
                    all_ok = False

            except Exception:
                logger.exception("[SkillAuth][bot] apply failed for server_code=%s", code)
                apply_results[code] = {
                    "success": False,
                    "process_url": None,
                    "error": f"申请失败: {code}",
                    "already_authorized": False,
                }
                all_ok = False

        return {
            "bot_id": bot_id,
            "all_authorized": all_ok,
            "apply_results": apply_results,
        }

    # ----------------------------------------------------------
    # SkillSet 级别
    # ----------------------------------------------------------

    def _collect_skill_set_mcp_codes(
        self, skill_set_id: str
    ) -> tuple[list[dict], list[str], dict[str, list[str]]]:
        """获取 skill_set 下所有 skill 并汇总去重的 MCP server_code。

        Returns:
            (skills, all_server_codes, skill_to_codes)
            - skills: skill_set 内的 skill 列表
            - all_server_codes: 去重后的全局 server_code 列表
            - skill_to_codes: { skill_id: [server_code, ...] }

        Raises:
            ValueError: skill_set 不存在或无法获取
        """
        skills = self.skill_set_repo.get_skills_in_set(skill_set_id)
        if skills is None:
            raise ValueError(f"SkillSet not found: {skill_set_id}")

        seen = set()
        all_codes: list[str] = []
        skill_to_codes: dict[str, list[str]] = {}

        for sk in skills:
            codes = self._effective_server_codes(sk)
            skill_to_codes[str(sk.get("id", ""))] = codes
            for c in codes:
                if c not in seen:
                    seen.add(c)
                    all_codes.append(c)

        return skills, all_codes, skill_to_codes

    def check_skill_set_permission(
        self, user_id: str, skill_set_id: str
    ) -> dict[str, Any]:
        """检查 Bot 当前所有者对 SkillSet 内所有 Skill 的 MCP 依赖权限。

        每个 MCP server 只查询一次，结果按 skill 维度聚合。

        Returns:
            {
                "skill_set_id": str,
                "authorized": bool,
                "skills": {
                    "<skill_id>": {
                        "skill_name": str,
                        "authorized": bool,
                        "mcp_details": { "<server_code>": { ... } }
                    }
                },
                "mcp_summary": {
                    "<server_code>": { "has_permission": bool, ... }
                }
            }
        """
        owner_id = self._set_owner(user_id, skill_set_id)
        if owner_id is None:
            return {"skill_set_id": skill_set_id, "authorized": True, "skills": {}, "mcp_summary": {}}
        skills, all_codes, skill_to_codes = self._collect_skill_set_mcp_codes(skill_set_id)

        # 1. 批量查询所有唯一 MCP server（每个只查一次）
        mcp_cache: dict[str, dict[str, Any]] = {}
        for code in all_codes:
            try:
                mcp_cache[code] = self.mcp_auth_service.check_mcp_permission_detail(owner_id, code)
            except Exception:
                logger.exception("[SkillAuth][set] check failed for server_code=%s", code)
                mcp_cache[code] = {
                    "has_permission": False,
                    "access_level": "",
                    "tool_permissions": {},
                    "error": f"查询失败: {code}",
                }

        # 2. 按 skill 聚合
        all_authorized = True
        skills_result: dict[str, Any] = {}

        for sk in skills:
            sid = str(sk.get("id", ""))
            codes = skill_to_codes.get(sid, [])
            sk_authorized = True
            sk_details: dict[str, Any] = {}

            for c in codes:
                detail = mcp_cache.get(c, {})
                sk_details[c] = detail
                if not detail.get("has_permission"):
                    sk_authorized = False

            if not sk_authorized:
                all_authorized = False

            skills_result[sid] = {
                "skill_name": sk.get("name", ""),
                "authorized": sk_authorized,
                "mcp_details": sk_details,
            }

        return {
            "skill_set_id": skill_set_id,
            "authorized": all_authorized,
            "skills": skills_result,
            "mcp_summary": mcp_cache,
        }

    def apply_skill_set_permission(
        self,
        user_id: str,
        skill_set_id: str,
        reason: str = "",
    ) -> dict[str, Any]:
        """仅允许 Bot 当前所有者批量申请 SkillSet 内所有 MCP 依赖的权限。

        每个 MCP server 只申请一次，结果按 skill 维度聚合。

        Returns:
            {
                "skill_set_id": str,
                "all_authorized": bool,
                "skills": {
                    "<skill_id>": {
                        "skill_name": str,
                        "all_authorized": bool,
                        "mcp_codes": [str, ...]
                    }
                },
                "apply_results": {
                    "<server_code>": {
                        "success": bool,
                        "process_url": str | None,
                        "error": str | None,
                        "already_authorized": bool,
                    }
                }
            }
        """

        owner_id = self._set_owner(user_id, skill_set_id, apply=True)
        if owner_id is None:
            return {"skill_set_id": skill_set_id, "all_authorized": True, "skills": {}, "apply_results": {}}
        skills, all_codes, skill_to_codes = self._collect_skill_set_mcp_codes(skill_set_id)

        if not all_codes:
            skills_result = {
                str(sk.get("id", "")): {
                    "skill_name": sk.get("name", ""),
                    "all_authorized": True,
                    "mcp_codes": [],
                }
                for sk in skills
            }
            return {
                "skill_set_id": skill_set_id,
                "all_authorized": True,
                "skills": skills_result,
                "apply_results": {},
            }

        auth_svc = self.mcp_auth_service
        apply_results: dict[str, Any] = {}
        all_ok = True

        for code in all_codes:
            try:
                mcp_data = self.mcp_center.get_mcp_detail(code)
                if not mcp_data:
                    apply_results[code] = {
                        "success": False,
                        "process_url": None,
                        "error": f"MCP server not found: {code}",
                        "already_authorized": False,
                    }
                    all_ok = False
                    continue

                access_level = mcp_data.get("accessLevel", "")
                is_public = access_level == "PUBLIC"
                tools = mcp_data.get("tools", [])
                tool_names = [t["name"] for t in tools if isinstance(t, dict) and t.get("name")]

                result = auth_svc.apply_permission(
                    staff_no=owner_id,
                    service_code=code,
                    tool_list=tool_names,
                    is_public=is_public,
                    reason=reason,
                )

                already_authorized = (
                    result.get("success") and result.get("process_url") is None
                )
                apply_results[code] = {
                    "success": result.get("success", False),
                    "process_url": result.get("process_url"),
                    "error": result.get("error"),
                    "already_authorized": already_authorized,
                }
                if not result.get("success"):
                    all_ok = False

            except Exception:
                logger.exception("[SkillAuth][set] apply failed for server_code=%s", code)
                apply_results[code] = {
                    "success": False,
                    "process_url": None,
                    "error": f"申请失败: {code}",
                    "already_authorized": False,
                }
                all_ok = False

        # 按 skill 聚合结果
        skills_result: dict[str, Any] = {}

        for sk in skills:
            sid = str(sk.get("id", ""))
            codes = skill_to_codes.get(sid, [])
            sk_ok = all(
                apply_results.get(c, {}).get("success", False) for c in codes
            ) if codes else True

            skills_result[sid] = {
                "skill_name": sk.get("name", ""),
                "all_authorized": sk_ok,
                "mcp_codes": codes,
            }

        return {
            "skill_set_id": skill_set_id,
            "all_authorized": all_ok,
            "skills": skills_result,
            "apply_results": apply_results,
        }
