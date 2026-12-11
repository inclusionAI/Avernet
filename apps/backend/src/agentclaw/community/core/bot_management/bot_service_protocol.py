"""Service API Protocol for bot lifecycle and queries.

Mirrors the public surface of
:class:`agentclaw.community.core.bot_management.services.bot_service.BotService`
that delivery adapters depend on. Method signatures use ``*args,
**kwargs`` because the concrete service has long, evolving call sites;
conformance is enforced structurally by
``tests/architecture/test_service_api_conformance.py`` so a missing
attribute fails CI rather than only at endpoint call time.
"""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class BotServiceProtocol(Protocol):
    """Service API for bot management — surface used by HTTP routers."""

    # ── Queries ────────────────────────────────────────────────────────
    def get_bot(self, *args: Any, **kwargs: Any) -> Any: ...

    def get_bot_by_address(
        self,
        bot_id: str,
        user_id: str | None = None,
        *,
        source_bot_pk: int | None = None,
        allow_unique_bot_id: bool = False,
    ) -> Any:
        """Resource lookup; publications supply their source PK. Does not authorize an actor."""
        ...

    def validate_delete_bot(self, bot_id: str, user_id: str) -> Any:
        """Validate current ownership and deletion policy without external writes."""
        ...

    def get_bot_by_id(self, bot_id: str) -> Any: ...

    def get_bot_classification(
        self, bot_id: str, entity_id: str | None = None
    ) -> Any: ...

    def get_bot_by_ip_and_user(self, *args: Any, **kwargs: Any) -> Any: ...

    def list_bots(self, *args: Any, **kwargs: Any) -> Any: ...

    def list_bots_by_owner(self, *args: Any, **kwargs: Any) -> Any: ...

    def list_bots_by_conditions(self, *args: Any, **kwargs: Any) -> Any: ...

    def get_bots_meta_by_ids(self, *args: Any, **kwargs: Any) -> Any: ...

    def list_bots_by_owner_bot_pairs(self, *args: Any, **kwargs: Any) -> Any: ...

    def list_coding_bots_by_architect(self, *args: Any, **kwargs: Any) -> Any: ...

    def list_domain_bots(self, *args: Any, **kwargs: Any) -> Any: ...

    def search_bots(self, *args: Any, **kwargs: Any) -> Any: ...

    def check_bot_name_exists(self, *args: Any, **kwargs: Any) -> Any: ...

    def check_create_bot_preflight(self, *args: Any, **kwargs: Any) -> Any: ...

    # Whether Workspace Hosting (applicationCoding) is bound in this deployment.
    # The shared create flow consults this before Passport or persistence effects.
    def is_workspace_hosting_available(self) -> bool: ...

    # Whether the owner has no Bots yet. ``create_flow`` keeps this separate
    # from Passport selection so the response can preserve its first-Bot field.
    def is_first_bot(self, *args: Any, **kwargs: Any) -> Any: ...

    # Passport onboarding is based on the first live personal Bot, independently
    # from whether the owner already has service Bots.
    def is_first_personal_bot(self, *args: Any, **kwargs: Any) -> Any: ...

    # The ceiling creation actually enforces (per-user policy, falling back to
    # the configured allocation limit). Exposed so a surface that *reports* the
    # quota resolves it the same way, instead of re-deriving the precedence and
    # drifting from what create rejects on.
    def get_bots_ceiling_for_owner(self, *args: Any, **kwargs: Any) -> Any: ...

    def get_engine_paths(self, *args: Any, **kwargs: Any) -> Any: ...

    def get_bot_work_path(self, *args: Any, **kwargs: Any) -> Any: ...

    def get_bot_config_path(self, *args: Any, **kwargs: Any) -> Any: ...

    # ── Lifecycle / mutations ──────────────────────────────────────────
    def create_bot(self, *args: Any, **kwargs: Any) -> Any: ...

    def provision_bot(self, *args: Any, **kwargs: Any) -> Any: ...

    def update_bot(self, *args: Any, **kwargs: Any) -> Any: ...

    def update_bot_ext(self, *args: Any, **kwargs: Any) -> Any: ...

    # Trusted workbench identity-confirmation entry (public ext PATCH and the
    # owner-facing ext update both converge here): idempotently provisions the
    # accs managed team once the architect flag is committed. best-effort —
    # never converts a persisted ext write into a reported failure.
    def ensure_accs_team_on_architect_identity(
        self, bot_id: str, user_id: str
    ) -> Any: ...

    def delete_bot(self, *args: Any, **kwargs: Any) -> Any: ...

    def restart_bot(self, *args: Any, **kwargs: Any) -> Any: ...

    async def restart_bot_async(self, **kwargs: Any) -> Any:
        """Bot-shaped result; engine policy may durably accept work before completion."""
        ...

    def release_bot_for_others(self, *args: Any, **kwargs: Any) -> Any: ...

    def hot_update_passport_token_to_device(self, *args: Any, **kwargs: Any) -> Any: ...
    # Write CodeFuse token into every live runtime of a bot (fan-out + aggregate);
    # the HTTP save_codefuse_token endpoint and the async on-device refresher both call it.
    def write_codefuse_token_to_runtimes(self, *args: Any, **kwargs: Any) -> Any: ...

    # ── Bot lifecycle (called by other services / not the router) ──────
    # ``BotService`` exposes ``stop_bot`` / ``start_bot`` which are used by
    # ``OssToNasSwitchService``. They are not currently in any router but
    # are part of the cross-service surface; include them so the Protocol
    # is the single source of truth for what BotService offers consumers.
    def stop_bot(self, *args: Any, **kwargs: Any) -> Any: ...

    def start_bot(self, *args: Any, **kwargs: Any) -> Any: ...

    def update_status(self, *args: Any, **kwargs: Any) -> Any: ...
