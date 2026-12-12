"""SelfIssuedPassportPlugin — community bot-credential broker.

The corp ``PassportPlugin`` brokers per-bot "agent passport" credentials through
tcauthmng/AgentPass. A community deployment is the sole authority over its own
bots, so it **self-issues** those credentials locally: a deterministic, stateless
function of ``bot_id`` — no external approval system, no consent step, no I/O.

This is a real, deployable implementation (not a ``MockSeam`` test double). The
issued ``token`` / ``agent_code`` are stable per ``bot_id`` because they are
persisted (``bot.ext.passport``) and re-read; the token is an inert bearer
placeholder (the community sandbox runs ``auth.mode=none`` and the corp egress
gateways it would target do not exist), so any stable opaque value suffices.
"""

from __future__ import annotations

from typing import Any, Optional

from injector import inject

from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.log import get_logger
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

from agentclaw.community.core.repository.protocols.bot import BotRepository


logger = get_logger()


def _token_for(bot_id: str) -> str:
    return f"community-passport-{bot_id}"


class SelfIssuedPassportPlugin(PassportPlugin):
    """Self-issuing passport broker: always ISSUED, allow-all, deterministic."""

    @inject
    def __init__(self, bots: "BotRepository | None" = None) -> None:
        # Optional so a bare plugin still works in tests and in compositions
        # with no repository; without it an inheriting Bot cannot be told
        # apart from an ordinary one.
        self._bots = bots
        self._cli_scopes: dict[tuple[str, str, str], list[CliItem]] = {}

    def _subject_id(self, bot_id: str, owner_workno: str) -> str:
        """The id whose passport this Bot presents.

        An identity-inheriting Bot presents a copy of its source's passport;
        nothing was issued under its own id, so returning that id would
        fabricate an identity. Resolution lives here, at the plugin boundary,
        so no caller has to know about inheritance.
        """
        if self._bots is None:
            return bot_id
        try:
            bot = self._bots.get_by_id_and_owner(bot_id, owner_workno)
        except Exception:  # noqa: BLE001 — a lookup failure is not a passport answer
            return bot_id
        return str((bot or {}).get("identity_bot_id") or bot_id)

    def update_passport(
        self,
        bot_id: str,
        user_id: str,
        bot_name: Optional[str] = None,
        bot_desc: Optional[str] = None,
        bot_llm: Optional[str] = None,
        engine_type: Optional[str] = None,
        access_mode: Optional[str] = None,
        admins: Optional[list[str]] = None,
        resource_scope: Optional[PassportResourceScope] = None,
        bot_type: Optional[str] = None,
    ) -> None:
        # No external registry to notify — scope/admin changes are a no-op.
        # ``unpack_resource_scope`` is still called so a malformed scope raises
        # the same ValueError the corp impl would, keeping callers honest.
        unpack_resource_scope(resource_scope)

    def update_mcp_identity_to_agent_principal(
        self,
        *,
        bot_id: str,
        user_id: str,
        mcp_items: list[McpScopeItem],
    ) -> None:
        self._validate_mcp_identity_items(mcp_items)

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
        bot_name: Optional[str] = None,
        bot_desc: Optional[str] = None,
        bot_llm: Optional[str] = None,
        engine_type: Optional[str] = None,
        access_mode: Optional[str] = None,
        device_token: Optional[str] = None,
        workspace_path: Optional[str] = None,
        admins: Optional[list[str]] = None,
        cli_items: Optional[list[CliItem]] = None,
        *,
        target_env: Optional[str] = None,
        bot_type: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        validate_passport_target_env(target_env)
        return self._issue(bot_id)

    def apply_agent_passport(
        self,
        bot_id: str,
        owner_workno: str,
        mcp_codes: list[str],
        bot_name: Optional[str] = None,
        bot_desc: Optional[str] = None,
        bot_llm: Optional[str] = None,
        engine_type: Optional[str] = None,
        access_mode: Optional[str] = None,
        device_token: Optional[str] = None,
        workspace_path: Optional[str] = None,
        admins: Optional[list[str]] = None,
        cli_items: Optional[list[CliItem]] = None,
        bot_type: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        return self._issue(bot_id)

    def reissue_agent_credentials(
        self,
        *,
        bot_id: str,
        owner_workno: str,
        entity_id: str,
        execution_workno: str,
        bot_name: Optional[str] = None,
        bot_desc: Optional[str] = None,
        engine_type: Optional[str] = None,
        target_env: Optional[str] = None,
        handoff_operation_id: str | None = None,
        expected_credential_id: str | None = None,
        bot_type: str | None = None,
    ) -> Optional[dict[str, Any]]:
        validate_passport_target_env(target_env)
        if handoff_operation_id is not None or expected_credential_id is not None:
            from agentclaw.community.plugin_api.passport import PassportError

            raise PassportError(
                "Derived community credentials do not support generation retirement"
            )
        result = self._issue(bot_id)
        result.update(
            status="ISSUED",
            entity_id=entity_id,
            execution_workno=execution_workno,
        )
        return result

    def query_handoff_passport(
        self, *, bot_id: str, owner_workno: str, entity_id: str,
    ) -> dict[str, Any] | None:
        # Self-issued credentials have no persisted historical handoff snapshot.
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
            "Derived community credentials cannot retire selected generations"
        )

    def destroy_passport(self, bot_id: str, owner_workno: str) -> None:
        self._cli_scopes.pop((get_current_avernet_tenant(), bot_id, owner_workno), None)

    def query_auth_status(
        self,
        bot_id: str,
        owner_workno: str,
        *,
        target_env: Optional[str] = None,
        entity_id: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        validate_passport_target_env(target_env)
        return {"status": "ISSUED", "token": _token_for(bot_id)}

    def query_token(
        self,
        bot_id: str,
        owner_workno: str,
        *,
        target_env: Optional[str] = None,
        entity_id: Optional[str] = None,
    ) -> Optional[str]:
        validate_passport_target_env(target_env)
        return _token_for(bot_id)

    def query_agent_passport(
        self,
        bot_id: str,
        owner_workno: str,
        *,
        target_env: Optional[str] = None,
        entity_id: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        validate_passport_target_env(target_env)
        subject_id = self._subject_id(bot_id, owner_workno)
        return {
            "agent_id": subject_id,
            "agent_code": subject_id,
            "status": "ISSUED",
            "access_mode": None,
            "mcps": [],
            "clis": [
                dict(item) for item in self._cli_scopes.get((get_current_avernet_tenant(), bot_id, owner_workno), ())
            ],
        }

    def query_passport_clis(
        self,
        bot_id: str,
        owner_workno: str,
    ) -> list[CliItem]:
        return extract_cli_items(self.query_agent_passport(bot_id, owner_workno))

    def save_sub_resources(
        self,
        bot_id: str,
        owner_workno: str,
        sub_resources: list[SubResourceItem],
    ) -> bool:
        # No external permission backend in the community build — no-op.
        logger.debug(
            "[SelfIssuedPassportPlugin] save_sub_resources → no-op "
            "(bot_id=%s, count=%d)",
            bot_id,
            len(sub_resources),
        )
        return True

    # -- internal --------------------------------------------------------------

    @staticmethod
    def _validate_mcp_identity_items(mcp_items: list[McpScopeItem]) -> None:
        if any(
            not item.get("mcp_code")
            or item.get("identity_mode") not in {"owner", "caller"}
            for item in mcp_items
        ):
            raise ValueError("invalid MCP identity scope")

    @staticmethod
    def _issue(bot_id: str) -> dict[str, Any]:
        # No consent step: a non-empty token + agent_code so create_bot never
        # enters the "need authorization" branch and device bootstrap succeeds.
        return {
            "token": _token_for(bot_id),
            "agent_code": bot_id,
            "iframe_url": None,
            "redirect_url": None,
        }
