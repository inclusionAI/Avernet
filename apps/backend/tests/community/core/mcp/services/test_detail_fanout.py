"""Tests for the shared MCP detail fan-out.

Both ``MCPSyncService._sync_mcp_details`` (collects its own list) and
``sync_mcp_details_for_bot`` (takes a caller-supplied desired state) deliver a
batch to one device through this helper, so the bound, the per-entry exception
handling and the success/failure partition live here.
"""
import asyncio
import logging

import pytest

from agentclaw.community.core.mcp.services.detail_fanout import (
    fan_out_mcp_details,
    server_code_of,
)


def _mcps(n):
    return [{"server_code": f"mcp.s{i}"} for i in range(n)]


class TestServerCodeOf:
    def test_reads_both_spellings_and_reports_absence(self):
        # MCP Center answers camelCase; internal flow uses snake_case.
        assert server_code_of({"server_code": "a"}) == "a"
        assert server_code_of({"serverCode": "b"}) == "b"
        assert server_code_of({"name": "no code"}) == ""


class TestFanOutMcpDetails:
    @pytest.mark.asyncio
    async def test_partitions_successes_and_failures(self):
        async def push(mcp):
            return mcp["server_code"] != "mcp.s1"

        successes, failures = await fan_out_mcp_details(
            mcps=_mcps(3), push_one=push, concurrency=10, bot_id="bot1",
        )

        assert [m["server_code"] for m in successes] == ["mcp.s0", "mcp.s2"]
        assert [m["server_code"] for m in failures] == ["mcp.s1"]

    @pytest.mark.asyncio
    async def test_delivery_overlaps_but_stays_within_the_bound(self):
        inflight = peak = 0

        async def push(_mcp):
            nonlocal inflight, peak
            inflight += 1
            peak = max(peak, inflight)
            await asyncio.sleep(0.01)
            inflight -= 1
            return True

        successes, failures = await fan_out_mcp_details(
            mcps=_mcps(12), push_one=push, concurrency=5, bot_id="bot1",
        )

        assert peak == 5, "serial delivery would peak at 1; the bound caps it at 5"
        assert len(successes) == 12 and not failures

    @pytest.mark.asyncio
    async def test_entry_without_server_code_fails_without_being_pushed(self):
        pushed = []

        async def push(mcp):
            pushed.append(mcp)
            return True

        successes, failures = await fan_out_mcp_details(
            mcps=[{"server_code": "mcp.s0"}, {"name": "no code"}],
            push_one=push, concurrency=10, bot_id="bot1",
        )

        assert [m["server_code"] for m in successes] == ["mcp.s0"]
        assert failures == [{"name": "no code"}]
        assert pushed == [{"server_code": "mcp.s0"}]

    @pytest.mark.asyncio
    async def test_one_raising_entry_does_not_stop_the_others(self):
        pushed = []

        async def push(mcp):
            pushed.append(mcp["server_code"])
            if mcp["server_code"] == "mcp.s1":
                raise RuntimeError("device refused the payload")
            return True

        successes, failures = await fan_out_mcp_details(
            mcps=_mcps(3), push_one=push, concurrency=10, bot_id="bot1",
        )

        assert sorted(pushed) == ["mcp.s0", "mcp.s1", "mcp.s2"]
        assert [m["server_code"] for m in failures] == ["mcp.s1"]
        assert len(successes) == 2

    @pytest.mark.asyncio
    async def test_cancellation_propagates_rather_than_counting_as_a_failure(self):
        async def push(mcp):
            if mcp["server_code"] == "mcp.s1":
                raise asyncio.CancelledError()
            return True

        with pytest.raises(asyncio.CancelledError):
            await fan_out_mcp_details(
                mcps=_mcps(2), push_one=push, concurrency=10, bot_id="bot1",
            )

    @pytest.mark.asyncio
    async def test_empty_batch_is_a_no_op(self):
        async def push(_mcp):  # pragma: no cover - must never be called
            raise AssertionError("nothing to deliver")

        assert await fan_out_mcp_details(
            mcps=[], push_one=push, concurrency=10, bot_id="bot1",
        ) == ([], [])


class TestFanOutDeviceOfflineCircuitBreak:
    """``DeviceOfflineError`` aborts the batch for that bot without ERROR noise.

    A device that one delivery proved offline cannot accept the remaining
    MCP items either: queued entries skip their device write entirely, the
    typed error propagates so the projection degrades to PENDING, and the
    steady state never lands in the ERROR channel.
    """

    @pytest.mark.asyncio
    async def test_offline_aborts_remaining_items_single_flight(self, caplog):
        from agentclaw.community.core.devices.services.device_context import (
            DeviceOfflineError,
        )

        pushed = []

        async def push(mcp):
            pushed.append(mcp["server_code"])
            raise DeviceOfflineError("Device is offline")

        with caplog.at_level("INFO"):
            with pytest.raises(DeviceOfflineError):
                await fan_out_mcp_details(
                    mcps=_mcps(20), push_one=push, concurrency=1, bot_id="bot1",
                )

        assert pushed == ["mcp.s0"], "once the device is proven offline, skip the rest"
        assert not [
            r for r in caplog.records if r.levelno >= logging.ERROR
        ], "offline is a steady state: the fan-out must not log at ERROR level"

    @pytest.mark.asyncio
    async def test_offline_after_success_still_aborts_the_rest(self, caplog):
        from agentclaw.community.core.devices.services.device_context import (
            DeviceOfflineError,
        )

        pushed = []

        async def push(mcp):
            pushed.append(mcp["server_code"])
            if len(pushed) > 1:
                raise DeviceOfflineError("Device is offline")
            return True

        with caplog.at_level("INFO"):
            with pytest.raises(DeviceOfflineError):
                await fan_out_mcp_details(
                    mcps=_mcps(10), push_one=push, concurrency=1, bot_id="bot1",
                )

        assert pushed == ["mcp.s0", "mcp.s1"]
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]

    @pytest.mark.asyncio
    async def test_offline_waits_for_inflight_siblings_before_raising(self):
        from agentclaw.community.core.devices.services.device_context import (
            DeviceOfflineError,
        )

        finished = []

        async def push(mcp):
            await asyncio.sleep(0.01)
            if mcp["server_code"] == "mcp.s1":
                raise DeviceOfflineError("Device is offline")
            finished.append(mcp["server_code"])
            return True

        with pytest.raises(DeviceOfflineError):
            await fan_out_mcp_details(
                mcps=_mcps(2), push_one=push, concurrency=2, bot_id="bot1",
            )

        assert "mcp.s0" in finished, "siblings already in flight still settle"

    @pytest.mark.asyncio
    async def test_logged_offline_digest_uses_class_name_only(self, caplog):
        from agentclaw.community.core.devices.services.device_context import (
            DeviceOfflineError,
        )

        async def push(mcp):
            raise DeviceOfflineError(
                "https://user:secret-token-xyz@example.com/v1 should not leak"
            )

        with caplog.at_level("WARNING"):
            with pytest.raises(DeviceOfflineError):
                await fan_out_mcp_details(
                    mcps=_mcps(1), push_one=push, concurrency=1, bot_id="bot1",
                )

        messages = [rec.getMessage() for rec in caplog.records]
        assert any("error=DeviceOfflineError" in msg for msg in messages)
        assert not any("secret-token-xyz" in msg for msg in messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_typed_conflict_waits_for_siblings_and_keeps_cancellation_priority(cancel):
    from agentclaw.community.core.skill_center.errors import SkillSetControlPlaneConflictError
    completed = []
    async def push(mcp):
        if mcp["server_code"] == "conflict":
            raise SkillSetControlPlaneConflictError("RESOURCE_ALREADY_IN_ANOTHER_SKILL_SET")
        completed.append(mcp["server_code"])
        if cancel:
            raise asyncio.CancelledError()
        return True
    expected = asyncio.CancelledError if cancel else SkillSetControlPlaneConflictError
    with pytest.raises(expected):
        await fan_out_mcp_details(
            mcps=[{"server_code": "conflict"}, {"server_code": "sibling"}],
            push_one=push, concurrency=2, bot_id="bot",
        )
    assert completed == ["sibling"]


class TestErrorDigestInLogs:
    """The aggregation ERROR lines must expose bounded safe reasons without leaking secrets.

    Error aggregation groups incidents by the ``error=...`` tail of these lines:
    typed ``McpDeliveryReasonError`` failures include their fixed ``safe_reason``
    code, while all other exceptions log only their class name.
    """

    @pytest.mark.asyncio
    async def test_typed_delivery_error_log_includes_safe_reason_code(self, caplog):
        from agentclaw.community.core.devices.services.mcp_device_payload import (
            McpDeliveryReasonError,
        )

        async def push(mcp):
            raise McpDeliveryReasonError(
                "HTTP_500",
                "Create MCP failed after 4 attempts: HTTP_500",
            )

        with caplog.at_level("ERROR"):
            successes, failures = await fan_out_mcp_details(
                mcps=_mcps(1), push_one=push, concurrency=10, bot_id="desktop_bot_x",
            )

        assert not successes and [m["server_code"] for m in failures] == ["mcp.s0"]
        assert any(
            "[MCPSyncService] 同步 mcp.s0 异常, bot_id=desktop_bot_x, "
            "error=McpDeliveryReasonError (HTTP_500)"
            in rec.getMessage()
            for rec in caplog.records
        ), "typed delivery errors must expose their bounded safe_reason code"

    @pytest.mark.asyncio
    async def test_payload_prep_missing_endpoint_logs_warning_not_error(self, caplog):
        # MISSING_ENDPOINT (the MCP Center has no usable endpoint for the
        # target env) is a steady-state config skip, not a runtime fault. It
        # must not reach the ERROR/CDO ONLINE_ERROR channel — warn instead —
        # while the MCP still records as a failed delivery.
        from agentclaw.community.core.devices.services.mcp_device_payload import (
            McpDeliveryReasonError,
        )

        async def push(mcp):
            raise McpDeliveryReasonError(
                "MISSING_ENDPOINT",
                "MCP服务器 mcp.s0 没有可用的PROD环境端点(OFFICE/INTERNET网络)，请检查MCP Center配置",
            )

        with caplog.at_level("DEBUG"):
            successes, failures = await fan_out_mcp_details(
                mcps=_mcps(1), push_one=push, concurrency=10, bot_id="desktop_bot_x",
            )

        assert not successes and [m["server_code"] for m in failures] == ["mcp.s0"]
        assert not [
            rec for rec in caplog.records if rec.levelno >= logging.ERROR
        ], "MISSING_ENDPOINT is a steady-state config skip, not a runtime fault"
        assert any(
            rec.levelno == logging.WARNING
            and "no usable endpoint" in rec.getMessage()
            and "McpDeliveryReasonError (MISSING_ENDPOINT)" in rec.getMessage()
            for rec in caplog.records
        ), "stale MCP Center endpoint config surfaces the typed reason at warning"

    @pytest.mark.asyncio
    async def test_untyped_delivery_error_redacts_sensitive_url_and_token(self, caplog):
        async def push(mcp):
            raise RuntimeError(
                "https://user:secret-token-xyz@example.com/v1?api_key=sk-test-999"
            )

        with caplog.at_level("ERROR"):
            successes, failures = await fan_out_mcp_details(
                mcps=_mcps(1), push_one=push, concurrency=10, bot_id="desktop_bot_x",
            )

        assert not successes and [m["server_code"] for m in failures] == ["mcp.s0"]
        messages = [rec.getMessage() for rec in caplog.records]
        assert any(
            "[MCPSyncService] 同步 mcp.s0 异常, bot_id=desktop_bot_x, error=RuntimeError"
            in msg
            for msg in messages
        )
        joined = "\n".join(messages)
        for forbidden in ("secret-token-xyz", "sk-test-999", "example.com"):
            assert forbidden not in joined

    @pytest.mark.asyncio
    async def test_dispatch_failure_log_redacts_raw_message(self, caplog):
        from agentclaw.community.core.mcp.services.detail_delivery import (
            McpDetailNotDispatchedError,
        )

        async def push(mcp):
            raise McpDetailNotDispatchedError(
                "https://user:secret-token-xyz@example.com/v1?api_key=sk-test-999"
            )

        with caplog.at_level("ERROR"):
            successes, failures = await fan_out_mcp_details(
                mcps=_mcps(1), push_one=push, concurrency=10, bot_id="desktop_bot_x",
            )

        assert not successes and [m["server_code"] for m in failures] == ["mcp.s0"]
        messages = [rec.getMessage() for rec in caplog.records]
        assert any(
            "[MCPSyncService] 任务异常 mcp.s0, bot_id=desktop_bot_x, "
            "error=McpDetailNotDispatchedError"
            in msg
            for msg in messages
        )
        joined = "\n".join(messages)
        for forbidden in ("secret-token-xyz", "sk-test-999", "example.com"):
            assert forbidden not in joined
