"""Static offline short-circuit in ``resolve_detail_device``.

A persisted ``OFFLINE`` bot or binding is a steady reconciliation state, not a
transient failure: the short-circuit must fire before ``resolve_for_binding``
opens any provider HTTP round trip, so the projection degrades to ``PENDING``
instead of fanning out doomed device writes.
"""
from typing import Any

import pytest

from agentclaw.community.core.bot_management.addressing import ResolvedBotContext
from agentclaw.community.core.devices.services.device_context import (
    DeviceNotBoundError,
    DeviceOfflineError,
)
from agentclaw.community.core.mcp.services.detail_delivery import (
    resolve_detail_device,
)

CTX = object()


class ResolverStub:
    """Double whose ``resolve_for_binding`` counts as one provider round trip."""

    def __init__(self, binding_status: str = "ACTIVE") -> None:
        self._binding_status = binding_status
        self.status_reads = 0
        self.resolutions = 0

    def binding_status(self, binding_id: int) -> str:
        self.status_reads += 1
        return self._binding_status

    def resolve_for_binding(
        self,
        binding_id: int,
        operator_id: str,
        *,
        bot_id: str,
        device_uuid: str | None = None,
    ) -> Any:
        self.resolutions += 1
        return CTX


def _resource(status: str, binding_id: Any = 7) -> ResolvedBotContext:
    bot: dict[str, Any] = {"status": status}
    if binding_id is not None:
        bot["binding_id"] = binding_id
    return ResolvedBotContext(
        bot_pk=1,
        bot_id="bot-1",
        entity_id="entity-1",
        current_owner_id="owner-1",
        bot=bot,
    )


class TestResolveDetailDeviceOfflineShortCircuit:
    def test_offline_bot_raises_before_any_device_resolution(self):
        resolver = ResolverStub()

        with pytest.raises(DeviceOfflineError, match="offline"):
            resolve_detail_device(resolver, _resource("OFFLINE"), "user-1")

        assert resolver.resolutions == 0, "the bot row decides: no provider call"
        assert resolver.status_reads == 0

    @pytest.mark.parametrize("status", ["OFFLINE", "offline"])
    def test_bot_status_comparison_tolerates_case(self, status):
        resolver = ResolverStub()

        with pytest.raises(DeviceOfflineError):
            resolve_detail_device(resolver, _resource(status), "user-1")

        assert resolver.resolutions == 0

    def test_offline_binding_raises_before_any_device_resolution(self):
        resolver = ResolverStub(binding_status="OFFLINE")

        with pytest.raises(DeviceOfflineError, match="binding"):
            resolve_detail_device(resolver, _resource("RUNNING"), "user-1")

        assert resolver.status_reads == 1
        assert resolver.resolutions == 0, "short-circuit precedes the provider call"

    def test_online_bot_and_binding_resolve_normally(self):
        resolver = ResolverStub(binding_status="ACTIVE")

        ctx = resolve_detail_device(resolver, _resource("RUNNING"), "user-1")

        assert ctx is CTX
        assert resolver.resolutions == 1

    def test_missing_binding_id_keeps_the_not_bound_contract(self):
        resolver = ResolverStub()

        with pytest.raises(DeviceNotBoundError):
            resolve_detail_device(resolver, _resource("RUNNING", binding_id=None), "user-1")

        assert resolver.resolutions == 0
