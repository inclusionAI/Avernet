"""BaaS physical-device outbound-header updates."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agentclaw.community.core.devices.errors import (
    DeviceHeaderUpdateFailure,
    DeviceServiceError,
    is_absent_device_failure,
    is_dead_device_connection_failure,
    safe_baas_error_code,
)
from agentclaw.community.core.devices.models import AllocatedDevice
from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasBotNotFoundError,
)
from agentclaw.community.core.service_bot.services.deploy.provider_resolver import (
    TECLAW_DEVICE_PROVIDER,
)
from agentclaw.community.log import get_logger

if TYPE_CHECKING:
    from agentclaw.community.core.devices.protocols import BotQueryProtocol
    from agentclaw.community.core.devices.services.baas_device_service import (
        TemplateConfigReader,
    )
    from agentclaw.community.core.service_bot.services.baas_service import BaasService
    from agentclaw.community.plugin_api.secret_resolver import SecretResolver


logger = get_logger()


class BaasDeviceHeaderUpdateError(DeviceServiceError):
    """Internal failure surfaced by the BaaS header-update module."""


class _BatchDeviceHeaderUpdateFailure(DeviceHeaderUpdateFailure):
    """Bot-level fan-out failure summary, already logged by the batch loop.

    Carries the structured per-device failure records and the typed verdict
    ``all_dead_device_connection_failures``: True only when every failed
    device in the batch was confirmed permanently unserviceable by the
    provider — either a BaaS dead-device connection loss (HTTP 502
    ``DEVICE_CONNECTION_FAILED``) or a confirmed device absence (HTTP 404
    ``DEVICE_NOT_FOUND``: sandbox deleted/reclaimed while the entry stays
    listed). This verdict drives the caller's skip-or-fail decision for
    non-critical targets (preview bindings). Log levels are decided per batch
    shape below: any connection-loss/untyped failure keeps the summary
    ERROR-visible for live sandbox outages; a batch whose every failure is a
    confirmed absence is a known-permanent state and logs at WARNING.
    """

    def __init__(self, message: str, *, sandbox_id: str, failures: list[dict]) -> None:
        super().__init__(message, sandbox_id=sandbox_id)
        self.failures = failures
        self.all_dead_device_connection_failures = bool(failures) and all(
            bool(f.get("dead_device_connection")) or bool(f.get("device_absent"))
            for f in failures
        )


class BaasDeviceHeaderUpdater:
    """Build and install outbound rules for one BaaS logical Bot."""

    def __init__(
        self,
        baas_service: BaasService,
        *,
        bot_query: "BotQueryProtocol | None" = None,
        template_service: "TemplateConfigReader | None" = None,
        secret_resolver: "SecretResolver | None" = None,
        theta_master_key_secret: str = "",
    ) -> None:
        self._baas_service = baas_service
        self._bot_query = bot_query
        self._template_service = template_service
        self._secret_resolver = secret_resolver
        self._theta_master_key_secret = theta_master_key_secret

    def update(
        self,
        *,
        device: AllocatedDevice,
        agent_pass_token: str = "",
        agent_code: str = "",
        active_only: bool = False,
    ) -> list[dict]:
        """Update one physical device or every eligible device under a Bot.

        ``device_props.device_uuid`` selects single-device mode. Otherwise the
        updater lists physical devices by the BaaS ``bot_uuid``. When
        ``active_only`` is true, only devices whose BaaS status is exactly
        ``ACTIVE`` are eligible.
        """
        bolt_id = device.device_props.get("bolt_id", "")
        owner_id = device.device_props.get("entity_id", "")
        device_uuid = device.device_props.get("device_uuid", "")
        engine_type = device.device_props.get("engine_type", "")
        if not engine_type and self._bot_query is not None:
            # ``owner_id`` here is the immutable entity id recorded on the
            # device. Resolve by the resource address so an owner handoff does
            # not prevent a later outbound-rule refresh.
            bot = self._bot_query.get_by_id_and_entity(bolt_id, owner_id)
            if isinstance(bot, dict):
                engine_type = str(bot.get("active_engine") or "")

        logger.info(
            f"[BaasDeviceHeaderUpdater.update] Start: "
            f"device_id={device.device_id}, bolt_id={bolt_id}, owner_id={owner_id}, "
            f"has_device_uuid={'yes' if device_uuid else 'no'}, active_only={active_only}"
        )

        try:
            if device.device_provider == TECLAW_DEVICE_PROVIDER:
                outbound_rule = (
                    self._baas_service._build_teclaw_outbound_operation_rule(
                        agent_pass_token=agent_pass_token,
                    )
                )
            else:
                # 引擎解耦：复用创建链路同一套 provisioning 协议解析自定义 egress-key
                # envelope，避免 bootstrap REPLACE 用部署默认凭证覆盖创建/重启写入的值。
                from agentclaw.community.core.bot_management.engines import (
                    resolve_outbound_rule_envelope,
                )

                extra_properties = resolve_outbound_rule_envelope(
                    bot_id=bolt_id,
                    owner_id=owner_id,
                    bot_query=self._bot_query,
                    template_service=self._template_service,
                    secret_resolver=self._secret_resolver,
                    theta_master_key_secret=self._theta_master_key_secret,
                )
                logger.info(
                    "[BaasDeviceHeaderUpdater.update] outbound envelope: "
                    "device_id=%s, bolt_id=%s, owner_id=%s, "
                    "custom_outbound_key_resolved=%s",
                    device.device_id,
                    bolt_id,
                    owner_id,
                    bool(
                        isinstance(extra_properties, dict)
                        and extra_properties.get("outbound_api_key")
                    ),
                )
                outbound_rule = self._baas_service._build_outbound_operation_rule(
                    bot_id=bolt_id,
                    owner_id=owner_id,
                    agent_pass_token=agent_pass_token,
                    agent_code=agent_code,
                    engine_type=engine_type,
                    extra_properties=extra_properties,
                )
        except Exception as e:
            logger.error(
                f"[BaasDeviceHeaderUpdater.update] Build rule failed: "
                f"device_id={device.device_id}, bolt_id={bolt_id}, owner_id={owner_id}, error={e}"
            )
            raise BaasDeviceHeaderUpdateError(f"构建 outbound rule 失败: {e}") from e

        if outbound_rule is None:
            return []

        try:
            if device_uuid:
                updated_devices = self._update_single_device(
                    device=device,
                    device_uuid=device_uuid,
                    outbound_rule=outbound_rule,
                    active_only=active_only,
                )
            else:
                updated_devices = self._update_bot_devices(
                    device=device,
                    outbound_rule=outbound_rule,
                    active_only=active_only,
                )
            logger.info(
                f"[BaasDeviceHeaderUpdater.update] Done: "
                f"device_id={device.device_id}, bolt_id={bolt_id}, owner_id={owner_id}, "
                f"updated_count={len(updated_devices)}"
            )
            return updated_devices
        except BaasBotNotFoundError:
            # The BaaS logical Bot is gone (released/expired/unpublished).
            # Let the typed contract pass through so callers can treat it as
            # a non-retryable skip instead of a generic header-update failure.
            logger.info(
                f"[BaasDeviceHeaderUpdater.update] BaaS bot not found: "
                f"device_id={device.device_id}, bolt_id={bolt_id}, owner_id={owner_id}"
            )
            raise
        except Exception as e:
            # The bot-level batch summary is already logged once (as ERROR) by
            # _update_bot_devices. For non-batch failures (single-device mode
            # or device listing errors) keep ERROR as well: a BaaS 502
            # DEVICE_CONNECTION_FAILED also covers network loss of a live
            # sandbox, so downgrading it would hide real outages.
            if not isinstance(e, _BatchDeviceHeaderUpdateFailure):
                logger.error(
                    f"[BaasDeviceHeaderUpdater.update] BaaS API error: "
                    f"device_id={device.device_id}, bolt_id={bolt_id}, owner_id={owner_id}, error={e}"
                )
            wrapper = BaasDeviceHeaderUpdateError(f"BaaS 设备 header 更新失败: {e}")
            # Preserve the typed batch verdict on the wrapper (and, through the
            # __cause__ chain, on every later re-wrap) so callers can apply
            # their skip-or-fail policy for confirmed dead-device batches. Log
            # levels above are untouched on purpose.
            wrapper.all_dead_device_connection_failures = bool(
                getattr(e, "all_dead_device_connection_failures", False)
            )
            raise wrapper from e

    def _update_single_device(
        self,
        *,
        device: AllocatedDevice,
        device_uuid: str,
        outbound_rule: object,
        active_only: bool,
    ) -> list[dict]:
        device_info = self._baas_service.get_device_by_uuid(device_uuid)
        if active_only and not self._is_active(device_info):
            logger.info(
                f"[BaasDeviceHeaderUpdater.update] Skip non-active device: "
                f"device_id={device.device_id}, device_uuid={device_uuid}, "
                f"status={device_info.get('status', '')}"
            )
            return []

        paas_device_id = device_info.get("provider_device_id")
        if not paas_device_id:
            raise BaasDeviceHeaderUpdateError(
                f"BaaS 设备缺少 provider_device_id: device_uuid={device_uuid}"
            )
        self._update_physical_device(device, paas_device_id, outbound_rule)
        logger.info(
            f"[BaasDeviceHeaderUpdater.update] Single device updated: "
            f"device_id={device.device_id}, device_uuid={device_uuid}, "
            f"paas_device_id={paas_device_id}"
        )
        return [
            {
                "baas_device_uuid": device_uuid,
                "paas_device_id": paas_device_id,
            }
        ]

    def _update_bot_devices(
        self,
        *,
        device: AllocatedDevice,
        outbound_rule: object,
        active_only: bool,
    ) -> list[dict]:
        bot_uuid = device.device_props.get("bot_uuid") or device.device_id
        devices = self._baas_service.list_devices_by_bot_uuid(bot_uuid)
        if active_only:
            devices = [dev for dev in devices if self._is_active(dev)]
        if not devices:
            logger.warning(
                f"[BaasDeviceHeaderUpdater.update] No devices found: "
                f"device_id={device.device_id}, bot_uuid={bot_uuid}, "
                f"active_only={active_only}"
            )
            return []

        updated_devices: list[dict] = []
        failures: list[dict] = []
        first_failure: DeviceHeaderUpdateFailure | None = None
        for physical_device in devices:
            paas_device_id = physical_device.get("provider_device_id")
            device_uuid = physical_device.get("device_uuid", "")
            if not paas_device_id:
                logger.warning(
                    f"[BaasDeviceHeaderUpdater.update] Skip device without provider_device_id: "
                    f"device_id={device.device_id}, device_uuid={device_uuid}"
                )
                continue
            try:
                self._update_physical_device(device, paas_device_id, outbound_rule)
            except DeviceHeaderUpdateFailure as exc:
                # Isolate a failing physical device so remaining live siblings
                # still receive this outbound-rule update. The batch still
                # raises to preserve the caller's retryable failure contract;
                # per-entry summaries keep only the structured error_code, never
                # raw exception text or response bodies.
                if first_failure is None:
                    first_failure = exc
                failures.append(
                    {
                        "paas_device_id": paas_device_id,
                        "error_type": type(exc).__name__,
                        "error_code": safe_baas_error_code(exc),
                        "dead_device_connection": is_dead_device_connection_failure(exc),
                        "device_absent": is_absent_device_failure(exc),
                    }
                )
                continue
            updated_devices.append(
                {
                    "device_uuid": device_uuid,
                    "paas_device_id": paas_device_id,
                }
            )
            logger.info(
                f"[BaasDeviceHeaderUpdater.update] Device updated: "
                f"device_id={device.device_id}, device_uuid={device_uuid}, "
                f"paas_device_id={paas_device_id}"
            )
        if not failures:
            return updated_devices
        summary = "; ".join(
            f"paas_device_id={f['paas_device_id']} error_type={f['error_type']} "
            f"error_code={f['error_code']}"
            for f in failures
        )
        # A batch whose every failure is a confirmed device absence (HTTP 404
        # DEVICE_NOT_FOUND: the provider deleted the sandbox while the entry
        # stays listed) is a known-permanent state re-hit by every refresh
        # cycle — WARNING keeps it visible without crying outage. Any batch
        # containing a connection-loss/other failure stays ERROR: BaaS 502
        # DEVICE_CONNECTION_FAILED also covers network loss of a live sandbox
        # and must not be downgraded.
        all_confirmed_absent = all(bool(f.get("device_absent")) for f in failures)
        batch_summary_log = logger.warning if all_confirmed_absent else logger.error
        batch_summary_log(
            f"[BaasDeviceHeaderUpdater.update] device_batch_failures: "
            f"device_id={device.device_id}, bot_uuid={bot_uuid}, "
            f"failed={len(failures)}, updated={len(updated_devices)}, "
            f"failures=[{summary}]"
        )
        outcome = "全部设备" if not updated_devices else "部分设备"
        raise _BatchDeviceHeaderUpdateFailure(
            f"{outcome} header 更新失败({len(failures)}/{len(devices)}): {summary}",
            sandbox_id=first_failure.sandbox_id if first_failure is not None else "",
            failures=failures,
        ) from first_failure

    def _update_physical_device(
        self, device: AllocatedDevice, paas_device_id: str, outbound_rule: object,
    ) -> None:
        try:
            self._baas_service.update_device_outbound_rule(
                paas_device_id,
                outbound_rule,
                **({"mode": "replace"} if device.device_provider == TECLAW_DEVICE_PROVIDER else {}),
            )
        except Exception as exc:
            raise DeviceHeaderUpdateFailure(str(exc), sandbox_id=paas_device_id) from exc

    @staticmethod
    def _is_active(device: dict) -> bool:
        return str(device.get("status", "")).upper() == "ACTIVE"
