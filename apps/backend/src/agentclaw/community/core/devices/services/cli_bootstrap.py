"""Project Default CLI metadata and the market CLI runtime during bootstrap."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any, Protocol

from agentclaw.community.core.acli_clis.bundle_state import (
    MARKET_CLI_PLATFORM,
    MARKET_CLI_RELEASE_ENV,
    MARKET_CLI_ROOT,
    CliBundleState,
    bundle_metadata,
    frozen_market_codes,
    supports_market_bundle,
)
from agentclaw.community.core.bot_management.addressing import stable_resource_owner_id
from agentclaw.community.core.devices.errors import DeviceServiceError
from agentclaw.community.core.devices.repository.record import DeviceBindingRecord
from agentclaw.community.core.mcp.services.cli_passport_scope import (
    CliPassportScopeReconciler,
)
from agentclaw.community.core.repository.protocols.chat import (
    ExpertChatInstanceRepository,
)
from agentclaw.community.core.repository.protocols.devices import (
    DeviceBindingRepository,
)
from agentclaw.community.core.repository.protocols.publishing import (
    BotPublishRepositoryProtocol,
)
from agentclaw.community.core.service_bot.repository.models import (
    BotPublishRecord,
    PublishStatus,
)
from agentclaw.community.core.service_bot.types import PublishStage
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.object_storage import CliBundleUrlSignerProtocol
from agentclaw.community.utils.env_utils import get_current_env

logger = get_logger()


class CliScopeReconcilerProtocol(Protocol):
    """The narrow CLI scope dependency needed by device bootstrap."""

    def reconcile(self, *, bot: Mapping[str, Any]) -> Any: ...


def reconcile_cli_bootstrap_scope(
    scope_reconciler: CliScopeReconcilerProtocol | None,
    *,
    bot: Mapping[str, Any],
    device_id: str,
    bot_id: str,
    logger: Any,
) -> dict[str, object]:
    """Reconcile before engine start and return only non-sensitive metadata."""
    if scope_reconciler is None:
        return {}
    try:
        scope = scope_reconciler.reconcile(bot=bot)
        # The bootloader consumes Default supply; Passport also holds retained grants.
        defaults = getattr(scope, "default_cli_codes", None)
        cli_codes = scope.cli_codes if defaults is None else defaults
    except Exception as exc:
        logger.error(
            "cli_passport_reconcile_failed device_id=%s bot_id=%s error_type=%s",
            device_id,
            bot_id,
            type(exc).__name__,
        )
        raise DeviceServiceError("CLI passport scope reconciliation failed") from exc
    return {
        "cli_manifest_version": scope.manifest_version,
        "cli_manifest_digest": scope.manifest_digest,
        "cli_codes": list(cli_codes),
    }


# Upgrades reuse the current online binding. Until success, the in-flight
# record owns startup on that binding. Rollback restores its target to SUCCESS.
_PUBLISHED_STAGES = (
    (PublishStage.ONLINE, {PublishStatus.ONLINE_PUB}),
    (PublishStage.VERIFY, {PublishStatus.VALIDATE_PUB, PublishStatus.VALIDATING}),
    (PublishStage.ONLINE, {PublishStatus.SUCCESS}),
    (PublishStage.VERIFY, {PublishStatus.SUCCESS}),
)


class MarketCliBootstrap:
    def __init__(
        self,
        *,
        state: CliBundleState,
        publishes: BotPublishRepositoryProtocol,
        bindings: DeviceBindingRepository,
        instances: ExpertChatInstanceRepository,
        signer: CliBundleUrlSignerProtocol,
        grants: CliPassportScopeReconciler,
        list_devices: Callable[[str], list[dict[str, Any]]],
        get_device: Callable[[str], dict[str, Any]],
    ) -> None:
        self._state = state
        self._publishes = publishes
        self._bindings = bindings
        self._instances = instances
        self._signer = signer
        self._grants = grants
        self._list_devices = list_devices
        self._get_device = get_device

    def resolve(
        self,
        *,
        bot: Mapping[str, Any],
        device_id: str,
        binding: DeviceBindingRecord | None,
    ) -> dict[str, Any] | None:
        if not supports_market_bundle(bot):
            return None
        try:
            return self._resolve(bot, device_id, binding)
        except Exception as error:
            logger.warning(
                "market_cli_bootstrap_failed device_id=%s error_type=%s",
                device_id,
                type(error).__name__,
            )
            raise DeviceServiceError(
                "Market CLI bootstrap resolution failed"
            ) from error

    def _resolve(
        self,
        bot: Mapping[str, Any],
        device_id: str,
        binding: DeviceBindingRecord | None,
    ) -> dict[str, Any] | None:
        stage, publish = PublishStage.DRAFT, None
        bot_pk = int(bot["id"])
        draft_is_bound = binding is not None and binding.id == bot.get("binding_id")
        draft_codes: list[str] | None = None
        if bot.get("bot_type") == "service" and not draft_is_bound:
            records = self._publishes.list_by_source_bots(
                (bot_pk,),
                get_current_env(),
                resolve_artifacts=False,
            )
            records.sort(
                key=lambda record: (record.gmt_create, record.id or 0), reverse=True
            )
            if not any(
                frozen_market_codes(self._metadata(record)) for record in records
            ):
                draft_codes = self._state.desired(bot)
                if not draft_codes:
                    return None
            stage, publish = self._target(bot, device_id, binding, records)
            draft_is_bound = stage == PublishStage.DRAFT

        strict = stage != PublishStage.DRAFT
        if strict:
            metadata = self._metadata(publish)
            codes = frozen_market_codes(metadata)
            if not codes:
                return None
            self._grants.ensure_cli_grants(
                bot=bot,
                items=[
                    {"cli_code": code, "cli_name": code, "cli_desc": ""}
                    for code in codes
                ],
            )
        else:
            codes = self._state.desired(bot) if draft_codes is None else draft_codes
            if not codes:
                return None
            if not draft_is_bound:
                binding_id = bot.get("binding_id")
                draft = self._bindings.get_by_id(binding_id) if binding_id else None
                if draft is None or not self._matches_device(
                    draft.device_id, device_id
                ):
                    raise DeviceServiceError(
                        "Market CLI draft device is not bound to this Bot"
                    )
            record = self._state.draft_bundle(bot_pk)
            metadata = bundle_metadata(record) if record is not None else {}
        return {
            "install_root": MARKET_CLI_ROOT,
            "strict": strict,
            "stage": stage.name,
            "publish_id": str(publish.id) if publish is not None else None,
            "desired_clis": [{"code": code, "acli_pkg": code} for code in codes],
            "bundle": self._signed_bundle(metadata),
        }

    @staticmethod
    def _metadata(record: BotPublishRecord | None) -> dict:
        return (
            ((record.ext or {}).get("managed_cli") or {}) if record is not None else {}
        )

    def _target(
        self,
        bot: Mapping[str, Any],
        device_id: str,
        binding: DeviceBindingRecord | None,
        records: list[BotPublishRecord],
    ) -> tuple[PublishStage, BotPublishRecord | None]:
        pinned = self._pinned_release(bot, device_id, records)
        if pinned is not None:
            return pinned
        source_binding = bot.get("binding_id")
        candidates = [
            (stage, record, binding_id)
            for stage, statuses in _PUBLISHED_STAGES
            for record in records
            if record.status in statuses
            if (
                binding_id := ((record.ext or {}).get("binding") or {}).get(stage.value)
            )
        ]
        binding_ids = {key for _, _, key in candidates}
        if source_binding:
            binding_ids.add(source_binding)
        matched_binding = binding.id if binding else None
        if matched_binding is None:
            for candidate in self._bindings.get_by_ids(sorted(binding_ids)):
                if self._matches_device(candidate.device_id, device_id):
                    matched_binding = candidate.id
                    break
        if matched_binding is not None:
            if matched_binding == source_binding:
                return PublishStage.DRAFT, None
            for stage, record, key in candidates:
                if key == matched_binding:
                    return stage, record

        owner = stable_resource_owner_id(bot)
        if (
            binding
            and binding.apply_reason == f"caller_instance:{bot['bot_id']}"
            and binding.entity_id == owner
        ):
            instance = self._instances.get_instance(
                binding.applied_by, str(bot["bot_id"]), owner
            )
            return PublishStage.ONLINE, self._caller_release(instance, records)

        # BaaS bootstrap carries a replica UUID. A Caller can be starting
        # while its binding and instance ledger are still in init.
        for instance in self._instances.list_runtime_instances(
            bot_id=str(bot["bot_id"]), owner_id=owner
        ):
            uuid = (instance.get("ext") or {}).get("bot_uuid")
            if uuid and self._matches_device(uuid, device_id):
                return PublishStage.ONLINE, self._caller_release(instance, records)
        raise DeviceServiceError(
            "Market CLI stage could not be resolved for startup device"
        )

    def _pinned_release(
        self,
        bot: Mapping[str, Any],
        device_id: str,
        records: list[BotPublishRecord],
    ) -> tuple[PublishStage, BotPublishRecord] | None:
        if not re.fullmatch(r"DEVICE-[A-Za-z0-9_-]+", device_id):
            return None
        device = self._get_device(device_id)
        extra_config = device.get("extra_config") or {}
        release = (extra_config.get("metadata") or {}).get("market_cli_release")
        if isinstance(release, Mapping):
            locator = release.get("locator")
            release_bot_id = release.get("bot_id")
        else:
            deploy = extra_config.get("deploy_config") or {}
            locator = (deploy.get("envs") or {}).get(MARKET_CLI_RELEASE_ENV)
            release_bot_id = deploy.get("tc_bot_id")
        if not locator:
            return None
        match = (
            re.fullmatch(r"([0-9]+):([0-9]+):(verify|online)", locator)
            if isinstance(locator, str)
            else None
        )
        if (
            match is None
            or int(match[1]) != int(bot["id"])
            or release_bot_id != bot["bot_id"]
        ):
            raise DeviceServiceError(
                "Market CLI deployment does not belong to this Bot"
            )
        publish_id = int(match[2])
        for record in records:
            if record.id == publish_id and (record.ext or {}).get("managed_cli"):
                return PublishStage(match[3]), record
        raise DeviceServiceError("Market CLI deployment release was not found")

    def _matches_device(self, bot_uuid: str, device_id: str) -> bool:
        if bot_uuid == device_id:
            return True
        if not device_id.startswith("DEVICE-"):
            return False
        try:
            devices = self._list_devices(bot_uuid)
        except Exception as error:
            logger.warning(
                "market_cli_device_lookup_failed error_type=%s", type(error).__name__
            )
            return False
        return any(device.get("device_uuid") == device_id for device in devices)

    def _caller_release(
        self,
        instance: Mapping[str, Any] | None,
        records: list[BotPublishRecord],
    ) -> BotPublishRecord:
        publish_id = ((instance or {}).get("ext") or {}).get("service_bot_publish_id")
        if publish_id is not None:
            for record in records:
                if record.id == int(publish_id):
                    return record
            raise DeviceServiceError("Caller CLI release does not belong to this Bot")
        for record in records:
            if record.status == PublishStatus.SUCCESS:
                return record
        raise DeviceServiceError("Caller CLI release was not found")

    def _signed_bundle(self, metadata: Mapping[str, Any]) -> dict[str, Any] | None:
        key, digest = metadata.get("oss_key"), metadata.get("bundle_sha256")
        if (
            not key
            or not digest
            or metadata.get("platform_key", MARKET_CLI_PLATFORM) != MARKET_CLI_PLATFORM
        ):
            return None
        try:
            url = self._signer.sign_get_url(key)
        except Exception as error:
            logger.warning(
                "market_cli_bundle_sign_failed error_type=%s", type(error).__name__
            )
            return None
        if not url:
            return None
        return {
            "url": url,
            "sha256": digest,
            "compression": metadata["compression"],
            "cli_codes": metadata.get("bundle_cli_codes") or [],
        }


__all__ = [
    "CliScopeReconcilerProtocol",
    "MarketCliBootstrap",
    "reconcile_cli_bootstrap_scope",
]
