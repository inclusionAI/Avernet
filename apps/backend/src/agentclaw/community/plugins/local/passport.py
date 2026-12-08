"""Local mock PassportPlugin."""

from __future__ import annotations

from typing import Any

from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.impl_registry import Flavor, Mode, plugin_impl
from agentclaw.community.plugin_api.passport import (
    CliItem,
    McpScopeItem,
    PassportPlugin,
    PassportResourceScope,
    SubResourceItem,
    extract_cli_items,
    unpack_resource_scope,
    validate_passport_target_env,
)
from agentclaw.community.plugins.local._mock_seam import MockSeam


logger = get_logger()


@plugin_impl(
    mode=Mode.LOCAL,
    flavor=Flavor.FAKE,
    rationale="no I/O",
)
class LocalPassportPlugin(MockSeam, PassportPlugin):
    """Local Mock 实现 —— 不代表 AgentPass 真集成。

    Passport 使用 mock token 和进程内 CLI scope，CLI 更新可供后续查询回读。
    """

    def __init__(self) -> None:
        self._cli_scopes: dict[tuple[str, str, str], list[CliItem]] = {}

    def update_passport(
        self,
        bot_id: str,
        user_id: str,
        bot_name: str | None = None,
        bot_desc: str | None = None,
        bot_llm: str | None = None,
        engine_type: str | None = None,
        access_mode: str | None = None,
        admins: list[str] | None = None,
        resource_scope: PassportResourceScope | None = None,
        bot_type: str | None = None,
    ) -> None:
        mcp_codes, cli_items = unpack_resource_scope(resource_scope)
        logger.info(
            "[LocalPassportUpdate] update_passport: bot_id=%s, user_id=%s, "
            "mcp_codes=%s, cli_items=%s, engine_type=%s, access_mode=%s, "
            "admins=%s",
            bot_id,
            user_id,
            mcp_codes,
            cli_items,
            engine_type,
            access_mode,
            admins,
        )

    def update_mcp_identity_to_agent_principal(
        self,
        *,
        bot_id: str,
        user_id: str,
        mcp_items: list[McpScopeItem],
    ) -> None:
        if any(
            not item.get("mcp_code")
            or item.get("identity_mode") not in {"owner", "caller"}
            for item in mcp_items
        ):
            raise ValueError("invalid MCP identity scope")
        logger.info(
            "[LocalPassportUpdate] update_mcp_identity_to_agent_principal: "
            "bot_id=%s, user_id=%s, mcp_count=%s",
            bot_id,
            user_id,
            len(mcp_items),
        )

    def update_cli_identity_to_agent_principal(
        self,
        *,
        bot_id: str,
        user_id: str,
        cli_items: list[CliItem],
    ) -> None:
        _, normalized = unpack_resource_scope({"cli_items": cli_items, "cli_only": True})
        self._cli_scopes[get_current_avernet_tenant(), bot_id, user_id] = normalized

    def apply_first_agent_passport(
        self,
        bot_id: str,
        owner_workno: str,
        mcp_codes: list[str],
        bot_name: str | None = None,
        bot_desc: str | None = None,
        bot_llm: str | None = None,
        engine_type: str | None = None,
        access_mode: str | None = None,
        device_token: str | None = None,
        workspace_path: str | None = None,
        admins: list[str] | None = None,
        cli_items: list[CliItem] | None = None,
        *,
        target_env: str | None = None,
        bot_type: str | None = None,
    ) -> dict[str, Any] | None:
        validate_passport_target_env(target_env)
        logger.info(
            "[LocalPassportUpdate] apply_first_agent_passport: bot_id=%s, "
            "owner_workno=%s, engine_type=%s, access_mode=%s, device_token=%s, "
            "workspace_path=%s, admins=%s, cli_items=%s",
            bot_id,
            owner_workno,
            engine_type,
            access_mode,
            device_token,
            workspace_path,
            admins,
            cli_items,
        )
        return {
            "token": f"mock_token_first_{bot_id}",
            "iframe_url": None,
            "redirect_url": None,
            "agent_code": f"local_{bot_id}",
        }

    def apply_agent_passport(
        self,
        bot_id: str,
        owner_workno: str,
        mcp_codes: list[str],
        bot_name: str | None = None,
        bot_desc: str | None = None,
        bot_llm: str | None = None,
        engine_type: str | None = None,
        access_mode: str | None = None,
        device_token: str | None = None,
        workspace_path: str | None = None,
        admins: list[str] | None = None,
        cli_items: list[CliItem] | None = None,
        bot_type: str | None = None,
    ) -> dict[str, Any] | None:
        logger.info(
            "[LocalPassportUpdate] apply_agent_passport: bot_id=%s, "
            "owner_workno=%s, engine_type=%s, access_mode=%s, device_token=%s, "
            "workspace_path=%s, admins=%s, cli_items=%s",
            bot_id,
            owner_workno,
            engine_type,
            access_mode,
            device_token,
            workspace_path,
            admins,
            cli_items,
        )
        return {
            "token": f"mock_token_nonfirst_{bot_id}",
            "iframe_url": None,
            "redirect_url": None,
            "agent_code": f"local_{bot_id}",
        }

    def reissue_agent_credentials(
        self,
        *,
        bot_id: str,
        owner_workno: str,
        entity_id: str,
        execution_workno: str,
        bot_name: str | None = None,
        bot_desc: str | None = None,
        engine_type: str | None = None,
        target_env: str | None = None,
        handoff_operation_id: str | None = None,
        expected_credential_id: str | None = None,
        bot_type: str | None = None,
    ) -> dict[str, Any] | None:
        validate_passport_target_env(target_env)
        if handoff_operation_id is not None or expected_credential_id is not None:
            from agentclaw.community.plugin_api.passport import PassportError

            raise PassportError("Local Passport does not support owner handoff")
        logger.info(
            "[LocalPassportUpdate] reissue_agent_credentials: bot_id=%s, "
            "owner_workno=%s, entity_id=%s, execution_workno=%s",
            bot_id,
            owner_workno,
            entity_id,
            execution_workno,
        )
        return {
            "status": "ISSUED",
            "agent_id": f"local|{entity_id}|{bot_id}",
            "agent_code": f"local_{bot_id}",
            "token": f"mock_token_reissued_{bot_id}",
        }

    def query_handoff_passport(
        self, *, bot_id: str, owner_workno: str, entity_id: str,
    ) -> dict[str, Any] | None:
        # Local Passport has no durable credential history or handoff capability.
        return None

    def owner_handoff_supported(
        self, *, bot_id: str, owner_workno: str, entity_id: str
    ) -> bool:
        return False

    def retire_agent_credentials(
        self,
        *,
        bot_id: str,
        owner_workno: str,
        entity_id: str,
        keep_credential_id: str,
        handoff_operation_id: str,
    ) -> None:
        from agentclaw.community.plugin_api.passport import PassportError

        raise PassportError(
            "Local Passport cannot acknowledge real credential retirement"
        )

    def destroy_passport(self, bot_id: str, owner_workno: str) -> None:
        self._cli_scopes.pop((get_current_avernet_tenant(), bot_id, owner_workno), None)
        logger.info(
            "[LocalPassportUpdate] destroy_passport: bot_id=%s, owner_workno=%s",
            bot_id,
            owner_workno,
        )

    def query_auth_status(
        self,
        bot_id: str,
        owner_workno: str,
        *,
        target_env: str | None = None,
        entity_id: str | None = None,
    ) -> dict[str, Any] | None:
        validate_passport_target_env(target_env)
        logger.info(
            "[LocalPassportUpdate] query_auth_status: bot_id=%s, owner_workno=%s",
            bot_id,
            owner_workno,
        )
        return {
            "status": "ISSUED",
            "token": f"mock_token_status_{bot_id}",
        }

    def query_token(
        self,
        bot_id: str,
        owner_workno: str,
        *,
        target_env: str | None = None,
        entity_id: str | None = None,
    ) -> str | None:
        validate_passport_target_env(target_env)
        logger.info(
            "[LocalPassportUpdate] query_token: bot_id=%s, owner_workno=%s",
            bot_id,
            owner_workno,
        )
        return f"mock_token_{bot_id}"

    def query_agent_passport(
        self,
        bot_id: str,
        owner_workno: str,
        *,
        target_env: str | None = None,
        entity_id: str | None = None,
    ) -> dict[str, Any] | None:
        validate_passport_target_env(target_env)
        logger.info(
            "[LocalPassportUpdate] query_agent_passport: bot_id=%s, owner_workno=%s",
            bot_id,
            owner_workno,
        )
        return {
            "agent_id": bot_id,
            # An issued Passport carries an identity: ``query_auth_status``
            # above answers ISSUED for every bot, and completion rejects an
            # issued authorization whose agent_code is missing
            # (``create_flow._require_agent_code``). A ``None`` here made the
            # stub contradict itself — every test/singlebox creation that ran
            # the real completion path answered 502.
            "agent_code": f"mock_agent_code_{bot_id}",
            "credential_id": None,
            "expire_at": None,
            "engine_type": None,
            "access_mode": None,
            "mcps": [],
            "clis": [
                dict(item) for item in self._cli_scopes.get((get_current_avernet_tenant(), bot_id, owner_workno), ())
            ],
            "skills": [],
            "certificate_url": None,
            "admins": [],
        }

    def freeze_agent_passport(
        self,
        bot_id: str,
        owner_workno: str,
        reason: str,
    ) -> None:
        logger.info(
            "[LocalPassportUpdate] freeze_agent_passport: bot_id=%s, owner_workno=%s, reason=%s",
            bot_id,
            owner_workno,
            reason,
        )

    def unfreeze_agent_passport(
        self,
        bot_id: str,
        owner_workno: str,
        reason: str,
    ) -> None:
        logger.info(
            "[LocalPassportUpdate] unfreeze_agent_passport: bot_id=%s, owner_workno=%s, reason=%s",
            bot_id,
            owner_workno,
            reason,
        )

    def offline_agent_identity_credential(
        self,
        bot_id: str,
        owner_workno: str,
        reason: str,
    ) -> dict[str, Any] | None:
        logger.info(
            "[LocalPassportUpdate] offline_agent_identity_credential: "
            "bot_id=%s, owner_workno=%s, reason=%s",
            bot_id,
            owner_workno,
            reason,
        )
        return {
            "agent_code": f"local_{bot_id}",
            "principal_status": "OFFLINE",
        }

    def online_agent_identity_credential(
        self,
        bot_id: str,
        owner_workno: str,
        reason: str,
    ) -> dict[str, Any] | None:
        logger.info(
            "[LocalPassportUpdate] online_agent_identity_credential: "
            "bot_id=%s, owner_workno=%s, reason=%s",
            bot_id,
            owner_workno,
            reason,
        )
        return {
            "agent_code": f"local_{bot_id}",
            "principal_status": "ONLINE",
        }

    def query_passport_clis(
        self,
        bot_id: str,
        owner_workno: str,
    ) -> list[CliItem]:
        logger.info(
            "[LocalPassportUpdate] query_passport_clis: bot_id=%s, owner_workno=%s",
            bot_id,
            owner_workno,
        )
        return extract_cli_items(self.query_agent_passport(bot_id, owner_workno))

    def save_sub_resources(
        self,
        bot_id: str,
        owner_workno: str,
        sub_resources: list["SubResourceItem"],
    ) -> bool:
        # Local mock: no tcauthmng write, just log and succeed.
        logger.info(
            "[LocalPassportUpdate] save_sub_resources: bot_id=%s, count=%d",
            bot_id,
            len(sub_resources),
        )
        return True
