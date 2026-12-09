"""Reconcile CLI grants through the independent Passport scope."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
import time
from typing import Any

from agentclaw.community.core.bot_management.addressing import stable_resource_owner_id
from agentclaw.community.core.errors import InheritedPassportScopeError
from agentclaw.community.core.mcp.services.cli_capabilities import (
    CliCapabilityManifestResolver,
    merge_cli_scope,
)
from agentclaw.community.core.mcp.services.cli_defaults import (
    default_cli_items,
    excluded_default_cli_codes,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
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
_GRANT_LOCK_WAIT_SECONDS = 5.0
_GRANT_LOCK_POLL_SECONDS = 0.05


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


class CliPassportScopeReconciler:
    """Extend CLI grants and update their identities without writing MCP scope."""

    def __init__(
        self,
        *,
        passport_plugin: PassportPlugin,
        bot_repository: BotRepository,
        identity_repository: CallerIdentityRepositoryProtocol,
        manifest_resolver: CliCapabilityManifestResolver | None = None,
        grant_cache: CachePlugin | None = None,
    ) -> None:
        self._passport_plugin = passport_plugin
        self._bot_repository = bot_repository
        self._identity_repository = identity_repository
        self._manifest_resolver = manifest_resolver or CliCapabilityManifestResolver()
        self._grant_cache = grant_cache

    def current_passport_cli_items(self, *, bot: Mapping[str, Any]) -> list[CliItem]:
        """Read and validate the current CLI scope."""
        return _read_cli_items(self._passport_plugin, self._bot_repository, bot, require_snapshot=False)

    def supports_profile(self, *, bot: Mapping[str, Any]) -> bool:
        """Return whether the phase-one Default profile matches this Bot."""
        template_type = bot.get("template_type")
        if template_type is not None and not isinstance(template_type, str):
            return False
        return self._manifest_resolver.is_supported_profile(
            _required_text(bot, "active_engine"), template_type,
        )

    def reconcile(self, *, bot: Mapping[str, Any]) -> CliScopeReconcileResult:
        """Reconcile Bootstrap defaults within the Bot's Passport ownership boundary."""
        bot_id = _required_text(bot, "bot_id")
        started = time.monotonic()
        try:
            defaults = default_cli_items(bot, self._manifest_resolver)
            excluded = excluded_default_cli_codes(self._identity_repository, bot) if defaults else set()
            items = [item for code, item in defaults.items() if code not in excluded]
            if inherited_identity_source(bot) is not None:
                merged = _read_cli_items(self._passport_plugin, self._bot_repository, bot, require_snapshot=True)
                source_codes = {item["cli_code"] for item in merged}
                items = [item for item in items if item["cli_code"] in source_codes]
                updated = False
            else:
                with self._grant_lock(bot, wait_seconds=_GRANT_LOCK_WAIT_SECONDS):
                    existing = _read_cli_items(self._passport_plugin, self._bot_repository, bot, require_snapshot=True)
                    merged = merge_cli_scope(existing, items, self._overrides(bot))
                    updated = self._write_if_changed(bot, existing, merged)
        except Exception as exc:
            logger.error(
                "cli_passport_reconcile_failed bot_id=%s error_type=%s duration_ms=%s",
                bot_id, type(exc).__name__, int((time.monotonic() - started) * 1000),
            )
            raise
        return CliScopeReconcileResult(
            cli_codes=tuple(str(item["cli_code"]) for item in merged),
            manifest_version=self._manifest_resolver.manifest_version,
            manifest_digest=self._manifest_resolver.manifest_digest,
            updated=updated,
            default_cli_codes=tuple(str(item["cli_code"]) for item in items),
        )

    def ensure_cli_grants(
        self, *, bot: Mapping[str, Any], items: list[CliItem], require_draft_identity: bool = False,
    ) -> None:
        """Ensure requested grants and verify them with a Passport read-back.

        Inheriting Bots can only use grants already present on their source.

        Use the sparse draft override when granting a new code. A supplied
        identity defaults the first grant when no override exists. A Caller
        edit can replace the mode after verifying its intent still matches the
        draft under the grant writer lock.
        """
        if not items:
            return
        if inherited_identity_source(bot) is not None:
            require_inherited_cli_grants(
                self._passport_plugin, self._bot_repository, bot=bot, items=items,
                require_draft_identity=require_draft_identity,
            )
            return
        wait_seconds = _GRANT_LOCK_WAIT_SECONDS if require_draft_identity else 0.0
        with self._grant_lock(bot, wait_seconds=wait_seconds):
            existing = _read_cli_items(self._passport_plugin, self._bot_repository, bot, require_snapshot=True)
            additions = extract_cli_items({"clis": items})
            overrides = self._overrides(bot)
            modes: dict[str, object]
            if require_draft_identity:
                modes = {str(item["cli_code"]): item["identity_mode"] for item in additions}
                if any(mode != overrides.get(code, "owner") for code, mode in modes.items()):
                    raise ValueError("CLI identity changed before Passport synchronization")
            else:
                existing_codes = {item["cli_code"] for item in existing}
                modes = {
                    code: overrides[code]
                    for item in additions
                    if (code := item.get("cli_code")) is not None
                    and code not in existing_codes and code in overrides
                }
            merged = merge_cli_scope(existing, additions, modes)
            self._write_if_changed(bot, existing, merged)

    def _overrides(self, bot: Mapping[str, Any]) -> Mapping[str, object]:
        return self._identity_repository.list_draft_cli_call_types(
            int(bot["id"]), _required_text(bot, "active_engine"),
        )

    @contextmanager
    def _grant_lock(self, bot: Mapping[str, Any], *, wait_seconds: float = 0.0) -> Iterator[None]:
        cache = self._grant_cache
        if cache is None:
            yield
            return
        key = f"cli-grant:{get_current_avernet_tenant()}:{get_current_env()}:{bot['id']}"
        deadline = time.monotonic() + wait_seconds
        token = cache.acquire_lock_strict(key, ttl=60)
        while token is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CliGrantBusyError()
            time.sleep(min(_GRANT_LOCK_POLL_SECONDS, remaining))
            token = cache.acquire_lock_strict(key, ttl=60)
        try:
            yield
        finally:
            cache.release_lock(key, token)

    def _write_if_changed(
        self, bot: Mapping[str, Any], existing: list[CliItem], items: list[CliItem],
    ) -> bool:
        if existing == items:
            return False
        bot_id = _required_text(bot, "bot_id")
        expected_modes = {item["cli_code"]: item["identity_mode"] for item in items}
        started = time.monotonic()
        logger.info(
            "agentpass_cli_scope_update_requested bot_id=%s cli_identity_modes=%s",
            bot_id, expected_modes,
        )
        write_error = None
        try:
            self._passport_plugin.update_cli_identity_to_agent_principal(
                bot_id=bot_id, user_id=_required_text(bot, "owner_id"), cli_items=items,
            )
        except Exception as exc:
            # A lost RPC receipt does not resolve whether the grant was written.
            write_error = exc
        try:
            observed_modes = {
                item["cli_code"]: item["identity_mode"]
                for item in _read_cli_items(self._passport_plugin, self._bot_repository, bot, require_snapshot=True)
            }
            if any(observed_modes.get(code) != mode for code, mode in expected_modes.items()):
                if write_error is not None:
                    raise write_error
                raise ValueError("CLI grants or identities are missing from Passport after write")
        except Exception as exc:
            logger.error(
                "agentpass_cli_scope_update_failed bot_id=%s status=failed error_type=%s duration_ms=%s",
                bot_id, type(exc).__name__, int((time.monotonic() - started) * 1000),
            )
            raise
        logger.info(
            "agentpass_cli_scope_update_succeeded bot_id=%s status=succeeded cli_count=%s duration_ms=%s",
            bot_id, len(items), int((time.monotonic() - started) * 1000),
        )
        return True


def inherited_identity_source(bot: Mapping[str, Any]) -> str | None:
    source_id = bot.get("identity_bot_id")
    return source_id if isinstance(source_id, str) and source_id else None


def _read_cli_items(
    passport_plugin: PassportPlugin, bot_repository: BotRepository, bot: Mapping[str, Any],
    *, require_snapshot: bool,
) -> list[CliItem]:
    _required_text(bot, "active_engine")
    if bot.get("template_type") is not None and not isinstance(bot["template_type"], str):
        raise ValueError("Bot template_type is invalid")
    source_id = inherited_identity_source(bot)
    if source_id is None:
        passport = passport_plugin.query_agent_passport(
            _required_text(bot, "bot_id"), _required_text(bot, "owner_id"),
        )
    else:
        entity_id = stable_resource_owner_id(bot)
        source = bot_repository.get_by_id_and_entity(source_id, entity_id)
        if source is None:
            raise InheritedPassportScopeError(f"Identity source Bot {source_id!r} is unavailable.")
        passport = passport_plugin.query_agent_passport(
            source_id, _required_text(source, "owner_id"), entity_id=entity_id,
        )
    if require_snapshot and not isinstance(passport, Mapping):
        raise ValueError("Passport scope is unavailable")
    return extract_cli_items(passport)


def require_inherited_cli_grants(
    passport_plugin: PassportPlugin,
    bot_repository: BotRepository,
    *,
    bot: Mapping[str, Any],
    items: list[CliItem],
    require_draft_identity: bool = False,
) -> None:
    """Require source grants before accepting an inheriting Bot's CLI intent."""
    source_id = inherited_identity_source(bot)
    if source_id is None or not items:
        return
    existing = _read_cli_items(passport_plugin, bot_repository, bot, require_snapshot=True)
    source_modes = {item["cli_code"]: item["identity_mode"] for item in existing}
    additions = extract_cli_items({"clis": items})
    missing = {item["cli_code"] for item in additions if item["cli_code"] not in source_modes}
    mismatched = {
        item["cli_code"] for item in additions
        if require_draft_identity and item["cli_code"] in source_modes
        and source_modes[item["cli_code"]] != item["identity_mode"]
    }
    if missing or mismatched:
        problems = []
        if missing:
            problems.append("Missing CLI grants: " + ", ".join(sorted(missing)))
        if mismatched:
            problems.append("CLI identity mode differs for: " + ", ".join(sorted(mismatched)))
        raise InheritedPassportScopeError(
            f"{'. '.join(problems)}. Manage CLI grants on identity source Bot {source_id!r}."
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
    return {
        "mcp_codes": [item["mcp_code"] for item in mcp_items],
        "mcp_items": mcp_items,
        "cli_items": [item for item in merged_cli_items if item["cli_code"] not in removed_codes],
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
