"""Current-runtime orchestration for the Skills Pool layout probe."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal

from injector import inject
from pydantic import BaseModel, ConfigDict, ValidationError

from agentclaw.community.core.devices.services.device_context_resolver import (
    DeviceContextResolver,
)
from agentclaw.community.core.devices.services.device_context import (
    DeviceContext,
    DeviceNotBoundError,
    UnknownProviderError,
)
from agentclaw.community.core.workspace.skill_layout import LEGACY_SERVICE_BUILD_ENGINES
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterEndpointNotFoundError,
    DeviceAdapterHTTPStatusError,
    DeviceAdapterTransport,
)


LAYOUT_CONTRACT_VERSION = "skills-pool-p3-v1"
MAPPING_CONTRACT_VERSION = "skills-pool-mapping-v2"
MAPPING_V3_CONTRACT_VERSION = "skills-pool-mapping-v3"
CUTOVER_EVIDENCE_CONTRACT_VERSION = "quarantine-v1"

class RuntimeLayoutProbeStatus(str, Enum):
    READY = "READY"
    NOT_CAPABLE = "NOT_CAPABLE"
    TRANSIENT_ERROR = "TRANSIENT_ERROR"
    INVALID = "INVALID"


@dataclass(frozen=True)
class RuntimeLayoutProbeResult:
    status: RuntimeLayoutProbeStatus
    engine: str
    layout_contract_version: str
    preparation_id: str | None
    evidence: dict[str, Any]


class _V2ResolvedFilesystemLayoutEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active_root: str
    local_root: str
    repo_root: str


class _ResolvedFilesystemLayoutEvidence(_V2ResolvedFilesystemLayoutEvidence):
    engine: str
    layout_contract_version: str
    pool_center: str


class _CenterMountEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["READY", "NOT_READY", "UNAVAILABLE"]
    reason: str | None
    restart_required: bool


class _RuntimeLayoutProbeEvidence(BaseModel):
    model_config = ConfigDict(extra="allow")

    source_layout: Literal["legacy"] | None = None
    resolved_layout: _ResolvedFilesystemLayoutEvidence | _V2ResolvedFilesystemLayoutEvidence | None = None
    center_mount: _CenterMountEvidence | None = None


class _RuntimeLayoutProbeData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: RuntimeLayoutProbeStatus
    engine: str
    layout_contract_version: str
    preparation_id: str | None
    evidence: _RuntimeLayoutProbeEvidence


class _RuntimeLayoutProbeEnvelope(BaseModel):
    success: Literal[True]
    data: _RuntimeLayoutProbeData


class CurrentRuntimeLayoutProbeService:
    """Resolve the Bot's active binding and ask that adapter to inspect itself."""

    @inject
    def __init__(
        self,
        *,
        resolver: DeviceContextResolver,
        adapter_transport: DeviceAdapterTransport,
    ) -> None:
        self._resolver = resolver
        self._transport = adapter_transport

    async def probe_bot(
        self,
        *,
        bot_id: str,
        user_id: str,
        engine: str,
        for_service_build: bool = False,
        context: DeviceContext | None = None,
    ) -> RuntimeLayoutProbeResult:
        if engine == "teclaw":
            return self._not_capable(
                engine,
                "engine_has_no_filesystem_pool_layout",
            )
        if engine not in {"openclaw", "claude_code", "aicoding", "hermes"}:
            return self._not_capable(engine, "engine_pool_probe_not_implemented")
        try:
            context = context or self._resolver.resolve_for_bot(bot_id, user_id)
            response = await self._transport.invoke(
                context.conn_info,
                "POST",
                "/api/skills/layout/probe",
                body={
                    "engine": engine,
                    "layout_contract_version": LAYOUT_CONTRACT_VERSION,
                    **({"for_service_build": True} if for_service_build else {}),
                },
                timeout=10.0,
            )
        except DeviceNotBoundError:
            return self._not_capable(engine, "current_runtime_not_bound")
        except UnknownProviderError as error:
            return self._invalid_control_plane(
                engine,
                "current_runtime_provider_invalid",
                error,
            )
        except DeviceAdapterEndpointNotFoundError:
            return await self._confirm_runtime_without_probe_endpoint(
                conn_info=context.conn_info,
                engine=engine,
            )
        except DeviceAdapterHTTPStatusError as error:
            return self._classify_http_status_error(
                engine=engine,
                error=error,
            )
        except Exception as error:
            return self._transient(engine, error)

        return self._parse_response(
            response, engine=engine, for_service_build=for_service_build
        )

    async def _confirm_runtime_without_probe_endpoint(
        self,
        *,
        conn_info: dict[str, Any],
        engine: str,
    ) -> RuntimeLayoutProbeResult:
        """Treat 404 as old-image capability only after adapter liveness succeeds."""
        try:
            await self._transport.invoke(
                conn_info,
                "GET",
                "/health",
                timeout=5.0,
            )
        except DeviceAdapterHTTPStatusError as error:
            return self._classify_http_status_error(
                engine=engine,
                error=error,
            )
        except Exception as error:
            return self._transient(engine, error)
        return self._not_capable(
            engine,
            "runtime_layout_probe_endpoint_absent",
        )

    @staticmethod
    def _classify_http_status_error(
        *,
        engine: str,
        error: DeviceAdapterHTTPStatusError,
    ) -> RuntimeLayoutProbeResult:
        if error.status_code >= 500 or error.status_code in {408, 425, 429}:
            return CurrentRuntimeLayoutProbeService._transient(
                engine,
                error,
            )
        return CurrentRuntimeLayoutProbeService._invalid_control_plane(
            engine,
            "runtime_probe_rejected",
            error,
        )

    @staticmethod
    def _parse_response(
        response: dict[str, Any],
        *,
        engine: str,
        for_service_build: bool = False,
    ) -> RuntimeLayoutProbeResult:
        try:
            envelope = _RuntimeLayoutProbeEnvelope.model_validate(response)
        except ValidationError:
            return CurrentRuntimeLayoutProbeService._invalid_response(engine)
        data = envelope.data
        evidence = data.evidence.model_dump(exclude_none=True)
        if type(data.evidence.resolved_layout) is _V2ResolvedFilesystemLayoutEvidence and not (
            engine == "openclaw"
            and data.status is RuntimeLayoutProbeStatus.READY
            and data.evidence.center_mount is None
            and evidence.get("mapping_contract_version") == MAPPING_CONTRACT_VERSION
            and evidence.get("supported_mapping_contract_versions") in (None, [MAPPING_CONTRACT_VERSION])
        ):
            return CurrentRuntimeLayoutProbeService._invalid_response(engine)
        steady_active = (
            engine == "openclaw"
            and evidence.get("activation_state") == "active"
            and isinstance(evidence.get("checks"), dict)
            and evidence["checks"].get("active_marker_valid") is True
            and evidence["checks"].get("active_root_valid") is True
            and evidence["checks"].get("pool_local_valid") is True
            and evidence["checks"].get("legacy_storage_entries_absent") is True
        )
        legacy = data.evidence.source_layout == "legacy"
        if (
            (legacy and not (for_service_build and engine in LEGACY_SERVICE_BUILD_ENGINES))
            or data.engine != engine
            or data.layout_contract_version != LAYOUT_CONTRACT_VERSION
            or (
                data.status is RuntimeLayoutProbeStatus.READY
                and not isinstance(data.preparation_id, str)
                and not steady_active
                and not legacy
            )
        ):
            return CurrentRuntimeLayoutProbeService._invalid_response(engine)
        if (
            data.status is RuntimeLayoutProbeStatus.READY
            and not CurrentRuntimeLayoutProbeService._supports_v2(evidence)
        ):
            return CurrentRuntimeLayoutProbeService._not_capable(
                engine,
                "logical_mapping_contract_not_supported",
            )
        return RuntimeLayoutProbeResult(
            status=data.status,
            engine=engine,
            layout_contract_version=LAYOUT_CONTRACT_VERSION,
            preparation_id=data.preparation_id,
            evidence=evidence,
        )

    @staticmethod
    def _supports_v2(evidence: dict[str, Any]) -> bool:
        legacy = evidence.get("mapping_contract_version")
        supported = evidence.get("supported_mapping_contract_versions")
        return legacy == MAPPING_CONTRACT_VERSION or (
            isinstance(supported, list) and MAPPING_CONTRACT_VERSION in supported
        )

    @staticmethod
    def _invalid_control_plane(
        engine: str,
        reason: str,
        error: Exception,
    ) -> RuntimeLayoutProbeResult:
        return RuntimeLayoutProbeResult(
            status=RuntimeLayoutProbeStatus.INVALID,
            engine=engine,
            layout_contract_version=LAYOUT_CONTRACT_VERSION,
            preparation_id=None,
            evidence={
                "reason": reason,
                "error_type": type(error).__name__,
            },
        )

    @staticmethod
    def _not_capable(engine: str, reason: str) -> RuntimeLayoutProbeResult:
        return RuntimeLayoutProbeResult(
            status=RuntimeLayoutProbeStatus.NOT_CAPABLE,
            engine=engine,
            layout_contract_version=LAYOUT_CONTRACT_VERSION,
            preparation_id=None,
            evidence={"reason": reason},
        )

    @staticmethod
    def _invalid_response(engine: str) -> RuntimeLayoutProbeResult:
        return RuntimeLayoutProbeResult(
            status=RuntimeLayoutProbeStatus.INVALID,
            engine=engine,
            layout_contract_version=LAYOUT_CONTRACT_VERSION,
            preparation_id=None,
            evidence={"reason": "invalid_runtime_probe_response"},
        )

    @staticmethod
    def _transient(
        engine: str,
        error: Exception,
    ) -> RuntimeLayoutProbeResult:
        return RuntimeLayoutProbeResult(
            status=RuntimeLayoutProbeStatus.TRANSIENT_ERROR,
            engine=engine,
            layout_contract_version=LAYOUT_CONTRACT_VERSION,
            preparation_id=None,
            evidence={
                "reason": "runtime_probe_failed",
                "error_type": type(error).__name__,
                "error": str(error),
            },
        )


__all__ = [
    "CurrentRuntimeLayoutProbeService",
    "LAYOUT_CONTRACT_VERSION",
    "MAPPING_CONTRACT_VERSION",
    "MAPPING_V3_CONTRACT_VERSION",
    "CUTOVER_EVIDENCE_CONTRACT_VERSION",
    "RuntimeLayoutProbeResult",
    "RuntimeLayoutProbeStatus",
]
