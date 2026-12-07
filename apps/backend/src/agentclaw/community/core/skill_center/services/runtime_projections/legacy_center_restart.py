"""Confirm an old Adapter on a binding whose product restart was verified."""

from dataclasses import dataclass

from agentclaw.community.core.bot_management.engine_version.models import EngineReleaseProbe
from agentclaw.community.core.devices.services.device_context import DeviceContext


@dataclass(frozen=True)
class LegacyCenterRestartCheck:
    verified_bindings: frozenset[int]
    probe: EngineReleaseProbe

    async def __call__(self, context: DeviceContext) -> bool:
        if context.binding_id not in self.verified_bindings:
            return False
        if context.bot_type != "personal" or context.provider not in {"arca", "baas"}:
            return False
        if context.provider == "baas" and not context.conn_info.get("device_affinity"):
            return False
        detection, current = await self.probe(context.conn_info)
        return detection["status"] == "legacy" and current.get("raw_version") == "0.1.153"
