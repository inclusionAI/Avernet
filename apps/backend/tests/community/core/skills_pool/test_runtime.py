"""Skills Pool 当前运行时 transport contract。"""

from __future__ import annotations

import asyncio
import logging
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agentclaw.community.core.devices.services.device_context import DeviceContext
from agentclaw.community.core.devices.services.device_context import DeviceOfflineError
from agentclaw.community.core.skills_pool import runtime as skills_pool_runtime
from agentclaw.community.core.skills_pool.models import (
    MappingProjectionStatus,
    MappingResultReason,
    PoolCutoverStatus,
    PoolSkillMapping,
)
from agentclaw.community.core.skills_pool.quarantine import (
    RuntimeQuarantineCleanupStatus,
)
from agentclaw.community.core.skills_pool.ports import LegacyMappingApplyRequired
from agentclaw.community.core.skills_pool.ports import CenterContentContractUnsupported
from agentclaw.community.core.skill_center.canonical_center_store import (
    CanonicalCenterVersionIdentity,
)
from agentclaw.community.core.skill_center.center_content_distribution import (
    CenterContentPendingPackage,
    CenterContentRequest,
)
from agentclaw.community.core.skills_pool.runtime import OpenClawSkillsPoolRuntime
from agentclaw.community.plugins.local.device_adapter_transport import (
    InMemoryDeviceAdapterTransport,
)
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterEndpointNotFoundError,
    DeviceAdapterHTTPStatusError,
    DeviceAdapterTimeoutError,
)
from agentclaw.community.core.skill_center.services.runtime_layout_probe import (
    MAPPING_V3_CONTRACT_VERSION,
)


class FakeResolver:
    def __init__(self, provider: str = "local") -> None:
        self.calls: list[tuple[str, str]] = []
        self.provider = provider

    def resolve_for_bot(self, bot_id: str, user_id: str):
        self.calls.append((bot_id, user_id))
        return SimpleNamespace(
            conn_info={"binding": len(self.calls), "provider": self.provider}
        )


class FakeTransport:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def invoke(
        self,
        conn_info,
        method,
        path,
        *,
        body,
        timeout,
    ):
        self.calls.append(
            {
                "conn_info": conn_info,
                "method": method,
                "path": path,
                "body": body,
                "timeout": timeout,
            }
        )
        if path.endswith(("/activate", "/rollback")):
            return {
                "success": True,
                "data": {
                    "committed": True,
                    "status": "COMMITTED",
                    "evidence": {},
                },
            }
        if path.endswith("/publish"):
            return {"success": True, "data": {"published": True}}
        return {"success": True, "data": {"valid": True}}


class FakeProbe:
    async def probe_bot(self, **kwargs):
        return kwargs


def _context(bot_id: str = "bot-1", user_id: str = "owner-1") -> DeviceContext:
    return DeviceContext(
        provider="local",
        conn_info={"binding": 1, "provider": "local"},
        binding_id=1,
        bot_id=bot_id,
        user_id=user_id,
        bot_type="desktop",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", [False, True], ids=["retire", "replace"])
async def test_local_transport_apply_matches_runtime_consumer_contract(replacement: bool) -> None:
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(), adapter_transport=InMemoryDeviceAdapterTransport(),
        probe_service=FakeProbe(),
    )
    desired = PoolSkillMapping("local", "package", "writer")
    retired = PoolSkillMapping("repo", "old-package", "writer" if replacement else "old-writer")

    result = await runtime.apply_mappings(
        context=_context("bot", "owner"), engine="openclaw",
        mappings=[desired, desired], retired_mappings=[retired, retired],
    )

    assert result.status is MappingProjectionStatus.CONVERGED
    expected = [("APPLY", desired)]
    if not replacement:
        expected.append(("RETIRE", retired))
    assert [(item.action, item.mapping) for item in result.items] == expected
    assert result.evidence == {"simulated": True}


class CenterEnsureTransport(FakeTransport):
    async def invoke(self, conn_info, method, path, *, body, timeout):
        if path.endswith("/center/ensure"):
            self.calls.append(
                {
                    "conn_info": conn_info,
                    "method": method,
                    "path": path,
                    "body": body,
                    "timeout": timeout,
                }
            )
            return {"success": True, "data": {"ok": body["items"], "failed": []}}
        return await super().invoke(conn_info, method, path, body=body, timeout=timeout)


class FutureStatusTransport(FakeTransport):
    async def invoke(self, conn_info, method, path, *, body, timeout):
        response = await super().invoke(
            conn_info,
            method,
            path,
            body=body,
            timeout=timeout,
        )
        if path.endswith("/activate"):
            response["data"] = {
                "committed": True,
                "status": "FUTURE_STATUS",
                "evidence": {"source": "newer-engine"},
            }
        return response


class QuarantineTransport(FakeTransport):
    def __init__(self, status: str) -> None:
        super().__init__()
        self.status = status

    async def invoke(self, conn_info, method, path, *, body, timeout):
        await super().invoke(
            conn_info,
            method,
            path,
            body=body,
            timeout=timeout,
        )
        return {
            "success": True,
            "data": {
                "status": self.status,
                "evidence": {"generation_scoped": True},
            },
        }


class ApplyTransport(FakeTransport):
    def __init__(
        self,
        failure: Exception | None = None,
        *,
        health_engine: str = "openclaw",
    ) -> None:
        super().__init__()
        self.failure = failure
        self.health_engine = health_engine

    async def invoke(
        self, conn_info, method, path, *, body=None, timeout=None
    ):
        self.calls.append(
            {
                "conn_info": conn_info,
                "method": method,
                "path": path,
                "body": body,
                "timeout": timeout,
            }
        )
        if path == "/api/skills/mappings/apply":
            if self.failure is not None:
                raise self.failure
            return {
                "success": True,
                "data": {
                    "status": "CONVERGED",
                    "items": [
                        {
                            "mapping": body["mappings"][0],
                            "target": "",
                            "action": "APPLY",
                            "status": "CONVERGED",
                            "retryable": False,
                        }
                    ],
                    "issues": [],
                    "evidence": {},
                },
            }
        if path == "/health":
            return {"status": "ok", "engine": self.health_engine}
        raise AssertionError(path)


class _TransientAdapterTransport(FakeTransport):
    """Raises a transient adapter HTTP status on the first N publish/verify calls.

    The containerized engine adapter intermittently answers 5xx for a
    sub-second window (e.g. a concurrent user skill edit races the symlink
    write). This transport reproduces that signature: it fails the first
    ``failures`` calls for the chosen layout path with
    ``DeviceAdapterHTTPStatusError`` and otherwise returns the success
    envelope the runtime ordinarily parses.
    """

    PUBLISH_PATH = "/api/skills/layout/mappings/publish"
    VERIFY_PATH = "/api/skills/layout/mappings/verify"

    def __init__(self, *, fail_path: str, status_code: int, failures: int) -> None:
        super().__init__()
        self.fail_path = fail_path
        self.status_code = status_code
        self.remaining_failures = failures

    async def invoke(self, conn_info, method, path, *, body, timeout):
        self.calls.append(
            {
                "conn_info": conn_info,
                "method": method,
                "path": path,
                "body": body,
                "timeout": timeout,
            }
        )
        if path == self.fail_path and self.remaining_failures > 0:
            self.remaining_failures -= 1
            raise DeviceAdapterHTTPStatusError(self.status_code, "transient")
        if path.endswith("/publish"):
            return {"success": True, "data": {"published": True}}
        return {"success": True, "data": {"valid": True}}


class _AlwaysThrowTransport(FakeTransport):
    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error

    async def invoke(self, conn_info, method, path, *, body, timeout):
        self.calls.append(
            {
                "conn_info": conn_info,
                "method": method,
                "path": path,
                "body": body,
                "timeout": timeout,
            }
        )
        raise self.error


async def _noop_async_sleep(_seconds: float) -> None:
    """No-op stand-in for ``asyncio.sleep`` so retry-backoff tests stay fast.

    The retry backoff is exercised for behavior, not for its wall-clock value;
    patching ``asyncio.sleep`` with this coroutine keeps the tests free of
    real sleeps while ``time.perf_counter`` still advances the budget.
    """
    return None


class _BudgetExhaustingTransport(FakeTransport):
    """Simulates a stalled adapter 5xx that surfaces after the budget elapses.

    Records the call, sleeps just past the shared wall-clock budget, then
    raises a transient 5xx — reproducing a 502/503 the proxy takes the full
    budget to surface instead of a sub-second transient blip.
    """

    def __init__(self, *, fail_path: str, status_code: int, delay_s: float) -> None:
        super().__init__()
        self.fail_path = fail_path
        self.status_code = status_code
        self.delay_s = delay_s

    async def invoke(self, conn_info, method, path, *, body, timeout):
        self.calls.append(
            {
                "conn_info": conn_info,
                "method": method,
                "path": path,
                "body": body,
                "timeout": timeout,
            }
        )
        if path == self.fail_path:
            await asyncio.sleep(self.delay_s)
            raise DeviceAdapterHTTPStatusError(self.status_code, "stall")
        if path.endswith("/publish"):
            return {"success": True, "data": {"published": True}}
        return {"success": True, "data": {"valid": True}}


@pytest.mark.asyncio
async def test_daily_apply_uses_one_transport_call_and_parses_logical_item() -> None:
    transport = ApplyTransport()
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )
    mapping = PoolSkillMapping("local", "package", "display-name")

    result = await runtime.apply_mappings(
        context=_context(),
        engine="openclaw",
        mappings=[mapping],
    )

    assert result.status is MappingProjectionStatus.CONVERGED
    assert result.items[0].mapping == mapping
    assert [call["path"] for call in transport.calls] == [
        "/api/skills/mappings/apply"
    ]


@pytest.mark.asyncio
async def test_standard_route_miss_requires_matching_health_before_fallback() -> None:
    transport = ApplyTransport(
        DeviceAdapterEndpointNotFoundError(
            '{"detail":"Not Found"}', standard_route_missing=True
        )
    )
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )

    with pytest.raises(LegacyMappingApplyRequired):
        await runtime.apply_mappings(
            context=_context(),
            engine="openclaw",
            mappings=[],
        )

    assert [call["path"] for call in transport.calls] == [
        "/api/skills/mappings/apply",
        "/health",
    ]
    assert transport.calls[0]["conn_info"] is transport.calls[1]["conn_info"]


@pytest.mark.asyncio
async def test_structured_apply_unsupported_requires_legacy_fallback() -> None:
    transport = ApplyTransport(
        DeviceAdapterHTTPStatusError(
            501,
            '{"detail":{"code":"SKILL_MAPPINGS_APPLY_UNSUPPORTED",'
            '"message":"active Engine does not implement logical mapping apply"}}',
        )
    )
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )

    with pytest.raises(LegacyMappingApplyRequired):
        await runtime.apply_mappings(
            context=_context(),
            engine="openclaw",
            mappings=[],
        )

    assert [call["path"] for call in transport.calls] == [
        "/api/skills/mappings/apply"
    ]


@pytest.mark.asyncio
async def test_malformed_501_does_not_authorize_legacy_fallback() -> None:
    transport = ApplyTransport(DeviceAdapterHTTPStatusError(501, "not-json"))
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )

    result = await runtime.apply_mappings(
        context=_context(),
        engine="openclaw",
        mappings=[],
    )

    assert result.status is MappingProjectionStatus.PENDING
    assert [call["path"] for call in transport.calls] == [
        "/api/skills/mappings/apply"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        DeviceAdapterEndpointNotFoundError("application 404"),
        RuntimeError("unexpected adapter failure"),
    ],
)
async def test_unknown_apply_failure_never_switches_write_protocol(
    failure: Exception,
) -> None:
    transport = ApplyTransport(failure)
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )

    result = await runtime.apply_mappings(
        context=_context(),
        engine="openclaw",
        mappings=[],
    )

    assert result.status is MappingProjectionStatus.PENDING
    assert [call["path"] for call in transport.calls] == [
        "/api/skills/mappings/apply"
    ]


@pytest.mark.asyncio
async def test_unknown_apply_failure_logs_error_with_outcome_unknown_reason(
    caplog,
) -> None:
    """A non-classified apply failure still escalates to the production error.

    The generic ``except Exception`` is the only remaining ERROR path once the
    timeout branch is classified: an unexpected exception must keep the
    unresolved ``runtime_mapping_apply_outcome_unknown`` reason, surface at ERROR
    with the historical signature, stay pending and never switch the write protocol.
    """
    transport = ApplyTransport(RuntimeError("unexpected adapter failure"))
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )
    caplog.set_level(logging.DEBUG)

    result = await runtime.apply_mappings(
        context=_context(),
        engine="openclaw",
        mappings=[],
    )

    assert result.status is MappingProjectionStatus.PENDING
    assert result.evidence == {
        "reason": "runtime_mapping_apply_outcome_unknown",
        "error_type": "RuntimeError",
    }
    assert [call["path"] for call in transport.calls] == [
        "/api/skills/mappings/apply"
    ]
    assert any(
        record.levelno >= logging.ERROR
        and "[skills_pool.runtime] logical mapping apply unavailable bot_id="
        in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_apply_timeout_degrades_to_pending_warning_and_not_error(caplog) -> None:
    """A classified adapter timeout is a transient outage, not a production error.

    Reproduces the production online-error signature
    ``[skills_pool.runtime] logical mapping apply unavailable bot_id=...``
    that fired when adapter /api/skills/mappings/apply timed out: the bare
    except-Exception branch logged it at ERROR. The fixed branch must surface the
    timed-out apply at WARNING with the dedicated reason, keep it pending so the
    caller never switches the write protocol, and never log at ERROR.
    """
    transport = ApplyTransport(DeviceAdapterTimeoutError("deadline"))
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )
    caplog.set_level(logging.DEBUG)

    result = await runtime.apply_mappings(
        context=_context(),
        engine="openclaw",
        mappings=[],
    )

    assert result.status is MappingProjectionStatus.PENDING
    assert result.evidence == {
        "reason": "runtime_mapping_apply_timeout",
        "error_type": "DeviceAdapterTimeoutError",
    }
    assert [call["path"] for call in transport.calls] == [
        "/api/skills/mappings/apply"
    ]
    assert any(
        record.levelno == logging.WARNING
        and "logical mapping apply timed out" in record.getMessage()
        for record in caplog.records
    )
    assert not any(
        record.levelno >= logging.ERROR
        and "[skills_pool.runtime]" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [400, 401, 403, 500])
async def test_http_failure_never_switches_write_protocol(status_code: int) -> None:
    transport = ApplyTransport(
        DeviceAdapterHTTPStatusError(status_code, "rejected")
    )
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )

    result = await runtime.apply_mappings(
        context=_context(),
        engine="openclaw",
        mappings=[],
    )

    assert result.status is MappingProjectionStatus.PENDING
    assert [call["path"] for call in transport.calls] == [
        "/api/skills/mappings/apply"
    ]


@pytest.mark.asyncio
async def test_device_offline_apply_degrades_to_unavailable_without_error_log(
    monkeypatch,
) -> None:
    """A DeviceOfflineError from the transport boundary is a deterministic
    "device no longer exists" state (a RuntimeError, so the
    DeviceAdapterHTTPStatusError clause above misses it). It must degrade to
    the explicit ``runtime_mapping_apply_device_unavailable`` unavailable
    result at WARNING, instead of falling into the generic ``except Exception``
    that does ``logger.exception`` + the unknown-outcome reason."""
    from agentclaw.community.core.skills_pool import runtime as runtime_module

    log = MagicMock()
    monkeypatch.setattr(runtime_module, "logger", log)

    transport = ApplyTransport(DeviceOfflineError("device no longer available"))
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )

    result = await runtime.apply_mappings(
        context=_context(),
        engine="openclaw",
        mappings=[],
    )

    assert result.status is MappingProjectionStatus.PENDING
    assert result.evidence["reason"] == "runtime_mapping_apply_device_unavailable"
    log.warning.assert_called_once()
    log.exception.assert_not_called()


@pytest.mark.asyncio
async def test_structured_old_dto_rejection_reports_center_contract_unsupported() -> None:
    rejection = {
        "detail": [
            {
                "type": "extra_forbidden",
                "loc": ["body", "center_content"],
                "msg": "Extra inputs are not permitted",
                "input": {"signed_url": "https://must-not-be-logged.example/secret"},
            }
        ]
    }
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=ApplyTransport(
            DeviceAdapterHTTPStatusError(422, json.dumps(rejection))
        ),
        probe_service=FakeProbe(),
    )
    identity = CanonicalCenterVersionIdentity(
        "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "17"
    )

    with pytest.raises(CenterContentContractUnsupported):
        await runtime.apply_mappings(
            context=_context(),
            engine="openclaw",
            mappings=[],
            center_content=CenterContentRequest(
                (CenterContentPendingPackage(identity),)
            ),
        )


@pytest.mark.asyncio
async def test_health_mismatch_does_not_enable_legacy_write_fallback() -> None:
    transport = ApplyTransport(
        DeviceAdapterEndpointNotFoundError(
            '{"detail":"Not Found"}', standard_route_missing=True
        ),
        health_engine="hermes",
    )
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )

    result = await runtime.apply_mappings(
        context=_context(),
        engine="openclaw",
        mappings=[],
    )

    assert result.status is MappingProjectionStatus.PENDING
    assert [call["path"] for call in transport.calls] == [
        "/api/skills/mappings/apply",
        "/health",
    ]


def test_malformed_item_types_are_rejected() -> None:
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=ApplyTransport(),
        probe_service=FakeProbe(),
    )

    result = runtime._mapping_apply_result(
        {
            "success": True,
            "data": {
                "status": "CONVERGED",
                "items": [
                    {
                        "mapping": {
                            "corpus": "local",
                            "relative_path": "package",
                            "link_name": "runtime-name",
                        },
                        "target": "",
                        "action": "APPLY",
                        "status": "CONVERGED",
                        "retryable": "false",
                    }
                ],
                "issues": [],
            },
        }
    )

    assert result.status is MappingProjectionStatus.PENDING
    assert result.evidence["reason"] == "invalid_runtime_items"


@pytest.mark.asyncio
async def test_contradictory_apply_envelope_cannot_report_converged() -> None:
    transport = ApplyTransport()

    async def contradictory(conn_info, method, path, *, body=None, timeout=None):
        transport.calls.append({"path": path})
        return {
            "success": False,
            "data": {
                "status": "CONVERGED",
                "items": [],
                "issues": [],
                "evidence": {},
            },
        }

    transport.invoke = contradictory
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )

    result = await runtime.apply_mappings(
        context=_context(),
        engine="openclaw",
        mappings=[],
    )

    assert result.status is MappingProjectionStatus.PENDING
    assert result.evidence["reason"] == "contradictory_runtime_response"


@pytest.mark.asyncio
async def test_pool_runtime_resolves_current_binding_for_each_mutation() -> None:
    resolver = FakeResolver()
    transport = FakeTransport()
    runtime = OpenClawSkillsPoolRuntime(
        resolver=resolver,
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )
    mappings = [
        PoolSkillMapping(
            corpus="local",
            relative_path="a",
            link_name="a",
        )
    ]

    cutover = await runtime.cutover(
        bot_id="bot-1",
        user_id="owner-1",
        migration_generation="generation-1",
        preparation_id="preparation-1",
        registered_local_names=["a"],
        mappings=mappings,
    )
    rollback = await runtime.rollback_to_legacy(
        bot_id="bot-1",
        user_id="owner-1",
        rollback_generation="rollback-1",
        registered_local_names=["a"],
    )
    published = await runtime.publish_mappings(
        bot_id="bot-1",
        user_id="owner-1",
        mappings=mappings,
        retired_mappings=mappings,
    )
    verified = await runtime.verify_mappings(
        bot_id="bot-1",
        user_id="owner-1",
        mappings=mappings,
        retired_mappings=mappings,
    )

    assert cutover.committed
    assert cutover.status is PoolCutoverStatus.COMMITTED
    assert rollback.committed
    assert rollback.status is PoolCutoverStatus.COMMITTED
    assert published
    assert verified
    assert resolver.calls == [
        ("bot-1", "owner-1"),
        ("bot-1", "owner-1"),
        ("bot-1", "owner-1"),
        ("bot-1", "owner-1"),
    ]
    assert [call["path"] for call in transport.calls] == [
        "/api/skills/layout/activate",
        "/api/skills/layout/rollback",
        "/api/skills/layout/mappings/publish",
        "/api/skills/layout/mappings/verify",
    ]
    logical_mapping = {
        "corpus": "local",
        "relative_path": "a",
        "link_name": "a",
    }
    for index in (0, 2, 3):
        assert (
            transport.calls[index]["body"]["mapping_contract_version"]
            == "skills-pool-mapping-v2"
        )
        assert transport.calls[index]["body"]["mappings"] == [logical_mapping]
    for index in (2, 3):
        assert transport.calls[index]["body"]["retired_mappings"] == [logical_mapping]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["publish_mappings", "verify_mappings"])
@pytest.mark.parametrize(
    "failure",
    [
        DeviceAdapterEndpointNotFoundError(
            '{"detail":"Not Found"}', standard_route_missing=True
        ),
        DeviceAdapterHTTPStatusError(501, '{"detail":"unsupported"}'),
    ],
    ids=["route-missing", "capability-unsupported"],
)
async def test_legacy_mapping_contract_unavailable_is_not_retryable(
    operation: str,
    failure: Exception,
) -> None:
    transport = FakeTransport()

    async def reject(*_args, **_kwargs):
        raise failure

    transport.invoke = reject
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )

    result = await getattr(runtime, operation)(
        bot_id="bot-1",
        user_id="owner-1",
        mappings=[],
    )

    assert result.status is MappingProjectionStatus.DEGRADED
    assert result.reason is MappingResultReason.ENGINE_SKILL_MAPPING_UNSUPPORTED
    assert result.evidence == {"reason": "engine_skill_mapping_unsupported"}


@pytest.mark.asyncio
async def test_pool_runtime_logs_device_context_resolution_timing(caplog) -> None:
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=FakeTransport(),
        probe_service=FakeProbe(),
    )
    caplog.set_level(logging.INFO)

    assert await runtime.verify_mappings(
        bot_id="bot-1",
        user_id="owner-1",
        mappings=[],
    )

    assert any(
        "[skills_pool.runtime] timing stage=resolve_device_context"
        in record.getMessage()
        and "bot_id=bot-1" in record.getMessage()
        and "path=/api/skills/layout/mappings/verify" in record.getMessage()
        and "duration_ms=" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["local", "baas"])
async def test_repo_retirement_projection_reaches_each_device_provider(
    provider: str,
) -> None:
    """Repo Direct deactivate clears the old entry for Local and BaaS engines."""
    transport = FakeTransport()
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(provider),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )
    retired = PoolSkillMapping(
        corpus="repo", relative_path="tools/repo", link_name="repo"
    )

    assert await runtime.publish_mappings(
        bot_id="bot-1",
        user_id="owner-1",
        mappings=[],
        retired_mappings=[retired],
    )
    assert await runtime.verify_mappings(
        bot_id="bot-1",
        user_id="owner-1",
        mappings=[],
        retired_mappings=[retired],
    )

    for call in transport.calls:
        assert call["conn_info"]["provider"] == provider
        assert call["body"]["mappings"] == []
        assert call["body"]["retired_mappings"] == [
            {"corpus": "repo", "relative_path": "tools/repo", "link_name": "repo"}
        ]


@pytest.mark.asyncio
async def test_pool_runtime_fails_closed_for_unknown_engine_status() -> None:
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=FutureStatusTransport(),
        probe_service=FakeProbe(),
    )

    result = await runtime.cutover(
        bot_id="bot-1",
        user_id="owner-1",
        migration_generation="generation-1",
        preparation_id="preparation-1",
        registered_local_names=[],
        mappings=[],
    )

    assert result.status is PoolCutoverStatus.UNKNOWN
    assert not result.committed
    assert result.evidence == {
        "source": "newer-engine",
        "raw_status": "FUTURE_STATUS",
    }


@pytest.mark.asyncio
async def test_pool_runtime_returns_typed_quarantine_cleanup_result() -> None:
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=QuarantineTransport("CLEANED"),
        probe_service=FakeProbe(),
    )

    result = await runtime.cleanup_quarantine(
        bot_id="bot-1",
        user_id="owner-1",
        engine="openclaw",
        migration_generation="generation-1",
    )

    assert result.status is RuntimeQuarantineCleanupStatus.CLEANED
    assert result.evidence == {"generation_scoped": True}


@pytest.mark.asyncio
async def test_center_mapping_is_ensured_before_full_v3_publish() -> None:
    transport = CenterEnsureTransport()
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )
    mapping = PoolSkillMapping(
        corpus="center",
        relative_path=None,
        link_name="risk-review",
        skill_uuid="2e0f2a89-5f8e-4df2-bc3e-797f5f02d26a",
        sc_version_number="2026.8.19",
    )

    assert await runtime.publish_mappings(
        bot_id="bot-1",
        user_id="owner-1",
        mappings=[mapping],
        mapping_contract_version=MAPPING_V3_CONTRACT_VERSION,
    )
    assert [call["path"] for call in transport.calls] == [
        "/api/skills/center/ensure",
        "/api/skills/layout/mappings/publish",
    ]


@pytest.mark.asyncio
async def test_pool_runtime_fails_closed_for_unknown_cleanup_status() -> None:
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=QuarantineTransport("FUTURE_STATUS"),
        probe_service=FakeProbe(),
    )

    result = await runtime.cleanup_quarantine(
        bot_id="bot-1",
        user_id="owner-1",
        engine="openclaw",
        migration_generation="generation-1",
    )

    assert result.status is RuntimeQuarantineCleanupStatus.INVALID
    assert result.evidence == {
        "generation_scoped": True,
        "reason": "invalid_runtime_response",
        "raw_status": "FUTURE_STATUS",
    }


_MAPPING_OPERATION_PATH = {
    "publish_mappings": "/api/skills/layout/mappings/publish",
    "verify_mappings": "/api/skills/layout/mappings/verify",
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation", list(_MAPPING_OPERATION_PATH), ids=["publish", "verify"]
)
@pytest.mark.parametrize("status_code", [500, 502, 503])
async def test_mapping_invoke_retries_one_transient_adapter_5xx(
    operation: str, status_code: int, caplog, monkeypatch
) -> None:
    """One sub-second transient 5xx is absorbed within the same convergence pass.

    The engine adapter self-heals inside a second (publish fails, then the
    immediate verify against the same adapter succeeds); without an in-call
    retry the convergence attempt fails noisily and recovery is deferred to a
    later tick. A single bounded retry collapses that into a success.
    """
    monkeypatch.setattr(asyncio, "sleep", _noop_async_sleep)
    transport = _TransientAdapterTransport(
        fail_path=_MAPPING_OPERATION_PATH[operation],
        status_code=status_code,
        failures=1,
    )
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )
    caplog.set_level(logging.WARNING)

    result = await getattr(runtime, operation)(
        bot_id="bot-1", user_id="owner-1", mappings=[]
    )

    assert bool(result) is True
    invoked = [c for c in transport.calls if c["path"] == _MAPPING_OPERATION_PATH[operation]]
    assert len(invoked) == 2
    assert any(
        "transient adapter" in record.getMessage()
        and str(status_code) in record.getMessage()
        for record in caplog.records
    )
    assert not any(
        "HTTP failure" in record.getMessage()
        and record.levelno >= logging.ERROR
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_publish_persistent_5xx_surfaces_after_one_retry(
    caplog, monkeypatch
) -> None:
    """A 5xx that does not self-heal still surfaces as the existing failure.

    The retry is bounded to a single attempt; a persistent failure keeps the
    ERROR-level mapping-publish failure log and the PENDING (retryable)
    result so convergence surfaces the genuinely-broken adapter instead of
    looping silently.
    """
    monkeypatch.setattr(asyncio, "sleep", _noop_async_sleep)
    transport = _TransientAdapterTransport(
        fail_path="/api/skills/layout/mappings/publish",
        status_code=500,
        failures=5,
    )
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )
    caplog.set_level(logging.DEBUG)

    result = await runtime.publish_mappings(
        bot_id="bot-1", user_id="owner-1", mappings=[]
    )

    assert result.published is False
    assert result.status is MappingProjectionStatus.PENDING
    invoked = [
        c for c in transport.calls if c["path"] == "/api/skills/layout/mappings/publish"
    ]
    assert len(invoked) == 2
    assert any(
        "mapping publish HTTP failure" in record.getMessage()
        and "status=500" in record.getMessage()
        and record.levelno == logging.ERROR
        for record in caplog.records
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation", list(_MAPPING_OPERATION_PATH), ids=["publish", "verify"]
)
@pytest.mark.parametrize("status_code", [500, 502, 503])
async def test_mapping_persistent_5xx_surfaces_after_one_retry(
    operation: str, status_code: int, caplog, monkeypatch
) -> None:
    """A persistent 5xx on publish or verify surfaces after a single retry.

    Mirrors the publish-persistent assertion for the verify path: the retry is
    bounded to one extra attempt, and a non-self-healing failure keeps the
    error-level mapping failure log plus the PENDING (retryable) result so the
    genuinely-broken adapter is surfaced rather than looping silently.
    """
    monkeypatch.setattr(asyncio, "sleep", _noop_async_sleep)
    transport = _TransientAdapterTransport(
        fail_path=_MAPPING_OPERATION_PATH[operation],
        status_code=status_code,
        failures=5,
    )
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )
    caplog.set_level(logging.DEBUG)

    result = await getattr(runtime, operation)(
        bot_id="bot-1", user_id="owner-1", mappings=[]
    )

    assert not bool(result)
    assert result.status is MappingProjectionStatus.PENDING
    invoked = [c for c in transport.calls if c["path"] == _MAPPING_OPERATION_PATH[operation]]
    assert len(invoked) == 2
    label = "mapping publish" if operation == "publish_mappings" else "mapping verify"
    assert any(
        f"{label} HTTP failure" in record.getMessage()
        and f"status={status_code}" in record.getMessage()
        and record.levelno == logging.ERROR
        for record in caplog.records
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation", list(_MAPPING_OPERATION_PATH), ids=["publish", "verify"]
)
@pytest.mark.parametrize("status_code", [409, 422])
async def test_mapping_invoke_does_not_retry_non_transient_client_status(
    operation: str, status_code: int
) -> None:
    """Validation/client errors are permanent contract rejections, not retries.

    A 4xx is a definite adapter decision (not an unknown-timeout 504 and not
    a transient 5xx); retrying would only echo the rejection. One call is
    issued and the existing classification still wins.
    """
    transport = _TransientAdapterTransport(
        fail_path=_MAPPING_OPERATION_PATH[operation],
        status_code=status_code,
        failures=1,
    )
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )

    await getattr(runtime, operation)(bot_id="bot-1", user_id="owner-1", mappings=[])

    invoked = [c for c in transport.calls if c["path"] == _MAPPING_OPERATION_PATH[operation]]
    assert len(invoked) == 1


@pytest.mark.asyncio
async def test_publish_does_not_retry_timeout_with_unknown_commit() -> None:
    """A 504/timeout has an unknown commit outcome and is never retried in-call.

    The convergence loop re-runs the full snapshot on the next tick once the
    outcome is known; an in-call retry on an unknown-commit timeout could
    re-publish a snapshot that already committed.
    """
    transport = _AlwaysThrowTransport(DeviceAdapterTimeoutError("Adapter timed out"))
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )

    result = await runtime.publish_mappings(
        bot_id="bot-1", user_id="owner-1", mappings=[]
    )

    assert result.published is False
    assert result.status is MappingProjectionStatus.PENDING
    assert [c["path"] for c in transport.calls] == [
        "/api/skills/layout/mappings/publish"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation", list(_MAPPING_OPERATION_PATH), ids=["publish", "verify"]
)
@pytest.mark.parametrize("status_code", [500, 502, 503])
async def test_mapping_invoke_skips_retry_when_shared_budget_exhausted(
    operation: str, status_code: int, monkeypatch
) -> None:
    """A first attempt that exhausts the shared wall-clock budget is not retried.

    A stalled adapter that surfaces a transient 5xx only after the budget
    elapses (e.g. a proxy that holds the connection for the full timeout
    before returning 502/503) leaves no room for a second attempt. The retry
    is skipped — also confirming the failure was not a sub-second transient
    blip — and recovery defers to the next convergence tick instead of
    pushing the synchronous publish/verify mutation past the gateway timeout.
    """
    budget_s = 0.02
    delay_s = 0.06
    monkeypatch.setattr(skills_pool_runtime, "_MAPPING_INVOKE_TIMEOUT_S", budget_s)
    transport = _BudgetExhaustingTransport(
        fail_path=_MAPPING_OPERATION_PATH[operation],
        status_code=status_code,
        delay_s=delay_s,
    )
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )

    result = await getattr(runtime, operation)(
        bot_id="bot-1", user_id="owner-1", mappings=[]
    )

    assert not bool(result)
    assert result.status is MappingProjectionStatus.PENDING
    invoked = [c for c in transport.calls if c["path"] == _MAPPING_OPERATION_PATH[operation]]
    assert len(invoked) == 1
    # Only a sub-second budget slice was handed to the (stalled) attempt.
    assert invoked[0]["timeout"] <= budget_s


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation", list(_MAPPING_OPERATION_PATH), ids=["publish", "verify"]
)
@pytest.mark.parametrize(
    "failure",
    [
        DeviceAdapterHTTPStatusError(501, '{"detail":"unsupported"}'),
        DeviceAdapterEndpointNotFoundError(
            '{"detail":"Not Found"}', standard_route_missing=True
        ),
        DeviceAdapterTimeoutError("Adapter timed out"),
    ],
    ids=["501-unsupported", "404-route-missing", "timeout-unknown-commit"],
)
async def test_mapping_invoke_single_shot_for_non_transient_or_unknown_commit(
    operation: str, failure: Exception
) -> None:
    """Non-transient and unknown-commit failures are never retried in-call.

    501 (capability unsupported), a route-missing 404
    (``DeviceAdapterEndpointNotFoundError``) and a 504/timeout (unknown commit
    outcome) all bypass the transient-retry hatch — exactly one transport call
    is issued so callers' existing classification still wins and a snapshot
    whose commit state is genuinely unknown is never re-issued blindly.
    """
    transport = _AlwaysThrowTransport(failure)
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )

    await getattr(runtime, operation)(bot_id="bot-1", user_id="owner-1", mappings=[])

    assert [c["path"] for c in transport.calls] == [_MAPPING_OPERATION_PATH[operation]]


@pytest.mark.asyncio
async def test_mapping_invoke_remaining_budget_passed_to_second_attempt(
    monkeypatch,
) -> None:
    """The second attempt receives the budget remaining after the first, not a
    fresh per-attempt timeout.

    The retry loop shares a single wall-clock budget across both attempts; the
    second call must be handed the leftover slice so a slow first attempt
    can never extend the worst case past the shared budget.
    """
    budget_s = 1.0
    delay_s = 0.1
    monkeypatch.setattr(skills_pool_runtime, "_MAPPING_INVOKE_TIMEOUT_S", budget_s)
    monkeypatch.setattr(asyncio, "sleep", _noop_async_sleep)

    class _DelayFirstThenSuccess(FakeTransport):
        def __init__(self) -> None:
            super().__init__()
            self._first_failed = False

        async def invoke(self, conn_info, method, path, *, body, timeout):
            self.calls.append(
                {
                    "conn_info": conn_info,
                    "method": method,
                    "path": path,
                    "body": body,
                    "timeout": timeout,
                }
            )
            if (
                path == "/api/skills/layout/mappings/publish"
                and not self._first_failed
            ):
                self._first_failed = True
                await asyncio.sleep(delay_s)
                raise DeviceAdapterHTTPStatusError(502, "transient")
            if path.endswith("/publish"):
                return {"success": True, "data": {"published": True}}
            return {"success": True, "data": {"valid": True}}

    transport = _DelayFirstThenSuccess()
    runtime = OpenClawSkillsPoolRuntime(
        resolver=FakeResolver(),
        adapter_transport=transport,
        probe_service=FakeProbe(),
    )

    await runtime.publish_mappings(bot_id="bot-1", user_id="owner-1", mappings=[])

    invoked = [c for c in transport.calls if c["path"] == "/api/skills/layout/mappings/publish"]
    assert len(invoked) == 2
    first_timeout = invoked[0]["timeout"]
    second_timeout = invoked[1]["timeout"]
    # Both attempts are bounded by the shared budget, and the second attempt
    # never gets a fresh full budget — it can only spend what the first left.
    assert first_timeout <= budget_s
    assert second_timeout <= first_timeout
    assert second_timeout < first_timeout
