"""PerDomainRuntimeProjection Skill-half reconcile failure classification tests.

Two layers are exercised, and the difference matters for reading these cases:

1. Production routing of a recoverable downstream failure.
   ``SkillsPoolRuntime.publish_mappings``/``verify_mappings`` (and ``probe``)
   do NOT propagate an adapter ``DeviceAdapterHTTPStatusError``/timeout: each
   catches it internally, logs and returns a PENDING publish/verify result, so
   ``SkillRuntimeDelivery._apply_pool_mappings`` takes the normal
   ``_mapping_result`` path and ``deliver`` returns a PENDING result without
   raising — the next batch retries the same pending mappings. That is the
   real production recovery contract for one poorly converged batch, and it
   never reaches the per-batch error counters. ``_SwallowingPublishPoolRuntime``
   mirrors that swallow and the
   ``test_recoverable_adapter_5xx_swallowed_by_publish_converges_pending`` case
   proves it converges as PENDING with no WARNING downgrade and no ERROR — i.e.
   the recoverable failure does NOT storm.

2. The reconcile wrapper's defensive classifier.
   ``_apply_pool_mappings`` still wraps its whole body in
   ``raise SkillSetRuntimeReconcileError(cause_type=type(exc)) from exc``, so
   the moment an exception actually escapes one of those runtime calls (a
   future adapter that stops swallowing, a contract/respose builder raising,
   or any other unexpected exception), the projection must classify the
   carried cause — never trusting the wrapper type, because the boundary wraps
   whatever the underlying call raised. The ``_RaisingPoolRuntime`` cases drive
   that wrap for real: ``apply_mappings`` routes ``deliver`` into
   ``_apply_pool_mappings`` and ``publish_mappings`` raises the failure under
   test, so the wrap, the carried cause and the projection's classification all
   run for real — no ``deliver`` stubbing. Only the single unchained-wrap
   counterexample stubs, to prove the projection stays fail-closed against a
   wrap that carries no cause at all.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agentclaw.community.core.devices.services.device_context import (
    DeviceConnectionUnavailableError,
    DeviceNotBoundError,
    DeviceOfflineError,
)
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
from agentclaw.community.core.skill_center.services.runtime_projections.skill_runtime_delivery import (
    SkillRuntimeDelivery,
    is_recoverable_reconcile_failure,
)
from agentclaw.community.core.skills_pool.models import (
    MappingProjectionStatus,
    MappingPublishResult,
    MappingVerificationResult,
    PoolSkillMapping,
)
from agentclaw.community.core.skills_pool.ports import (
    LegacyMappingApplyRequired,
)
from agentclaw.community.core.skills_pool.types import (
    BotSkillLayoutState,
    SkillLayout,
    SkillLayoutPhase,
)
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterHTTPStatusError,
    DeviceAdapterTimeoutError,
)

_BOT_ID = "default"
_OWNER_ID = "owner-1"
_MAPPING = PoolSkillMapping(
    corpus="pool",
    relative_path="skills/demo",
    link_name="demo",
)


class _RaisingPoolRuntime:
    """Pool runtime holder routing the legacy mapping path to one failure.

    ``apply_mappings`` demands the legacy route the same way a pre-V3 adapter
    does, so ``deliver`` really enters ``_apply_pool_mappings`` and the test
    failure is raised where production failures are raised: below the mapping
    wrapper, wrapped with its real cause chained. This exercises the
    reconcile wrap's *defensive* classifier: the wrap fires only when an
    exception actually escapes ``publish_mappings``/``verify_mappings``. The
    production ``SkillsPoolRuntime`` swallows those adapter errors itself (see
    ``_SwallowingPublishPoolRuntime``), so the wrap fires here deliberately —
    the production routing of a recoverable 5xx is covered by the swallow test
    instead, and these cases characterize how the wrap classifies the carried
    cause once an exception does reach it.
    """

    def __init__(self, publish_error: BaseException) -> None:
        self._publish_error = publish_error
        self.publish_calls = 0

    async def apply_mappings(self, **_kwargs):
        raise LegacyMappingApplyRequired()

    async def publish_mappings(self, **_kwargs):
        self.publish_calls += 1
        raise self._publish_error

    async def verify_mappings(self, **_kwargs):  # pragma: no cover - unreachable
        raise AssertionError("verify_mappings must not run when publish raises")

    async def probe(self, **_kwargs):  # pragma: no cover - not on this route
        raise AssertionError("probe must not run for non-center mappings")


class _SwallowingPublishPoolRuntime:
    """Pool runtime that mirrors what production ``SkillsPoolRuntime`` does on
    a downstream adapter 5xx at the publish endpoint.

    ``publish_mappings`` catches the adapter HTTP error itself and returns the
    same PENDING, "runtime mapping publish unavailable" result the real runtime
    returns, instead of propagating — exactly the swallow at
    ``runtime.py``'s ``except DeviceAdapterHTTPStatusError``/``except Exception``
    inside ``publish_mappings``. ``verify_mappings`` mirrors the matching
    swallow. So ``deliver`` returns a PENDING result through the normal
    ``_mapping_result`` path with no exception, which is the production recovery
    contract for a single poorly converged batch. The carried ``publish_error``
    is the failure the publish endpoint would have raised; it is swallowed here
    rather than propagated, recording which failure was swallowed.
    """

    def __init__(self, publish_error: BaseException) -> None:
        self._publish_error = publish_error
        self.publish_calls = 0
        self.verify_calls = 0

    async def apply_mappings(self, **_kwargs):
        raise LegacyMappingApplyRequired()

    async def publish_mappings(self, **_kwargs):
        self.publish_calls += 1
        return self._unavailable_publish_result()

    async def verify_mappings(self, **_kwargs):
        self.verify_calls += 1
        return MappingVerificationResult(
            valid=False,
            status=MappingProjectionStatus.PENDING,
            evidence={"reason": "runtime_mapping_verify_unavailable"},
        )

    async def probe(self, **_kwargs):  # pragma: no cover - not on this route
        raise AssertionError("probe must not run for non-center mappings")

    @staticmethod
    def _unavailable_publish_result() -> MappingPublishResult:
        return MappingPublishResult(
            published=False,
            status=MappingProjectionStatus.PENDING,
            evidence={"reason": "runtime_mapping_publish_unavailable"},
        )


class _PoolLayouts:
    """Layout repo answering POOL_ACTIVE so the mapping route owns delivery."""

    def __init__(self) -> None:
        self.seen_scopes = []

    def get(self, scope):
        self.seen_scopes.append(scope)
        return BotSkillLayoutState(
            scope=scope,
            active_layout=SkillLayout.POOL,
            target_layout=None,
            phase=SkillLayoutPhase.POOL_ACTIVE,
            migration_generation=None,
            persisted=True,
        )


def _delivery_with_publish_error(
    publish_error: BaseException,
) -> tuple[SkillRuntimeDelivery, _RaisingPoolRuntime]:
    pool_runtime = _RaisingPoolRuntime(publish_error)
    delivery = SkillRuntimeDelivery(
        pool_runtime=pool_runtime,
        pool_layouts=_PoolLayouts(),
        device_contexts=Mock(
            resolve_for_bot=Mock(return_value=SimpleNamespace(bot_type="server"))
        ),
        center_content=Mock(),
    )
    return delivery, pool_runtime


def _delivery_with_swallowing_publish(
    publish_error: BaseException,
) -> tuple[SkillRuntimeDelivery, _SwallowingPublishPoolRuntime]:
    pool_runtime = _SwallowingPublishPoolRuntime(publish_error)
    delivery = SkillRuntimeDelivery(
        pool_runtime=pool_runtime,
        pool_layouts=_PoolLayouts(),
        device_contexts=Mock(
            resolve_for_bot=Mock(return_value=SimpleNamespace(bot_type="server"))
        ),
        center_content=Mock(),
    )
    return delivery, pool_runtime


def _skill_only_plan() -> SimpleNamespace:
    return SimpleNamespace(
        bot_id=_BOT_ID,
        owner_id=_OWNER_ID,
        bot={"env": "pre", "entity_id": _OWNER_ID, "active_engine": "openclaw"},
        engine="openclaw",
        projection=SimpleNamespace(skill_mappings=(_MAPPING,)),
    )


def _skill_scope() -> ProjectionScope:
    return ProjectionScope(skills=True, mcp=False)


def _wrapped_cause(cause: BaseException) -> SkillSetRuntimeReconcileError:
    """Mirror the boundary's ``raise ... from exc`` without a raise statement."""
    try:
        raise cause
    except BaseException as exc:
        try:
            raise SkillSetRuntimeReconcileError(cause_type=type(exc)) from exc
        except SkillSetRuntimeReconcileError as wrapped:
            return wrapped


def _assert_pending_convergence(result) -> None:
    """The result contract the next batch retries against, unchanged either way."""
    assert result.status is RuntimeProjectionStatus.PENDING
    assert result.delivery_uncertain is True
    assert result.issues[0].code == "SKILL_RUNTIME_UNAVAILABLE"


@pytest.mark.asyncio
async def test_recoverable_adapter_5xx_swallowed_by_publish_converges_pending(
    caplog,
):
    """Production routing of a recoverable downstream 5xx: the real
    ``SkillsPoolRuntime`` catches an adapter ``DeviceAdapterHTTPStatusError``
    *inside* ``publish_mappings`` and returns a PENDING publish result, so
    ``deliver`` returns a PENDING result through the normal ``_mapping_result``
    path — the failure never reaches the reconcile wrapper, never produces the
    "reconcile failed, will converge" WARNING downgrade, and never produces an
    ERROR. The next batch retries the same pending mappings; one poorly
    converged batch stays out of the error counters. ``_SwallowingPublishPoolRuntime``
    mirrors that swallow, so this case documents where a recoverable 5xx
    actually goes in production — the reconcile WARNING downgrade tested below
    guards a different, rarer case, where an exception escapes the runtime's
    own swallow boundaries and reaches the wrap."""
    delivery, pool_runtime = _delivery_with_swallowing_publish(
        DeviceAdapterHTTPStatusError(503, "baasUnavailable")
    )
    projection = PerDomainRuntimeProjection(skill_delivery=delivery)

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=_skill_only_plan(),
            scope=_skill_scope(),
            service_factory=Mock(),
        )

    # publish swallowed the 5xx and verify still ran against the pending publish.
    assert pool_runtime.publish_calls == 1
    assert pool_runtime.verify_calls == 1
    # Normal-path pending convergence, not the reconcile wrapper's result.
    assert result.status is RuntimeProjectionStatus.PENDING
    # No ERROR storm: a swallowed 5xx is ordinary pending convergence.
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
    # No reconcile-downgrade WARNING: the failure never reached the wrap, so the
    # classifier branch was not even entered.
    assert not [
        record
        for record in caplog.records
        if "[PerDomainRuntimeProjection]" in record.getMessage()
        and "reconcile failed" in record.getMessage()
    ]


@pytest.mark.asyncio
async def test_transient_publish_5xx_degrades_to_warning(caplog):
    """A transport HTTP 5xx raised below the real mapping wrapper is a
    classified recoverable reconcile failure: one WARNING naming the cause
    class, no ERROR record, and the same pending convergence result."""
    delivery, pool_runtime = _delivery_with_publish_error(
        DeviceAdapterHTTPStatusError(503, "baasUnavailable")
    )
    projection = PerDomainRuntimeProjection(skill_delivery=delivery)

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=_skill_only_plan(),
            scope=_skill_scope(),
            service_factory=Mock(),
        )

    assert pool_runtime.publish_calls == 1
    _assert_pending_convergence(result)
    warnings = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "[PerDomainRuntimeProjection]" in record.getMessage()
        and "reconcile failed, will converge at the next batch" in record.getMessage()
    ]
    assert len(warnings) == 1
    assert "bot_id=default" in warnings[0].getMessage()
    assert "engine=openclaw" in warnings[0].getMessage()
    assert "cause=DeviceAdapterHTTPStatusError" in warnings[0].getMessage()
    # No fleet-wide ERROR storm and no swallowed traceback for a transient.
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert not [record for record in caplog.records if record.exc_info is not None]


@pytest.mark.asyncio
async def test_transport_deadline_degrades_to_warning(caplog):
    """An adapter request deadline raised below the real mapping wrapper is
    also in the classified recoverable set: WARNING downgrade, no traceback."""
    delivery, pool_runtime = _delivery_with_publish_error(
        DeviceAdapterTimeoutError("publish deadline exceeded")
    )
    projection = PerDomainRuntimeProjection(skill_delivery=delivery)

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=_skill_only_plan(),
            scope=_skill_scope(),
            service_factory=Mock(),
        )

    assert pool_runtime.publish_calls == 1
    _assert_pending_convergence(result)
    warnings = [
        record
        for record in caplog.records
        if "reconcile failed, will converge at the next batch" in record.getMessage()
    ]
    assert len(warnings) == 1
    assert "cause=DeviceAdapterTimeoutError" in warnings[0].getMessage()
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert not [record for record in caplog.records if record.exc_info is not None]


@pytest.mark.asyncio
async def test_programming_error_in_publish_keeps_error_with_traceback(caplog):
    """Fail-closed counterexample through the real mapping wrapper: a
    programming error (``TypeError``) wrapped by the reconcile boundary is
    NOT a transient failure, so it keeps the ERROR line plus the full
    chained traceback — the WARNING downgrade must not swallow it."""
    delivery, pool_runtime = _delivery_with_publish_error(
        TypeError("'NoneType' object is not iterable")
    )
    projection = PerDomainRuntimeProjection(skill_delivery=delivery)

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=_skill_only_plan(),
            scope=_skill_scope(),
            service_factory=Mock(),
        )

    assert pool_runtime.publish_calls == 1
    # Result semantics are preserved: unavailable projection, uncertain
    # delivery — exactly like the WARNING-downgraded transient.
    _assert_pending_convergence(result)
    errors = [
        record
        for record in caplog.records
        if record.levelno == logging.ERROR
        and "[PerDomainRuntimeProjection]" in record.getMessage()
        and "reconcile failed with an unexpected cause" in record.getMessage()
    ]
    assert len(errors) == 1, [record.getMessage() for record in caplog.records]
    # The full chained traceback is preserved for an unexpected wrapped cause.
    assert errors[0].exc_info is not None
    assert "bot_id=default" in errors[0].getMessage()
    assert "engine=openclaw" in errors[0].getMessage()
    assert "cause=TypeError" in errors[0].getMessage()
    # The WARNING classification must not have been applied.
    assert not [
        record
        for record in caplog.records
        if "reconcile failed, will converge at the next batch" in record.getMessage()
    ]


@pytest.mark.asyncio
async def test_hard_rejection_4xx_keeps_error_with_traceback(caplog):
    """Negative counterexample for the HTTP-status condition: a non-transient
    adapter status (400) is a hard rejection, not a recoverable reconcile
    failure, so it keeps ERROR with its traceback."""
    delivery, pool_runtime = _delivery_with_publish_error(
        DeviceAdapterHTTPStatusError(400, "mapping payload rejected")
    )
    projection = PerDomainRuntimeProjection(skill_delivery=delivery)

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=_skill_only_plan(),
            scope=_skill_scope(),
            service_factory=Mock(),
        )

    assert pool_runtime.publish_calls == 1
    _assert_pending_convergence(result)
    errors = [
        record
        for record in caplog.records
        if record.levelno == logging.ERROR
        and "reconcile failed with an unexpected cause" in record.getMessage()
    ]
    assert len(errors) == 1
    assert "cause=DeviceAdapterHTTPStatusError" in errors[0].getMessage()
    assert errors[0].exc_info is not None
    assert not [
        record
        for record in caplog.records
        if "reconcile failed, will converge at the next batch" in record.getMessage()
    ]


@pytest.mark.asyncio
async def test_unchained_wrap_without_cause_stays_fail_closed(caplog):
    """A reconcile wrap that carries no cause at all cannot be classified, so
    the projection reports it fail-closed: ERROR with traceback and
    ``cause=unknown``, never the transient WARNING downgrade."""
    delivery = Mock()

    async def _raise_unchained_wrap(**_kwargs):
        raise SkillSetRuntimeReconcileError()

    delivery.deliver = AsyncMock(side_effect=_raise_unchained_wrap)
    projection = PerDomainRuntimeProjection(skill_delivery=delivery)

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=_skill_only_plan(),
            scope=_skill_scope(),
            service_factory=Mock(),
        )

    _assert_pending_convergence(result)
    errors = [
        record
        for record in caplog.records
        if record.levelno == logging.ERROR
        and "reconcile failed with an unexpected cause" in record.getMessage()
    ]
    assert len(errors) == 1, [record.getMessage() for record in caplog.records]
    assert "cause=unknown" in errors[0].getMessage()
    assert errors[0].exc_info is not None
    assert not [
        record
        for record in caplog.records
        if "reconcile failed, will converge at the next batch" in record.getMessage()
    ]


def test_reconcile_classification_derives_from_underlying_cause():
    """The verdict is re-derived from the carried underlying cause, never from
    the wrapper type: a cause class carried without its chained instance
    classifies recoverably only for the instance-free transient classes, and
    an adapter status class alone cannot prove a transient status, so it
    stays fail-closed. A bare wrap with no cause at all is never
    classified."""
    # Cause classes carried through the wrap without a chained instance.
    assert is_recoverable_reconcile_failure(
        SkillSetRuntimeReconcileError(cause_type=DeviceAdapterTimeoutError)
    )
    assert is_recoverable_reconcile_failure(
        SkillSetRuntimeReconcileError(cause_type=DeviceOfflineError)
    )
    assert not is_recoverable_reconcile_failure(
        SkillSetRuntimeReconcileError(cause_type=DeviceAdapterHTTPStatusError)
    )
    assert not is_recoverable_reconcile_failure(
        SkillSetRuntimeReconcileError(cause_type=TypeError)
    )
    assert not is_recoverable_reconcile_failure(SkillSetRuntimeReconcileError())

    # Wrapped causes: the verdict comes from the chained cause instance.
    for recoverable in (
        DeviceAdapterTimeoutError("deadline"),
        DeviceNotBoundError("no active binding"),
        DeviceOfflineError("device offline"),
        DeviceConnectionUnavailableError("connection unavailable"),
        DeviceAdapterHTTPStatusError(500, "internal error"),
        DeviceAdapterHTTPStatusError(429, "too many requests"),
    ):
        assert is_recoverable_reconcile_failure(_wrapped_cause(recoverable)), (
            recoverable
        )

    for unexpected in (
        TypeError("bad operand"),
        ValueError("programming error, not a route classification"),
        AttributeError("no such attribute"),
        DeviceAdapterHTTPStatusError(404, "route missing"),
        DeviceAdapterHTTPStatusError(400, "mapping payload rejected"),
        RuntimeError("unclassified"),
    ):
        assert not is_recoverable_reconcile_failure(_wrapped_cause(unexpected)), (
            unexpected
        )
