"""Tests for the shared MCP detail fan-out.

Both ``MCPSyncService._sync_mcp_details`` (collects its own list) and
``sync_mcp_details_for_bot`` (takes a caller-supplied desired state) deliver a
batch to one device through this helper, so the bound, the per-entry exception
handling and the success/failure partition live here.
"""
import asyncio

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
    """The aggregation ERROR/WARN lines must carry the raised reason.

    CDO aggregates online incidents by the ``error=...`` tail of these lines;
    logging only the class name folds device 500s, network errors and missing
    endpoints into one untriageable ``error=Exception`` signature.
    """

    @pytest.mark.asyncio
    async def test_delivery_error_log_includes_reason_message(self, caplog):
        async def push(mcp):
            raise Exception("Create MCP failed after 4 attempts: reason=HTTP_500")

        with caplog.at_level("ERROR"):
            successes, failures = await fan_out_mcp_details(
                mcps=_mcps(1), push_one=push, concurrency=10, bot_id="desktop_bot_x",
            )

        assert not successes and [m["server_code"] for m in failures] == ["mcp.s0"]
        assert any(
            "[MCPSyncService] 同步 mcp.s0 异常, bot_id=desktop_bot_x, "
            "error=Exception: Create MCP failed after 4 attempts: reason=HTTP_500"
            in rec.getMessage()
            for rec in caplog.records
        ), "the digested error must expose the raised reason, not only the class name"

    @pytest.mark.asyncio
    async def test_dispatch_failure_log_includes_reason_message(self, caplog):
        from agentclaw.community.core.mcp.services.detail_delivery import (
            McpDetailNotDispatchedError,
        )

        async def push(mcp):
            raise McpDetailNotDispatchedError("payload build failed before dispatch")

        with caplog.at_level("ERROR"):
            successes, failures = await fan_out_mcp_details(
                mcps=_mcps(1), push_one=push, concurrency=10, bot_id="desktop_bot_x",
            )

        assert not successes and [m["server_code"] for m in failures] == ["mcp.s0"]
        assert any(
            "[MCPSyncService] 任务异常 mcp.s0, bot_id=desktop_bot_x, "
            "error=McpDetailNotDispatchedError: payload build failed before dispatch"
            in rec.getMessage()
            for rec in caplog.records
        ), "gathered dispatch failures must be diagnosable from the log line alone"
