"""PerDomainRuntimeProjection Skill-half reconcile failure classification tests."""
from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agentclaw.community.core.skill_center.errors import (
    SkillSetRuntimeReconcileError,
)
from agentclaw.community.core.skill_center.runtime_projection_contract import (
    ProjectionScope,
    RuntimeProjectionStatus,
)
from agentclaw.community.core.skill_center.services.runtime_projections.per_domain import (
    PerDomainRuntimeProjection,
)


def _skill_only_plan(bot_id: str = "default") -> SimpleNamespace:
    return SimpleNamespace(
        bot_id=bot_id,
        owner_id="owner-1",
        bot={"env": "pre", "entity_id": "owner-1", "active_engine": "openclaw"},
        engine="openclaw",
        # The projection payload is opaque to the projection under test: the
        # delivery stand-in below consumes it, never the real resolver.
        projection=SimpleNamespace(skill_mappings=()),
    )


def _skill_scope() -> ProjectionScope:
    return ProjectionScope(skills=True, mcp=False)


@pytest.mark.asyncio
async def test_reconcile_error_degrades_to_warning_without_traceback(caplog):
    """The delivery boundary's classified transient wrap (pool publish/verify
    failing below ``SkillRuntimeDelivery._apply_pool_mappings``) is emitted as a
    single WARNING line naming the underlying cause class, keeping the same
    pending + delivery-uncertain outcome the next batch retries against."""
    cause = RuntimeError("baas 502")
    delivery = Mock()
    # AsyncMock cannot chain a cause onto the raised error, so raise it
    # explicitly with the cause attached, the way the delivery layer does
    # (``raise SkillSetRuntimeReconcileError() from exc``).
    async def _raise_reconcile_error(**_kwargs):
        try:
            raise cause
        except RuntimeError as exc:
            raise SkillSetRuntimeReconcileError() from exc

    delivery.deliver = AsyncMock(side_effect=_raise_reconcile_error)

    projection = PerDomainRuntimeProjection(skill_delivery=delivery)
    plan = _skill_only_plan()

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=plan, scope=_skill_scope(), service_factory=Mock()
        )

    assert result.status is RuntimeProjectionStatus.PENDING
    assert result.delivery_uncertain is True
    assert result.issues[0].code == "SKILL_RUNTIME_UNAVAILABLE"
    warnings = [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING
        and "[PerDomainRuntimeProjection]" in r.getMessage()
        and "skill projection reconcile failed" in r.getMessage()
    ]
    assert len(warnings) == 1
    assert "bot_id=default" in warnings[0].getMessage()
    assert "engine=openclaw" in warnings[0].getMessage()
    assert "cause=RuntimeError" in warnings[0].getMessage()
    # No fleet-wide ERROR storm and no traceback for a classified transient.
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert not [r for r in caplog.records if r.exc_info is not None]


@pytest.mark.asyncio
async def test_reconcile_error_without_cause_logs_unknown_cause(caplog):
    """A reconcile wrap without a chained cause still classifies down to
    WARNING, reporting ``cause=unknown`` instead of failing the log line."""
    delivery = Mock()
    delivery.deliver = AsyncMock(side_effect=SkillSetRuntimeReconcileError())

    projection = PerDomainRuntimeProjection(skill_delivery=delivery)

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=_skill_only_plan(),
            scope=_skill_scope(),
            service_factory=Mock(),
        )

    assert result.status is RuntimeProjectionStatus.PENDING
    warned = [
        r
        for r in caplog.records
        if "skill projection reconcile failed" in r.getMessage()
    ]
    assert len(warned) == 1
    assert "cause=unknown" in warned[0].getMessage()
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.asyncio
async def test_unexpected_exception_stays_at_error_with_traceback(caplog):
    """Fail-closed counterexample: exceptions the delivery layer never
    classified keep the ``except Exception`` handler — ERROR line plus
    traceback — so the new branch cannot swallow genuinely unexpected faults."""
    delivery = Mock()
    delivery.deliver = AsyncMock(side_effect=ValueError("genuinely unexpected"))

    projection = PerDomainRuntimeProjection(skill_delivery=delivery)

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=_skill_only_plan(),
            scope=_skill_scope(),
            service_factory=Mock(),
        )

    assert result.status is RuntimeProjectionStatus.PENDING
    assert result.delivery_uncertain is True
    errors = [
        r
        for r in caplog.records
        if r.levelno == logging.ERROR
        and "[PerDomainRuntimeProjection]" in r.getMessage()
        and "skill projection unavailable" in r.getMessage()
    ]
    assert len(errors) == 1, [r.getMessage() for r in caplog.records]
    assert errors[0].exc_info is not None
    assert "bot_id=default" in errors[0].getMessage()
    # The WARNING classification must not have been applied.
    assert not [
        r
        for r in caplog.records
        if "skill projection reconcile failed" in r.getMessage()
    ]
