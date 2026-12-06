"""Bootstrap-time convergence of the overwrite-style Passport resource scope."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import time
from typing import Any

from agentclaw.community.core.mcp.services.cli_capabilities import (
    CliCapabilityManifestResolver,
    merge_cli_scope,
)
from agentclaw.community.core.mcp.services.cli_defaults import (
    default_cli_items,
    excluded_default_cli_codes,
)
from agentclaw.community.core.repository.protocols.identity import (
    CallerIdentityRepositoryProtocol,
)
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.cache import CachePlugin
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.plugin_api.passport import (
    CliItem,
    McpScopeItem,
    PassportPlugin,
    PassportResourceScope,
    extract_cli_items,
)


logger = get_logger()


class CliGrantBusyError(RuntimeError):
    """Another worker is extending this Bot's CLI grants."""


@dataclass(frozen=True, slots=True)
class CliScopeReconcileResult:
    """Non-sensitive Bootstrap projection consumed by the managed installer."""

    cli_codes: tuple[str, ...]
    manifest_version: str
    manifest_digest: str
    updated: bool
    default_cli_codes: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class _CliScopeSnapshot:
    """One complete Passport snapshot normalized for an overwrite writer."""

    historical_cli_items: list[CliItem]
    historical_mcp_items: list[McpScopeItem]
    cli_items: list[CliItem]
    mcp_items: list[McpScopeItem]
    resource_scope: PassportResourceScope

    @property
    def changed(self) -> bool:
        return (
            self.cli_items != self.historical_cli_items
            or self.mcp_items != self.historical_mcp_items
        )


class CliPassportScopeReconciler:
    """The one Bootstrap writer for YAML Default CLI scope."""

    def __init__(
        self,
        *,
        passport_plugin: PassportPlugin,
        identity_repository: CallerIdentityRepositoryProtocol,
        manifest_resolver: CliCapabilityManifestResolver | None = None,
        grant_cache: CachePlugin | None = None,
    ) -> None:
        self._passport_plugin = passport_plugin
        self._identity_repository = identity_repository
        self._manifest_resolver = manifest_resolver or CliCapabilityManifestResolver()
        self._grant_cache = grant_cache

    def current_passport_cli_items(self, *, bot: Mapping[str, Any]) -> list[CliItem]:
        """Read the validated current CLI scope without mutating Passport."""
        _required_text(bot, "active_engine")
        if bot.get("template_type") is not None and not isinstance(bot["template_type"], str):
            raise ValueError("Bot template_type is invalid")
        return extract_cli_items(self._passport_plugin.query_agent_passport(
            _required_text(bot, "bot_id"), _required_text(bot, "owner_id"),
        ))

    def supports_profile(self, *, bot: Mapping[str, Any]) -> bool:
        """Return whether this Bot is in the phase-one Default CLI profile."""
        engine_type = _required_text(bot, "active_engine")
        template_type = bot.get("template_type")
        if template_type is not None and not isinstance(template_type, str):
            return False
        return self._manifest_resolver.is_supported_profile(engine_type, template_type)

    def reconcile(
        self,
        *,
        bot: Mapping[str, Any],
        force_update: bool = False,
        requested_cli_identity_modes: Mapping[str, str] | None = None,
    ) -> CliScopeReconcileResult:
        """Merge complete scope, applying authorized request-local CLI intent last.

        Bootstrap omits intent and retains historical identities. A mutation
        supplies its normalized target because owner deletes the sparse row.
        """
        started = time.monotonic()
        bot_id = _required_text(bot, "bot_id")
        owner_id = _required_text(bot, "owner_id")
        engine_type = _required_text(bot, "active_engine")
        template_type = bot.get("template_type")
        if template_type is not None and not isinstance(template_type, str):
            raise ValueError("Bot template_type is invalid")
        profile_items = self._applicable_defaults(bot)
        logger.info(
            "cli_passport_reconcile_requested bot_id=%s engine_type=%s template_type=%s "
            "required_cli_codes=%s requested_cli_identity_modes=%s",
            bot_id, engine_type, template_type, [item["cli_code"] for item in profile_items],
            requested_cli_identity_modes or {},
        )
        try:
            snapshot = self._build_snapshot(bot, requested_cli_identity_modes, default_items=profile_items)
            updated = snapshot.changed or force_update
            if updated:
                self._write(bot_id=bot_id, owner_id=owner_id, engine_type=engine_type, snapshot=snapshot)
        except Exception as exc:
            logger.error(
                "cli_passport_reconcile_failed bot_id=%s engine_type=%s error_type=%s duration_ms=%s",
                bot_id, engine_type, type(exc).__name__, int((time.monotonic() - started) * 1000),
            )
            raise
        logger.info(
            "cli_passport_reconcile_succeeded bot_id=%s engine_type=%s updated=%s cli_codes=%s duration_ms=%s",
            bot_id,
            engine_type,
            updated,
            [item["cli_code"] for item in snapshot.cli_items],
            int((time.monotonic() - started) * 1000),
        )
        return CliScopeReconcileResult(
            cli_codes=tuple(str(item["cli_code"]) for item in snapshot.cli_items),
            manifest_version=self._manifest_resolver.manifest_version,
            manifest_digest=self._manifest_resolver.manifest_digest,
            updated=updated,
            default_cli_codes=tuple(str(item["cli_code"]) for item in profile_items),
        )

    def _applicable_defaults(self, bot: Mapping[str, Any]) -> list[dict]:
        items = default_cli_items(bot, self._manifest_resolver)
        excluded = excluded_default_cli_codes(self._identity_repository, bot) if items else set()
        return [item for code, item in items.items() if code not in excluded]

    def ensure_cli_grants(self, *, bot: Mapping[str, Any], cli_codes: set[str]) -> None:
        """Extend only the CLI grant list and require a successful read-back."""
        if cli_codes <= {item["cli_code"] for item in self.current_passport_cli_items(bot=bot)}:
            return
        cache = self._grant_cache
        if cache is None:
            self._extend_cli_grants(bot, cli_codes)
            return
        key = f"cli-grant:{get_current_avernet_tenant()}:{get_current_env()}:{bot['id']}"
        token = cache.acquire_lock_strict(key, ttl=60)
        if token is None:
            raise CliGrantBusyError()
        try:
            self._extend_cli_grants(bot, cli_codes)
        finally:
            cache.release_lock(key, token)

    def _extend_cli_grants(self, bot: Mapping[str, Any], cli_codes: set[str]) -> None:
        existing = self.current_passport_cli_items(bot=bot)
        missing = cli_codes - {item["cli_code"] for item in existing}
        if not missing:
            return
        bot_id = _required_text(bot, "bot_id")
        owner_id = _required_text(bot, "owner_id")
        engine = _required_text(bot, "active_engine")
        overrides = self._identity_repository.list_draft_cli_call_types(int(bot["id"]), engine)
        additions = [
            {"cli_code": code, "cli_name": code, "cli_desc": "",
             "identity_mode": str(overrides.get(code, "owner"))}
            for code in sorted(missing)
        ]
        write_error = None
        try:
            self._passport_plugin.update_passport(
                bot_id=bot_id, user_id=owner_id, engine_type=engine,
                resource_scope={"cli_items": [*existing, *additions], "cli_only": True},
            )
        except Exception as exc:
            # A lost RPC receipt does not resolve whether the grant was written.
            write_error = exc
        if cli_codes - {item["cli_code"] for item in self.current_passport_cli_items(bot=bot)}:
            raise ValueError("CLI grants are missing from Passport after write") from write_error

    def add_cli(
        self, *, bot: Mapping[str, Any], item: Mapping[str, Any]
    ) -> CliScopeReconcileResult:
        """Add one CLI to the bot's complete scope and write it.

        History wins over ``item`` for a code already granted, so the caller
        decides whether an existing grant is a conflict before calling this.
        """
        return self._mutate(bot=bot, action="add", added_cli_items=[item])

    def remove_cli(
        self, *, bot: Mapping[str, Any], cli_code: str
    ) -> CliScopeReconcileResult:
        """Remove one CLI from the bot's complete scope and write it."""
        return self._mutate(bot=bot, action="remove", removed_cli_codes={cli_code})

    def _mutate(
        self,
        *,
        bot: Mapping[str, Any],
        action: str,
        added_cli_items: list[Mapping[str, Any]] | None = None,
        removed_cli_codes: set[str] | None = None,
    ) -> CliScopeReconcileResult:
        started = time.monotonic()
        bot_id = _required_text(bot, "bot_id")
        owner_id = _required_text(bot, "owner_id")
        engine_type = _required_text(bot, "active_engine")
        target_codes = sorted(
            [str(item.get("cli_code")) for item in added_cli_items or []]
            + list(removed_cli_codes or ())
        )
        logger.info(
            "cli_passport_mutation_requested bot_id=%s engine_type=%s action=%s cli_codes=%s",
            bot_id, engine_type, action, target_codes,
        )
        try:
            snapshot = self._build_snapshot(
                bot,
                added_cli_items=added_cli_items,
                removed_cli_codes=removed_cli_codes,
            )
            self._write(bot_id=bot_id, owner_id=owner_id, engine_type=engine_type, snapshot=snapshot)
        except Exception as exc:
            logger.error(
                "cli_passport_mutation_failed bot_id=%s engine_type=%s action=%s "
                "cli_codes=%s error_type=%s duration_ms=%s",
                bot_id, engine_type, action, target_codes, type(exc).__name__,
                int((time.monotonic() - started) * 1000),
            )
            raise
        logger.info(
            "cli_passport_mutation_succeeded bot_id=%s engine_type=%s action=%s "
            "cli_codes=%s duration_ms=%s",
            bot_id, engine_type, action, target_codes, int((time.monotonic() - started) * 1000),
        )
        return CliScopeReconcileResult(
            cli_codes=tuple(str(item["cli_code"]) for item in snapshot.cli_items),
            manifest_version=self._manifest_resolver.manifest_version,
            manifest_digest=self._manifest_resolver.manifest_digest,
            updated=True,
        )

    def _write(
        self,
        *,
        bot_id: str,
        owner_id: str,
        engine_type: str,
        snapshot: _CliScopeSnapshot,
    ) -> None:
        """One complete overwrite-style Passport update, logged."""
        logger.info(
            "agentpass_cli_scope_update_requested bot_id=%s engine_type=%s "
            "mcp_codes=%s cli_codes=%s cli_identity_modes=%s",
            bot_id,
            engine_type,
            [item["mcp_code"] for item in snapshot.mcp_items],
            [item["cli_code"] for item in snapshot.cli_items],
            {item["cli_code"]: item["identity_mode"] for item in snapshot.cli_items},
        )
        update_started = time.monotonic()
        try:
            self._passport_plugin.update_passport(
                bot_id=bot_id,
                user_id=owner_id,
                engine_type=engine_type,
                resource_scope=snapshot.resource_scope,
            )
        except Exception as exc:
            logger.error(
                "agentpass_cli_scope_update_failed bot_id=%s engine_type=%s "
                "status=failed error_type=%s duration_ms=%s",
                bot_id,
                engine_type,
                type(exc).__name__,
                int((time.monotonic() - update_started) * 1000),
            )
            raise
        logger.info(
            "agentpass_cli_scope_update_succeeded bot_id=%s engine_type=%s "
            "status=succeeded mcp_count=%s cli_count=%s duration_ms=%s",
            bot_id,
            engine_type,
            len(snapshot.mcp_items),
            len(snapshot.cli_items),
            int((time.monotonic() - update_started) * 1000),
        )

    def _build_snapshot(
        self,
        bot: Mapping[str, Any],
        requested_cli_identity_modes: Mapping[str, str] | None = None,
        *,
        added_cli_items: list[Mapping[str, Any]] | None = None,
        removed_cli_codes: set[str] | None = None,
        default_items: list[dict] | None = None,
    ) -> _CliScopeSnapshot:
        """Build the one full MCP+CLI snapshot shared by Bootstrap and CLI edits."""
        bot_id = _required_text(bot, "bot_id")
        owner_id = _required_text(bot, "owner_id")
        engine_type = _required_text(bot, "active_engine")
        template_type = bot.get("template_type")
        if template_type is not None and not isinstance(template_type, str):
            raise ValueError("Bot template_type is invalid")
        passport = self._passport_plugin.query_agent_passport(bot_id, owner_id)
        historical_cli_items = extract_cli_items(passport)
        historical_mcp_items = extract_passport_mcp_items(passport)
        mcp_identity_modes = self._identity_repository.list_draft_call_types(
            int(bot["id"]), engine_type
        )
        cli_identity_modes: dict[str, object] = dict(self._identity_repository.list_draft_cli_call_types(
            int(bot["id"]), engine_type
        ))
        # An explicit owner intent must survive deletion of its sparse caller row.
        cli_identity_modes.update(requested_cli_identity_modes or {})
        defaults = self._applicable_defaults(bot) if default_items is None else default_items
        resource_scope = build_passport_resource_scope(
            passport,
            desired_mcp_items=historical_mcp_items,
            mcp_identity_modes=mcp_identity_modes,
            additional_cli_items=_dedupe_by_code([
                *defaults,
                *(added_cli_items or []),
            ]),
            cli_identity_modes=cli_identity_modes,
            removed_cli_codes=removed_cli_codes,
        )
        return _CliScopeSnapshot(
            historical_cli_items=historical_cli_items,
            historical_mcp_items=historical_mcp_items,
            cli_items=resource_scope["cli_items"],
            mcp_items=resource_scope["mcp_items"],
            resource_scope=resource_scope,
        )


def extract_passport_mcp_items(passport: Mapping[str, Any] | None) -> list[McpScopeItem]:
    if not isinstance(passport, Mapping):
        raise ValueError("Passport scope is unavailable")
    result: list[McpScopeItem] = []
    seen: set[str] = set()
    for raw in passport.get("mcps") or []:
        if not isinstance(raw, Mapping):
            raise ValueError("Passport MCP scope is invalid")
        code = raw.get("mcp_code") or raw.get("server_code")
        if not isinstance(code, str) or not code or code in seen:
            raise ValueError("Passport MCP code is invalid")
        identity = str(getattr(raw.get("identity_mode", "owner"), "value", raw.get("identity_mode", "owner"))).strip().lower()
        if identity not in {"owner", "caller"}:
            raise ValueError("Passport MCP identity mode is invalid")
        seen.add(code)
        item: McpScopeItem = {"mcp_code": code, "identity_mode": identity}
        mcp_name = _optional_text(raw.get("mcp_name") or raw.get("server_name"))
        mcp_desc = _optional_text(raw.get("mcp_desc") or raw.get("server_description"))
        if mcp_name is not None:
            item["mcp_name"] = mcp_name
        if mcp_desc is not None:
            item["mcp_desc"] = mcp_desc
        result.append(item)
    return result


def build_passport_resource_scope(
    passport: Mapping[str, Any] | None,
    *,
    desired_mcp_items: list[McpScopeItem],
    mcp_identity_modes: Mapping[str, object],
    additional_cli_items: list[Mapping[str, Any]] | None = None,
    cli_identity_modes: Mapping[str, object] | None = None,
    removed_cli_codes: set[str] | None = None,
) -> PassportResourceScope:
    """Build an overwrite-safe scope from Passport history and local sparse rows.

    The caller owns desired MCP membership; this pure helper only restores the
    identity for those codes from the complete Passport snapshot, then lets a
    local sparse row take precedence. CLI history is retained and merged with
    caller-provided defaults or desired additions in the same snapshot.
    """
    historical_mcp_items = extract_passport_mcp_items(passport)
    historical_cli_items = extract_cli_items(passport)
    mcp_items = _merge_desired_mcp_identity_modes(
        desired_mcp_items,
        historical_mcp_items,
        mcp_identity_modes,
    )
    merged_cli_items = merge_cli_scope(
        historical_cli_items,
        _normalize_cli_additions(additional_cli_items),
        cli_identity_modes or {},
    )
    removed_codes = removed_cli_codes or set()
    cli_items = [
        item for item in merged_cli_items
        if str(item["cli_code"]) not in removed_codes
    ]
    return {
        "mcp_codes": [item["mcp_code"] for item in mcp_items],
        "mcp_items": mcp_items,
        "cli_items": cli_items,
    }


def passport_grants_match(
    passport: Mapping[str, Any] | None, resource_scope: PassportResourceScope,
) -> bool:
    """Compare grants independently of list order and display metadata."""
    return (
        {item["mcp_code"]: item["identity_mode"] for item in extract_passport_mcp_items(passport)}
        == {item["mcp_code"]: item["identity_mode"] for item in resource_scope["mcp_items"]}
        and {item["cli_code"]: item["identity_mode"] for item in extract_cli_items(passport)}
        == {item["cli_code"]: item["identity_mode"] for item in resource_scope["cli_items"]}
    )


def _merge_desired_mcp_identity_modes(
    desired_items: list[McpScopeItem],
    historical_items: list[McpScopeItem],
    sparse_identity_modes: Mapping[str, object],
) -> list[McpScopeItem]:
    historical_modes = {
        str(item["mcp_code"]): item["identity_mode"]
        for item in historical_items
    }
    merged: list[McpScopeItem] = []
    seen_codes: set[str] = set()
    for raw_item in desired_items:
        code = raw_item.get("mcp_code")
        if not isinstance(code, str) or not code or code in seen_codes:
            raise ValueError("Desired MCP scope is invalid")
        seen_codes.add(code)
        item = dict(raw_item)
        sparse_mode = sparse_identity_modes.get(code)
        identity = sparse_mode if sparse_mode is not None else historical_modes.get(
            code, item.get("identity_mode", "owner")
        )
        item["identity_mode"] = _normalized_mcp_identity_mode(identity)
        merged.append(item)
    return merged


def _dedupe_by_code(items: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """First occurrence wins: an explicit add of a not-yet-granted default
    must not reach the strict normalizer as a duplicate code."""
    seen: set[object] = set()
    unique: list[Mapping[str, Any]] = []
    for item in items:
        code = item.get("cli_code")
        if code in seen:
            continue
        seen.add(code)
        unique.append(item)
    return unique


def _normalize_cli_additions(
    additional_cli_items: list[Mapping[str, Any]] | None,
) -> list[CliItem]:
    if not additional_cli_items:
        return []
    return extract_cli_items({"clis": list(additional_cli_items)})


def _normalized_mcp_identity_mode(raw: object) -> str:
    identity = str(getattr(raw, "value", raw)).strip().lower()
    if identity not in {"owner", "caller"}:
        raise ValueError("MCP identity mode is invalid")
    return identity


def _required_text(mapping: Mapping[str, Any], key: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"Bot {key} is invalid")
    return value


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) else None


__all__ = [
    "CliGrantBusyError",
    "CliPassportScopeReconciler",
    "CliScopeReconcileResult",
    "build_passport_resource_scope",
    "extract_passport_mcp_items",
]
