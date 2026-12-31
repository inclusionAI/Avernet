"""PerDomainRuntimeProjection Skill-half reconcile failure classification tests.

Two layers are exercised, and the difference matters for reading these cases:

1. Production routing of a recoverable downstream failure.
   ``SkillsPoolRuntime.publish_mappings``/``verify_mappings`` (and ``probe``)
   do NOT propagate an adapter ``DeviceAdapterHTTPStatusError``/timeout: each
   catches it internally and returns a PENDING publish/verify result (its own
   runtime-level diagnostic, separate from any ``[PerDomainRuntimeProjection]``
   log), so ``SkillRuntimeDelivery._apply_pool_mappings`` takes the normal
   ``_mapping_result`` path and ``deliver`` returns a PENDING result without
   raising — the next batch retries the same pending mappings. That is the
   real production recovery contract for one poorly converged batch, and it
   never reaches the per-domain error counters. The
   ``test_recoverable_adapter_5xx_through_real_runtime_converges_pending``
   case drives the REAL ``OpenClawSkillsPoolRuntime`` (publish/verify via the
   production skills-pool runtime) and proves it converges as PENDING with no
   ``[PerDomainRuntimeProjection]``-scoped WARNING downgrade and no
   ``[PerDomainRuntimeProjection]``-scoped ERROR — i.e. the recoverable failure
   does NOT reach the projection's reconcile handler at all in production.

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
    ConnInfoBuildError,
    DeviceConnectionUnavailableError,
    DeviceNotBoundError,
    DeviceOfflineError,
    UnknownProviderError,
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
    is_recoverable_runtime_transport_failure,
    summarize_recoverable_cause,
)
from agentclaw.community.core.skills_pool.models import (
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
from agentclaw.community.core.skills_pool.runtime import (
    OpenClawSkillsPoolRuntime,
)
from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasServiceError,
    BaasTransientServiceError,
)
from agentclaw.community.core.devices.services.conn_info_builders.baas_builder import (
    BaasConnInfoBuilder,
)
from agentclaw.community.core.devices.services.device_context_resolver import (
    DeviceContextResolver,
)
from agentclaw.community.core.devices.repository.record import (
    DeviceBindingRecord,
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
    ``_RealPublishPoolRuntime`` and the real-runtime case below), so the wrap
    fires here deliberately — the production routing of a recoverable 5xx is
    covered by that real-runtime case instead, and these cases characterize how
    the wrap classifies the carried cause once an exception does reach it.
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


class _RoutingResolver:
    """Minimal device-context resolver for the real skills-pool runtime.

    The runtime's ``_invoke`` resolves a device context before each transport
    call; pool mappings need no probe, so the binding identity is irrelevant
    and a stable namespace is all the transport needs.
    """

    def resolve_for_bot(self, bot_id: str, user_id: str):
        return SimpleNamespace(conn_info={"binding": 1, "provider": "local"})


class _RecoverableFailureTransport:
    """Adapter transport that raises the recoverable adapter error under test
    on the publish and verify endpoints, so the production
    ``SkillsPoolRuntime`` publish/verify swallow boundaries run for real —
    not a test double that silently returns PENDING."""

    def __init__(self, failure: BaseException) -> None:
        self._failure = failure
        self.paths: list[str] = []

    async def invoke(self, conn_info, method, path, *, body, timeout):
        self.paths.append(path)
        if path.endswith("/publish") or path.endswith("/verify"):
            raise self._failure
        raise AssertionError(f"unexpected transport path: {path}")


class _RealPublishPoolRuntime:
    """Pool runtime holder that drives the REAL skills-pool runtime path.

    ``apply_mappings`` raises ``LegacyMappingApplyRequired`` — the same routing
    affordance a pre-V3 adapter uses to send ``deliver`` into
    ``_apply_pool_mappings`` (a contract routing rule, not a swallow fault) —
    while ``publish_mappings``/``verify_mappings``/``probe`` delegate to a real
    ``OpenClawSkillsPoolRuntime`` whose adapter transport raises the
    recoverable failure under test. This proves the production routing of a
    recoverable adapter 5xx end-to-end against real runtime code: the real
    runtime swallows it inside its own ``publish_mappings``/``verify_mappings``
    boundaries and returns the PENDING result, the boundary never wraps it,
    and the projection converges as PENDING with no
    ``[PerDomainRuntimeProjection]``-scoped log at all — so the reconcile
    downgrade branch is reached only by an escape the real runtime's swallow
    boundaries do not produce.
    """

    def __init__(self, failure: BaseException) -> None:
        self.transport = _RecoverableFailureTransport(failure)
        self._runtime = OpenClawSkillsPoolRuntime(
            resolver=_RoutingResolver(),
            adapter_transport=self.transport,
            probe_service=Mock(),
        )

    async def apply_mappings(self, **_kwargs):
        raise LegacyMappingApplyRequired()

    async def publish_mappings(self, **kwargs):
        return await self._runtime.publish_mappings(**kwargs)

    async def verify_mappings(self, **kwargs):
        return await self._runtime.verify_mappings(**kwargs)

    async def probe(self, **kwargs):  # pragma: no cover - pool mappings
        return await self._runtime.probe(**kwargs)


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


def _delivery_with_real_runtime_publish(
    failure: BaseException,
) -> tuple[SkillRuntimeDelivery, _RealPublishPoolRuntime]:
    pool_runtime = _RealPublishPoolRuntime(failure)
    delivery = SkillRuntimeDelivery(
        pool_runtime=pool_runtime,
        pool_layouts=_PoolLayouts(),
        device_contexts=Mock(
            resolve_for_bot=Mock(return_value=SimpleNamespace(bot_type="server"))
        ),
        center_content=Mock(),
    )
    return delivery, pool_runtime


class _LegacyOnlyLayouts:
    """Layout repo answering LEGACY_ACTIVE so the mapping route does NOT own
    delivery.

    The inverse of ``_PoolLayouts``: a non-pool layout makes
    ``runtime_uses_pool_paths`` answer ``False`` (``pool_owns_runtime=False``),
    so with pool-only mappings and nothing retired the delivery boundary
    routes through ``_apply_legacy_device_sync`` instead of
    ``_apply_pool_mappings`` — a delivery route that does NOT wrap its
    service call in ``SkillSetRuntimeReconcileError``, so an exception that
    escapes ``service.project_skills`` reaches the projection's outer
    catch-all UNWRAPPED. The production ``SkillSetService.project_skills``
    swallows a recoverable transport failure and returns ``False`` (converges
    as pending without raising), so this route does NOT actually reach the
    catch-all for a recoverable transport failure in production; paired with
    a deliberately raising service it exercises the catch-all's
    defensive-guard CONTRACT for an unwrapped recoverable transport escape
    through the real legacy routing — the path the stubbed
    ``_projection_with_deliver_error`` cases below characterize in isolation.
    """

    def __init__(self) -> None:
        self.seen_scopes = []

    def get(self, scope):
        self.seen_scopes.append(scope)
        return BotSkillLayoutState(
            scope=scope,
            active_layout=SkillLayout.LEGACY,
            target_layout=None,
            phase=SkillLayoutPhase.LEGACY_ACTIVE,
            migration_generation=None,
            persisted=True,
        )


class _RaisingLegacyDeviceSyncFactory:
    """``RuntimeServiceFactoryBoundary`` whose legacy ``project_skills`` raises.

    The legacy device-sync route that ``_apply_legacy_device_sync`` drives does
    not wrap its service call in ``SkillSetRuntimeReconcileError``: a transport
    failure raised by the device-sync service escapes ``deliver`` UNWRAPPED, so
    the projection's outer catch-all — not the reconcile-wrap branch — is the
    classifier that runs. ``create`` returns a service whose
    ``project_skills`` raises the recoverable adapter failure under test, so
    the catch-all classifier runs end-to-end through the real delivery
    boundary rather than a ``deliver`` stub. This raising service is a
    non-production shape: the production ``SkillSetService.project_skills``
    swallows a recoverable transport failure and returns ``False``, so the
    catch-all downgrade is exercised here as a defensive-guard CONTRACT, not as
    evidence of production reachability on the legacy route.
    """

    def __init__(self, failure: BaseException) -> None:
        self._failure = failure

    def create(self, **_kwargs):
        async def _project_skills_raises(**_inner):
            raise self._failure

        service = Mock()
        service.project_skills = AsyncMock(side_effect=_project_skills_raises)
        return service


class _LegacyRoutingPoolRuntime:
    """Pool runtime that routes the delivery boundary to the legacy device-sync
    route ONLY.

    ``apply_mappings`` raises the same ``LegacyMappingApplyRequired`` routing
    affordance a pre-V3 adapter uses, so ``deliver`` enters
    ``_apply_legacy_device_sync`` (the route that does not wrap its service
    call in ``SkillSetRuntimeReconcileError``). The legacy route never calls
    ``publish_mappings``/``verify_mappings``/``probe``, so this holder carries
    no failure: the recoverable failure under test is raised by the legacy
    device-sync service via ``service_factory`` below, not by this runtime.
    """

    async def apply_mappings(self, **_kwargs):
        raise LegacyMappingApplyRequired()

    async def publish_mappings(self, **_kwargs):  # pragma: no cover - legacy route
        raise AssertionError("publish_mappings must not run on the legacy route")

    async def verify_mappings(self, **_kwargs):  # pragma: no cover - legacy route
        raise AssertionError("verify_mappings must not run on the legacy route")

    async def probe(self, **_kwargs):  # pragma: no cover - legacy route
        raise AssertionError("probe must not run on the legacy route")


def _delivery_with_legacy_device_sync_raising() -> SkillRuntimeDelivery:
    # The legacy route's recoverable failure comes from the device-sync
    # service (passed through ``service_factory`` to ``apply`` below), not
    # from the pool runtime, so this holder only routes the delivery boundary
    # to ``_apply_legacy_device_sync`` — it carries no failure of its own.
    return SkillRuntimeDelivery(
        pool_runtime=_LegacyRoutingPoolRuntime(),
        pool_layouts=_LegacyOnlyLayouts(),
        device_contexts=Mock(
            resolve_for_bot=Mock(return_value=SimpleNamespace(bot_type="server"))
        ),
        center_content=Mock(),
    )


def _skill_only_plan() -> SimpleNamespace:
    return SimpleNamespace(
        bot_id=_BOT_ID,
        owner_id=_OWNER_ID,
        bot={"env": "pre", "entity_id": _OWNER_ID, "active_engine": "openclaw"},
        engine="openclaw",
        projection=SimpleNamespace(skill_mappings=(_MAPPING,), skill_assets=()),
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


def _chained_cause(
    wrapper: type[BaseException], cause: BaseException
) -> BaseException:
    """Build ``wrapper`` chained from ``cause`` like ``raise wrapper from cause``.

    Mirrors the conn-info builders' ``raise ConnInfoBuildError(...) from e``
    without a raise statement in the test body, so the chained ``__cause__``
    survives the ``Mock(side_effect=...)`` delivery that re-raises the same
    instance.
    """
    try:
        raise cause
    except BaseException as exc:
        try:
            raise wrapper(f"{wrapper.__name__}: get_info failed: {exc}") from exc
        except BaseException as wrapped:
            return wrapped


def _assert_pending_convergence(result) -> None:
    """The result contract the next batch retries against, unchanged either way."""
    assert result.status is RuntimeProjectionStatus.PENDING
    assert result.delivery_uncertain is True
    assert result.issues[0].code == "SKILL_RUNTIME_UNAVAILABLE"


@pytest.mark.asyncio
async def test_recoverable_adapter_5xx_through_real_runtime_converges_pending(
    caplog,
):
    """Production routing of a recoverable downstream 5xx proved against the
    REAL skills-pool runtime. A real ``OpenClawSkillsPoolRuntime`` is wired
    through the ``deliver``→``_apply_pool_mappings`` path (``apply_mappings``
    raises the legacy routing affordance; ``publish_mappings``/
    ``verify_mappings`` are the real runtime calls) and its adapter transport
    raises a recoverable ``DeviceAdapterHTTPStatusError(503)``. The real
    runtime swallows the 5xx inside its own publish/verify boundaries and
    returns the PENDING publish/verify result the production recovery contract
    returns, so the boundary never wraps it and the projection converges as
    PENDING — and neither the projection's recoverable-cause WARNING downgrade
    nor its catch-all ERROR fires under the ``[PerDomainRuntimeProjection]``
    scope. That proves where a recoverable 5xx actually goes in production:
    it does NOT reach the per-domain reconcile handler at all, so the
    downgrade branch is a defensive guard for an escape the real runtime's
    swallow boundaries do not produce (e.g. a future adapter that stops
    swallowing, or a contract builder raising), not the per-batch storm
    reducer the original fix aimed at. The runtime's own diagnostic for the
    same failure lives under its separate ``[skills_pool.runtime]`` scope,
    not the ``[PerDomainRuntimeProjection]`` signature of the original storm.
    """
    delivery, pool_runtime = _delivery_with_real_runtime_publish(
        DeviceAdapterHTTPStatusError(503, "baasUnavailable")
    )
    projection = PerDomainRuntimeProjection(skill_delivery=delivery)

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=_skill_only_plan(),
            scope=_skill_scope(),
            service_factory=Mock(),
        )

    # The real runtime attempted both publish and verify on the adapter
    # transport and swallowed the 5xx at each boundary; the boundary took the
    # normal mapping-result path, not the reconcile wrap.
    assert "/api/skills/layout/mappings/publish" in pool_runtime.transport.paths
    assert "/api/skills/layout/mappings/verify" in pool_runtime.transport.paths
    # Normal-path pending convergence, not the reconcile wrapper's result.
    assert result.status is RuntimeProjectionStatus.PENDING
    # Projection-scope records: the recoverable 5xx never reached the
    # per-domain reconcile handler, so neither the recoverable-cause WARNING
    # downgrade nor the catch-all ERROR fires under the storm's scope.
    per_domain_records = [
        record
        for record in caplog.records
        if "[PerDomainRuntimeProjection]" in record.getMessage()
    ]
    assert not [
        record for record in per_domain_records if record.levelno >= logging.ERROR
    ]
    assert not [
        record
        for record in per_domain_records
        if "reconcile failed" in record.getMessage()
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
    # The historical log-signature prefix is preserved at the
    # corrected (WARNING) level, so the alert grouping keyed on it keeps
    # matching the recoverable failure rather than splitting on a new string.
    assert "skill projection unavailable" in warnings[0].getMessage()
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
    chained traceback — the WARNING downgrade must not swallow it, and the
    ERROR message keeps the byte-for-byte storm signature so the alert
    family the error-counter dashboard aggregates on stays unified across
    both fail-closed ERROR branches."""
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
    ]
    assert len(errors) == 1, [record.getMessage() for record in caplog.records]
    # The historical catch-all storm signature is preserved byte-for-byte
    # for an unexpected wrapped cause: exactly the message the observed
    # storm aggregated on, so the alert grouping keyed on it stays unified
    # across the wrapped branch and the outer catch-all branch below.
    assert errors[0].getMessage() == (
        "[PerDomainRuntimeProjection] skill projection unavailable "
        "bot_id=default engine=openclaw"
    )
    # The full chained traceback is preserved for an unexpected wrapped
    # cause; the underlying cause type rides on ``__cause__`` (logged by
    # ``logger.exception``), not the message line, so the storm signature
    # is not split by a cause= suffix.
    assert errors[0].exc_info is not None
    assert isinstance(errors[0].exc_info[1].__cause__, TypeError)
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
    failure, so it keeps ERROR with its traceback and the byte-for-byte storm
    signature."""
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
        and "[PerDomainRuntimeProjection]" in record.getMessage()
    ]
    assert len(errors) == 1, [record.getMessage() for record in caplog.records]
    assert errors[0].getMessage() == (
        "[PerDomainRuntimeProjection] skill projection unavailable "
        "bot_id=default engine=openclaw"
    )
    assert errors[0].exc_info is not None
    assert isinstance(
        errors[0].exc_info[1].__cause__, DeviceAdapterHTTPStatusError
    )
    assert errors[0].exc_info[1].__cause__.status_code == 400
    assert not [
        record
        for record in caplog.records
        if "reconcile failed, will converge at the next batch" in record.getMessage()
    ]


@pytest.mark.asyncio
async def test_unchained_wrap_without_cause_stays_fail_closed(caplog):
    """A reconcile wrap that carries no cause at all cannot be classified, so
    the projection reports it fail-closed: ERROR with the byte-for-byte storm
    signature and a traceback carrying the bare wrap (no ``__cause__``),
    never the transient WARNING downgrade."""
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
        and "[PerDomainRuntimeProjection]" in record.getMessage()
    ]
    assert len(errors) == 1, [record.getMessage() for record in caplog.records]
    assert errors[0].getMessage() == (
        "[PerDomainRuntimeProjection] skill projection unavailable "
        "bot_id=default engine=openclaw"
    )
    # The bare wrap with no chained cause stays fail-closed at ERROR; the
    # storm-signature message carries no cause= suffix, and the traceback
    # shows the uncaused ``SkillSetRuntimeReconcileError`` itself.
    assert errors[0].exc_info is not None
    assert isinstance(errors[0].exc_info[1], SkillSetRuntimeReconcileError)
    assert errors[0].exc_info[1].__cause__ is None
    assert not [
        record
        for record in caplog.records
        if "reconcile failed, will converge at the next batch" in record.getMessage()
    ]


def _projection_with_deliver_error(raw_error: BaseException) -> PerDomainRuntimeProjection:
    """Drive the projection's outer catch-all with an UNWRAPPED exception.

    The exception escapes ``deliver`` directly (no ``SkillSetRuntimeReconcileError``
    wrap, no device-resolution type), so ``apply``'s catch-all ``except`` is the
    handler that runs — the path that produces the historical ``skill
    projection unavailable bot_id=... engine=...`` storm signature. The
    wrap-driven and real-runtime cases above cover the wrapped and swallowed
    paths; these cases characterize how the catch-all itself classifies the
    exception that reaches it directly.
    """

    async def _raise_raw(**_kwargs):
        raise raw_error

    delivery = Mock()
    delivery.deliver = AsyncMock(side_effect=_raise_raw)
    return PerDomainRuntimeProjection(skill_delivery=delivery)


@pytest.mark.asyncio
async def test_unwrapped_recoverable_transport_5xx_degrades_to_warning(caplog):
    """A recoverable adapter 5xx that escapes the delivery boundary UNWRAPPED
    (a route that does not swallow its transport call) reaches the catch-all,
    where the raw exception is classified the same way as a wrapped cause:
    one WARNING naming the cause class, no ERROR record, no swallowed
    traceback, and the same pending convergence result the next batch
    retries against."""
    projection = _projection_with_deliver_error(
        DeviceAdapterHTTPStatusError(503, "baasUnavailable")
    )

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=_skill_only_plan(),
            scope=_skill_scope(),
            service_factory=Mock(),
        )

    _assert_pending_convergence(result)
    warnings = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "[PerDomainRuntimeProjection]" in record.getMessage()
        and "transient runtime failure, will converge at the next batch"
        in record.getMessage()
    ]
    assert len(warnings) == 1, [record.getMessage() for record in caplog.records]
    assert "bot_id=default" in warnings[0].getMessage()
    assert "engine=openclaw" in warnings[0].getMessage()
    assert "cause=DeviceAdapterHTTPStatusError" in warnings[0].getMessage()
    assert "skill projection unavailable" in warnings[0].getMessage()
    # The recoverable failure leaves the ERROR stream: no storm and no
    # swallowed traceback for a transient.
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert not [record for record in caplog.records if record.exc_info is not None]


@pytest.mark.asyncio
async def test_unwrapped_adapter_timeout_degrades_to_warning(caplog):
    """An adapter request deadline raised UNWRAPPED at the catch-all is in
    the same classified recoverable transport set: WARNING downgrade, no
    traceback, pending convergence."""
    projection = _projection_with_deliver_error(
        DeviceAdapterTimeoutError("publish deadline exceeded")
    )

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=_skill_only_plan(),
            scope=_skill_scope(),
            service_factory=Mock(),
        )

    _assert_pending_convergence(result)
    warnings = [
        record
        for record in caplog.records
        if "transient runtime failure, will converge at the next batch"
        in record.getMessage()
    ]
    assert len(warnings) == 1
    assert "cause=DeviceAdapterTimeoutError" in warnings[0].getMessage()
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert not [record for record in caplog.records if record.exc_info is not None]


@pytest.mark.asyncio
async def test_unwrapped_hard_rejection_4xx_keeps_error_storm_signature(caplog):
    """Negative counterexample through the catch-all: a non-transient adapter
    status (400) raised UNWRAPPED is a hard rejection, so it keeps the
    fail-closed ERROR storm signature and the full traceback — it is never
    silently downgraded."""
    projection = _projection_with_deliver_error(
        DeviceAdapterHTTPStatusError(400, "mapping payload rejected")
    )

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
        and "[PerDomainRuntimeProjection]" in record.getMessage()
    ]
    assert len(errors) == 1, [record.getMessage() for record in caplog.records]
    # The historical catch-all storm signature is preserved byte-for-byte
    # for an unexpected cause: no appended cause= suffix here, so the alert
    # grouping keyed on the exact message keeps matching a hard rejection.
    assert errors[0].getMessage() == (
        "[PerDomainRuntimeProjection] skill projection unavailable "
        "bot_id=default engine=openclaw"
    )
    assert errors[0].exc_info is not None
    assert not [
        record
        for record in caplog.records
        if "transient runtime failure, will converge at the next batch"
        in record.getMessage()
    ]


@pytest.mark.asyncio
async def test_unwrapped_programming_error_keeps_error_storm_signature(caplog):
    """A programming error (``TypeError``) escaping the delivery boundary
    UNWRAPPED is NOT a transient failure: the catch-all stays fail-closed at
    ERROR with the exact historical ``skill projection unavailable
    bot_id=default engine=openclaw`` storm signature and the full chained
    traceback — the same fail-closed outcome the baseline catch-all produced
    — so the PR never masks a programming fault behind the recoverable
    downgrade, and the alert grouping keyed on the storm message still
    matches an unexpected fault exactly."""
    projection = _projection_with_deliver_error(
        TypeError("'NoneType' object is not iterable")
    )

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
        and "[PerDomainRuntimeProjection]" in record.getMessage()
    ]
    assert len(errors) == 1, [record.getMessage() for record in caplog.records]
    # The historical catch-all storm signature is preserved byte-for-byte
    # for a programming error: exactly the message the observed storm
    # aggregated on.
    assert errors[0].getMessage() == (
        "[PerDomainRuntimeProjection] skill projection unavailable "
        "bot_id=default engine=openclaw"
    )
    assert errors[0].exc_info is not None
    # The recoverable WARNING downgrade must not have been applied.
    assert not [
        record
        for record in caplog.records
        if "transient runtime failure, will converge at the next batch"
        in record.getMessage()
    ]


@pytest.mark.asyncio
async def test_unwrapped_programming_error_through_real_boundary_keeps_error_storm_signature(
    caplog,
):
    """Real-boundary counterpart to the stubbed catch-all programming-error
    case: a programming error raised by the REAL delivery boundary — not a
    ``deliver`` stub — reaches the projection's outer catch-all and stays
    fail-closed at ERROR with the byte-for-byte storm signature and the full
    chained traceback, exactly as the stubbed characterization proves in
    isolation.

    ``SkillRuntimeDelivery._center_content_request`` raises ``ValueError`` for
    a center mapping that lacks the structured identity the Center contract
    requires, and that raise site sits ABOVE ``deliver``'s
    ``_apply_pool_mappings`` broad ``except Exception`` wrap — the content
    request is built before the runtime call is made — so the ``ValueError``
    escapes ``deliver`` UNWRAPPED the way the stubbed catch-all case
    characterizes, but driven end-to-end through the real boundary here: a
    POOL_ACTIVE layout that routes delivery through the mapping path, a
    desktop bot that makes the content-request builder actually run, and a
    center mapping carrying a null identity. This is the ``ValueError``
    bypassing the broad ``except Exception`` path the review asked to cover
    through the actual boundary rather than only by stubbing ``deliver``.
    ``is_recoverable_runtime_transport_failure`` answers ``False`` for a
    ``ValueError`` (a programming error is not a classified transient transport
    failure), so the catch-all keeps the historical ``skill projection
    unavailable`` ERROR signature, preserves the full chained traceback so the
    fault stays diagnosable at error level, and never applies the recoverable
    WARNING downgrade. The next batch still retries against the pending
    ``delivery_uncertain`` result, unchanged from the stubbed characterization.
    """
    center_mapping = PoolSkillMapping(
        corpus="center",
        relative_path="skills/c1",
        link_name="c1",
    )
    plan = SimpleNamespace(
        bot_id=_BOT_ID,
        owner_id=_OWNER_ID,
        bot={"env": "pre", "entity_id": _OWNER_ID, "active_engine": "openclaw"},
        engine="openclaw",
        projection=SimpleNamespace(
            skill_mappings=(center_mapping,), skill_assets=()
        ),
    )
    delivery = SkillRuntimeDelivery(
        pool_runtime=Mock(),
        pool_layouts=_PoolLayouts(),
        device_contexts=Mock(
            resolve_for_bot=Mock(return_value=SimpleNamespace(bot_type="desktop"))
        ),
        center_content=Mock(),
    )
    projection = PerDomainRuntimeProjection(skill_delivery=delivery)

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=plan,
            scope=_skill_scope(),
            service_factory=Mock(),
        )

    _assert_pending_convergence(result)
    errors = [
        record
        for record in caplog.records
        if record.levelno == logging.ERROR
        and "[PerDomainRuntimeProjection]" in record.getMessage()
    ]
    assert len(errors) == 1, [record.getMessage() for record in caplog.records]
    # The historical catch-all storm signature is preserved byte-for-byte for
    # an unexpected cause raised by the real boundary: no appended cause=
    # suffix, so the alert grouping keyed on the exact message still matches.
    assert errors[0].getMessage() == (
        "[PerDomainRuntimeProjection] skill projection unavailable "
        "bot_id=default engine=openclaw"
    )
    # The real boundary raised a programming-error ValueError UNWRAPPED; the
    # catch-all preserved the full chained traceback so the fault stays
    # diagnosable at error level — never the recoverable WARNING downgrade.
    assert errors[0].exc_info is not None
    assert isinstance(errors[0].exc_info[1], ValueError)
    assert not [
        record
        for record in caplog.records
        if "transient runtime failure, will converge at the next batch"
        in record.getMessage()
    ]
    assert not [
        record
        for record in caplog.records
        if "reconcile failed, will converge at the next batch"
        in record.getMessage()
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exception",
    [
        ConnInfoBuildError("baas http-info build failed"),
        UnknownProviderError("binding table carries an unknown provider"),
    ],
    ids=["conn_info_build_error", "unknown_provider_error"],
)
async def test_unwrapped_resolver_escape_through_real_boundary_keeps_error_storm_signature(
    caplog,
    exception,
):
    """Real-boundary counterpart for the production escape surface the
    ``is_recoverable_runtime_transport_failure`` classifier keeps FAIL-CLOSED.

    ``SkillRuntimeDelivery.deliver`` calls
    ``self._device_contexts.resolve_for_bot`` BEFORE the runtime ``try``
    whose body the boundary wraps in ``SkillSetRuntimeReconcileError``, so a
    resolver failure escapes ``deliver`` UNWRAPPED the way the stubbed catch-all
    cases characterize — but driven end-to-end through the real boundary here.
    Two resolver raise sites carry a build failure the classifier must NOT
    downgrade:

    * a generic ``ConnInfoBuildError`` WITHOUT a recoverable transport cause —
      the base class of ``DeviceOfflineError``. The dedicated
      ``except DeviceOfflineError`` handler placed above the catch-all catches
      the offline SUBCLASS and converges it as pending, but a generic base-class
      build failure raised bare (a downstream info call that failed without a
      chained recoverable cause, or without any ``__cause__`` at all) is not
      that subclass and is not a proven recoverable transport failure, so it
      falls through to the catch-all and stays fail-closed at ERROR. (A
      ``ConnInfoBuildError`` chained from a recoverable adapter transport
      failure the other ``_chained_cause`` case covers reaches the recoverable
      WARNING downgrade instead — see
      ``test_unwrapped_conninfo_build_error_with_recoverable_transport_cause_degrades_to_warning``.)
    * an ``UnknownProviderError`` — a binding-table data anomaly that the
      resolver docstring says should never happen in production, and which is
      never a transient condition.

    Neither carries a classified recoverable transport failure
    (``is_recoverable_runtime_transport_failure`` answers ``False``: a bare
    ``ConnInfoBuildError`` has no chained ``__cause__`` to re-derive from, and
    an ``UnknownProviderError`` is not a ``ConnInfoBuildError`` at all), so the
    catch-all keeps the historical ``skill projection unavailable`` ERROR
    signature and preserves the full chained traceback so the fault stays
    diagnosable at error level — never the recoverable WARNING downgrade. The
    next batch still retries against the pending ``delivery_uncertain`` result.

    Together with ``test_unwrapped_programming_error_through_real_boundary_keeps_error_storm_signature``
    (the ``_center_content_request`` ``ValueError``), this drives both
    non-recoverable real raise sites that escape ``deliver`` UNWRAPPED in
    production through the real boundary and proves neither is downgraded: the
    catch-all stays fail-closed for an undocumented / non-recoverable escape
    while the recoverable downgrade fires only for the classified-cause case.
    """
    plan = _skill_only_plan()
    delivery = SkillRuntimeDelivery(
        pool_runtime=Mock(),
        pool_layouts=_PoolLayouts(),
        device_contexts=Mock(resolve_for_bot=Mock(side_effect=exception)),
        center_content=Mock(),
    )
    projection = PerDomainRuntimeProjection(skill_delivery=delivery)

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=plan,
            scope=_skill_scope(),
            service_factory=Mock(),
        )

    _assert_pending_convergence(result)
    errors = [
        record
        for record in caplog.records
        if record.levelno == logging.ERROR
        and "[PerDomainRuntimeProjection]" in record.getMessage()
    ]
    assert len(errors) == 1, [record.getMessage() for record in caplog.records]
    # The historical catch-all storm signature is preserved byte-for-byte for
    # an unexpected cause raised by the real boundary: no appended cause=
    # suffix, so the alert grouping keyed on the exact message still matches.
    assert errors[0].getMessage() == (
        "[PerDomainRuntimeProjection] skill projection unavailable "
        "bot_id=default engine=openclaw"
    )
    # The real boundary raised the resolver failure UNWRAPPED; the catch-all
    # preserved the full chained traceback so the fault stays diagnosable at
    # error level — never the recoverable WARNING downgrade.
    assert errors[0].exc_info is not None
    assert isinstance(errors[0].exc_info[1], type(exception))
    assert not [
        record
        for record in caplog.records
        if "transient runtime failure, will converge at the next batch"
        in record.getMessage()
    ]
    assert not [
        record
        for record in caplog.records
        if "reconcile failed, will converge at the next batch"
        in record.getMessage()
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cause",
    [
        DeviceAdapterHTTPStatusError(503, "baas unavailable"),
        DeviceAdapterHTTPStatusError(500, "internal error"),
        DeviceAdapterHTTPStatusError(429, "too many requests"),
        DeviceAdapterHTTPStatusError(408, "request timeout"),
        DeviceAdapterHTTPStatusError(425, "too early"),
        DeviceAdapterTimeoutError("device-info deadline exceeded"),
    ],
    ids=[
        "adapter_503",
        "adapter_500",
        "adapter_429",
        "adapter_408",
        "adapter_425",
        "adapter_timeout",
    ],
)
async def test_unwrapped_conninfo_build_error_with_recoverable_transport_cause_degrades_to_warning(
    caplog,
    cause,
):
    """Synthetic characterization of the catch-all classifier's ``__cause__``
    re-derivation contract for a ``ConnInfoBuildError`` chained from a
    ``DeviceAdapter*`` recoverable transport cause — NOT a production-routing
    claim. The production BaaS/arca/local builders do NOT chain a
    ``DeviceAdapter*`` cause under ``ConnInfoBuildError``: a real BaaS
    transient exits ``get_ws_info`` as ``BaasTransientServiceError`` and the
    builder raises it as ``DeviceConnectionUnavailableError`` (caught by the
    dedicated handler above the catch-all), while a real non-transient exits as
    a bare ``BaasServiceError`` with no ``status_code`` (kept fail-closed at
    ERROR — see ``test_real_baas_builder_escape_routes_through_real_resolver``
    above for that production routing). Here ``_chained_cause`` deliberately
    synthesizes a ``DeviceAdapter*``-chained build failure to characterize the
    catch-all classifier in isolation: IF a ``ConnInfoBuildError`` ever arrived
    at the catch-all with a classified recoverable adapter transport cause,
    ``is_recoverable_runtime_transport_failure`` would re-derive the verdict
    from that chained cause and downgrades it to one WARNING. That validates
    the cause-derivation contract the real routing exercises through the
    dedicated handler / fail-closed branches above, against the inputs the
    production boundary actually produces.

    The flow under test: ``SkillRuntimeDelivery.deliver`` calls
    ``self._device_contexts.resolve_for_bot`` BEFORE the runtime ``try`` the
    boundary wraps in ``SkillSetRuntimeReconcileError``, so a synthetic
    ``ConnInfoBuildError`` raised there escapes ``deliver`` UNWRAPPED. The
    dedicated device handlers above the catch-all only match the offline /
    connection / not-bound SUBCLASSES, so the generic base-class build failure
    reaches the outer ``except Exception`` catch-all, and
    ``is_recoverable_runtime_transport_failure`` re-derives the verdict from the
    chained cause: an adapter request deadline or a transient adapter HTTP
    status (>= 500 or 408 / 425 / 429) is the same one-batch WARNING as a direct
    transport escape. The WARNING carries bot_id / engine /
    ``cause=<underlying cause type>`` / a structured non-secret cause detail
    (class name plus numeric HTTP status, never the adapter response body the
    build failure message would otherwise embed — a validation response can
    echo a short-lived signed URL, the same hazard ``skills_pool/runtime.py``
    guards against) with the historical ``skill projection unavailable`` prefix
    so the alert grouping keyed on it keeps matching the recoverable stream,
    and the result is the pending ``delivery_uncertain`` convergence the next
    batch retries against — no ERROR record, no swallowed traceback.
    """
    resolver_error = _chained_cause(ConnInfoBuildError, cause)
    plan = _skill_only_plan()
    delivery = SkillRuntimeDelivery(
        pool_runtime=Mock(),
        pool_layouts=_PoolLayouts(),
        device_contexts=Mock(resolve_for_bot=Mock(side_effect=resolver_error)),
        center_content=Mock(),
    )
    projection = PerDomainRuntimeProjection(skill_delivery=delivery)

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=plan,
            scope=_skill_scope(),
            service_factory=Mock(),
        )

    _assert_pending_convergence(result)
    warnings = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "[PerDomainRuntimeProjection]" in record.getMessage()
        and "transient runtime failure, will converge at the next batch"
        in record.getMessage()
    ]
    assert len(warnings) == 1, [record.getMessage() for record in caplog.records]
    assert "bot_id=default" in warnings[0].getMessage()
    assert "engine=openclaw" in warnings[0].getMessage()
    # The cause type reported is the UNDERLYING transport failure the
    # classifier re-derived the verdict from, not the ConnInfoBuildError
    # wrapper — matching the wrapped branch's ``type(exc.__cause__)`` so the
    # WARNING identifies the real recoverable failure.
    assert f"cause={type(cause).__name__}" in warnings[0].getMessage(), (
        warnings[0].getMessage()
    )
    assert "skill projection unavailable" in warnings[0].getMessage()
    # The recoverable failure leaves the ERROR stream: no ERROR record, no
    # traceback swallowed for diagnostics.
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert not [record for record in caplog.records if record.exc_info is not None]
    # The wrapped-branch downgrade did not fire: the escape was unwrapped.
    assert not [
        record
        for record in caplog.records
        if "reconcile failed, will converge at the next batch"
        in record.getMessage()
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cause",
    [
        DeviceAdapterHTTPStatusError(400, "mapping payload rejected"),
        DeviceAdapterHTTPStatusError(404, "route missing"),
        # 501 = ENGINE_SKILL_MAPPING_UNSUPPORTED (permanent, non-retryable):
        # excluded from the recoverable 5xx range even though it sits in 5xx.
        DeviceAdapterHTTPStatusError(501, "engine skill mapping unsupported"),
        # A programming error chained under the build failure is not a
        # classified recoverable transport failure.
        ValueError("programming error, not a transport failure"),
    ],
    ids=["adapter_400", "adapter_404", "adapter_501", "value_error"],
)
async def test_unwrapped_conninfo_build_error_with_unexpected_cause_keeps_error_storm_signature(
    caplog,
    cause,
):
    """A ``ConnInfoBuildError`` chained from a NON-recoverable cause stays
    fail-closed at ERROR. The catch-all re-derives the verdict from the
    chained ``__cause__`` exactly as it does for the recoverable case, but a
    hard 4xx adapter rejection, a permanent ``501`` mapping-unsupported, and a
    programming ``ValueError`` all answer ``False`` to
    ``_is_recoverable_adapter_transport``, so the catch-all keeps the
    byte-for-byte ``skill projection unavailable`` ERROR signature and the full
    chained traceback — the dump includes the underlying cause via
    ``logger.exception`` so the unexpected wrapped cause stays diagnosable and
    counted at error level. The result is the same pending
    ``delivery_uncertain`` convergence the next batch retries against.
    """
    resolver_error = _chained_cause(ConnInfoBuildError, cause)
    plan = _skill_only_plan()
    delivery = SkillRuntimeDelivery(
        pool_runtime=Mock(),
        pool_layouts=_PoolLayouts(),
        device_contexts=Mock(resolve_for_bot=Mock(side_effect=resolver_error)),
        center_content=Mock(),
    )
    projection = PerDomainRuntimeProjection(skill_delivery=delivery)

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=plan,
            scope=_skill_scope(),
            service_factory=Mock(),
        )

    _assert_pending_convergence(result)
    errors = [
        record
        for record in caplog.records
        if record.levelno == logging.ERROR
        and "[PerDomainRuntimeProjection]" in record.getMessage()
    ]
    assert len(errors) == 1, [record.getMessage() for record in caplog.records]
    assert errors[0].getMessage() == (
        "[PerDomainRuntimeProjection] skill projection unavailable "
        "bot_id=default engine=openclaw"
    )
    assert errors[0].exc_info is not None
    assert isinstance(errors[0].exc_info[1], ConnInfoBuildError)
    # The chained non-recoverable cause is preserved on the traceback so the
    # fault stays diagnosable at error level.
    assert isinstance(errors[0].exc_info[1].__cause__, type(cause))
    assert not [
        record
        for record in caplog.records
        if "transient runtime failure, will converge at the next batch"
        in record.getMessage()
    ]
    assert not [
        record
        for record in caplog.records
        if "reconcile failed, will converge at the next batch"
        in record.getMessage()
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ws_failure, expect_storm",
    [
        # The REAL BaasService.get_ws_info_by_bot_uuid raises BaasTransientServiceError
        # for a downstream 5xx (status >= 500) — see baas_service.py:2656-2659.
        (BaasTransientServiceError("BaaS API transient error: 503"), False),
        # ... and for an httpx transport failure (ConnectError/ReadError/...). The
        # production builder maps both to DeviceConnectionUnavailableError (a
        # ConnInfoBuildError subclass the dedicated handler converges as pending).
        (BaasTransientServiceError("BaaS transport failure: ConnectError"), False),
        # A non-transient BaasServiceError (an HTTP 4xx, a non-zero ``code`` envelope,
        # or a generic ``except Exception`` from ``get_ws_info`` — see
        # baas_service.py:2660/2673-2678) is NOT transient: it has no status_code
        # the classifier could prove recoverable, so it stays fail-closed ERROR.
        (BaasServiceError("BaaS API error: mapping payload rejected"), True),
    ],
    ids=["baas_5xx_transient", "baas_transport_transient", "baas_4xx_non_transient"],
)
async def test_real_baas_builder_escape_routes_through_real_resolver(
    caplog,
    ws_failure,
    expect_storm,
):
    """Production routing of a real resolver escape, proven against the REAL
    ``BaasConnInfoBuilder`` through the REAL ``DeviceContextResolver`` and the
    REAL ``SkillRuntimeDelivery.deliver`` → ``PerDomainRuntimeProjection.apply``
    chain — the surface the synthetic ``_chained_cause(ConnInfoBuildError,
    DeviceAdapter*)`` cases below deliberately do NOT drive.

    The fake ``baas_service`` mirrors the REAL
    ``BaasService.get_ws_info_by_bot_uuid`` output contract exactly: a downstream
    HTTP 5xx (``status >= 500``) and an ``httpx.RequestError`` both exit
    ``get_ws_info`` as ``BaasTransientServiceError`` (baas_service.py:2656-2672);
    a 4xx / non-zero ``code`` / generic ``except Exception`` exit as a bare
    ``BaasServiceError`` with no ``status_code`` and no chained httpx cause
    (baas_service.py:2660/2673-2678). So the real ``BaasConnInfoBuilder.build``
    ``except`` translator (``BaasTransientServiceError`` →
    ``DeviceConnectionUnavailableError``; anything else → generic
    ``ConnInfoBuildError(...) from e``) and the projection handlers all run for
    real — no synthetic ``DeviceAdapter*`` chain the real builder never produces.

    **A real BaaS 5xx / transport failure exits ``get_ws_info`` as
    ``BaasTransientServiceError``**, which the real builder raises as
    ``DeviceConnectionUnavailableError`` — a ``ConnInfoBuildError`` subclass the
    projection's DEDICATED ``except (DeviceConnectionUnavailableError,
    DeviceNotBoundError)`` handler catches ABOVE the reconcile-wrap handler and
    the catch-all: one ``transient device connection failure`` WARNING plus the
    pending ``SKILL_RUNTIME_UNAVAILABLE`` convergence the next batch retries
    against. It NEVER reaches the catch-all and NEVER emits the ``skill
    projection unavailable`` ERROR storm. That proves the catch-all recoverable
    downgrade is NOT the per-batch storm reducer the original fix aimed to be: a
    real downstream transient already converges at the dedicated handler before
    the classifier can see it, so the downgrade is a defensive guard for an
    escape the real BaaS builder does not produce for a transient, not the
    per-batch path.

    **A real non-transient ``BaasServiceError`` (4xx / generic) exits as a bare
    ``BaasServiceError``** with no ``status_code`` and no chained transport cause,
    which the real builder raises as a generic ``ConnInfoBuildError`` chaining
    that ``BaasServiceError`` as ``__cause__``. The dedicated handlers above the
    catch-all only match the offline / connection / not-bound SUBCLASSES, so this
    generic build failure reaches the outer ``except Exception`` catch-all, where
    ``is_recoverable_runtime_transport_failure`` answers ``False`` — a
    ``BaasServiceError`` carrying no provably-transient ``status_code`` is not a
    classified adapter transport failure — so the catch-all stays fail-closed at
    ERROR with the byte-for-byte ``skill projection unavailable`` storm signature
    and the full chained traceback. The genuine non-transient fault is NOT
    masked behind the recoverable downgrade: only a provably-transient cause
    leaves the error stream, and the real BaaS chain routes exactly one
    recoverable shape (the ``BaasTransientServiceError``) to the dedicated
    pending handler before the classifier runs.
    """
    binding = DeviceBindingRecord(
        id=1,
        entity_id=_OWNER_ID,
        entity_type="staff",
        device_id="dev-1",
        device_provider="baas",
        env="pre",
        device_props={},
        status="ACTIVE",
        apply_reason=None,
        applied_by=_OWNER_ID,
        release_reason=None,
        released_by=None,
        released_at=None,
        last_alive_at=None,
        gmt_create=None,
        gmt_modified=None,
    )
    fake_baas_service = Mock()
    fake_baas_service.get_ws_info = Mock(side_effect=ws_failure)
    baas_builder = BaasConnInfoBuilder(
        baas_service=fake_baas_service,
        bot_repository=Mock(),
        device_binding_repository=Mock(),
        sandbox_client=None,
    )
    binding_repository = Mock()
    binding_repository.get_active_by_bot_and_owner = Mock(return_value=binding)
    resolver = DeviceContextResolver(
        binding_repository=binding_repository,
        bot_repository=Mock(),
        arca_builder=Mock(),
        baas_builder=baas_builder,
        teclaw_builder=Mock(),
        local_builder=Mock(),
    )
    delivery = SkillRuntimeDelivery(
        pool_runtime=Mock(),
        pool_layouts=_PoolLayouts(),
        device_contexts=resolver,
        center_content=Mock(),
    )
    projection = PerDomainRuntimeProjection(skill_delivery=delivery)

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=_skill_only_plan(),
            scope=_skill_scope(),
            service_factory=Mock(),
        )

    # Both branches keep the contract the next batch retries against.
    assert result.status is RuntimeProjectionStatus.PENDING
    assert result.issues[0].code == "SKILL_RUNTIME_UNAVAILABLE"

    per_domain_records = [
        record
        for record in caplog.records
        if "[PerDomainRuntimeProjection]" in record.getMessage()
    ]
    storm_errors = [
        record
        for record in per_domain_records
        if record.levelno >= logging.ERROR
        and "skill projection unavailable" in record.getMessage()
    ]
    recoverable_downgrade_warnings = [
        record
        for record in per_domain_records
        if "transient runtime failure, will converge at the next batch"
        in record.getMessage()
    ]
    dedicated_handler_warnings = [
        record
        for record in per_domain_records
        if "transient device connection failure" in record.getMessage()
    ]

    if expect_storm:
        # The non-transient BaasServiceError escaped the builder as a generic
        # ConnInfoBuildError the catch-all re-classified: a BaasServiceError with
        # no provably-transient status is NOT recoverable, so the catch-all stays
        # fail-closed with the historical storm signature and the real chained
        # cause preserved on the traceback.
        assert len(storm_errors) == 1, [r.getMessage() for r in per_domain_records]
        assert storm_errors[0].getMessage() == (
            "[PerDomainRuntimeProjection] skill projection unavailable "
            "bot_id=default engine=openclaw"
        )
        assert storm_errors[0].exc_info is not None
        assert isinstance(storm_errors[0].exc_info[1], ConnInfoBuildError)
        assert isinstance(storm_errors[0].exc_info[1].__cause__, BaasServiceError)
        assert not recoverable_downgrade_warnings
        assert not dedicated_handler_warnings
    else:
        # The transient already converged at the dedicated handler ABOVE the
        # catch-all: the catch-all recoverable downgrade never ran, and the
        # historical ERROR storm never fired. This is the proof the downgrade is
        # a defensive guard, not the per-batch storm reducer: the real BaaS
        # transient reaches the dedicated pending handler before the classifier.
        assert not storm_errors
        assert not recoverable_downgrade_warnings
        assert len(dedicated_handler_warnings) == 1, [
            r.getMessage() for r in per_domain_records
        ]
        assert "bot_id=default" in dedicated_handler_warnings[0].getMessage()
        assert "engine=openclaw" in dedicated_handler_warnings[0].getMessage()


@pytest.mark.asyncio
async def test_unwrapped_transport_failure_through_real_legacy_route_degrades_to_warning(
    caplog,
):
    """End-to-end through the REAL delivery boundary's legacy routing: a
    recoverable transport failure raised UNWRAPPED (by a service shape that
    does NOT swallow it) reaches the projection's outer catch-all at the same
    level a raw exception does — but driven through ``SkillRuntimeDelivery.deliver``
    rather than a ``deliver`` stub.

    The boundary routes here to ``_apply_legacy_device_sync`` (a non-pool
    layout makes the mapping route NOT own delivery, pool-only mappings with
    nothing retired, no center content), and the legacy device-sync service
    raises an adapter request deadline. The legacy route does not wrap its
    service call in ``SkillSetRuntimeReconcileError``, so an exception that
    escapes ``service.project_skills`` escapes ``deliver`` UNWRAPPED and the
    catch-all — the path the storm signature aggregates on — is the handler
    that runs. ``is_recoverable_runtime_transport_failure`` classifies the raw
    adapter deadline on the same recoverable set as the wrapped branch, so the
    catch-all emits the one-batch WARNING carrying bot_id/engine/cause with the
    historical ``skill projection unavailable`` prefix, returns the pending
    ``delivery_uncertain`` result the next batch retries against, and leaves
    the ERROR stream (no ERROR record, no swallowed traceback).

    The production ``SkillSetService.project_skills`` SWALLOWS a recoverable
    transport failure (``except Exception`` logs and returns ``False``), so
    ``_apply_legacy_device_sync`` converges as pending WITHOUT raising and the
    catch-all does not run for a recoverable transport failure on this route in
    production. The raising service here deliberately does NOT swallow, so this
    case exercises the catch-all's defensive-guard CONTRACT for an unwrapped
    recoverable transport escape through the real legacy ROUTING (the routing
    is real; the service shape is the non-production escape) — it is not
    evidence that the catch-all downgrade is production-reachable on the legacy
    route. The recoverable downgrade stays a defensive guard for an escape,
    not the per-batch storm reducer."""
    delivery = _delivery_with_legacy_device_sync_raising()
    projection = PerDomainRuntimeProjection(skill_delivery=delivery)

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=_skill_only_plan(),
            scope=_skill_scope(),
            service_factory=_RaisingLegacyDeviceSyncFactory(
                DeviceAdapterTimeoutError("device-sync deadline exceeded")
            ),
        )

    _assert_pending_convergence(result)
    warnings = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "[PerDomainRuntimeProjection]" in record.getMessage()
        and "transient runtime failure, will converge at the next batch"
        in record.getMessage()
    ]
    assert len(warnings) == 1, [record.getMessage() for record in caplog.records]
    assert "bot_id=default" in warnings[0].getMessage()
    assert "engine=openclaw" in warnings[0].getMessage()
    assert "cause=DeviceAdapterTimeoutError" in warnings[0].getMessage()
    assert "skill projection unavailable" in warnings[0].getMessage()
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert not [record for record in caplog.records if record.exc_info is not None]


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
        # 501 maps to ENGINE_SKILL_MAPPING_UNSUPPORTED (permanent,
        # non-retryable), so it is NOT a recoverable transient even though
        # it sits in the 5xx range.
        DeviceAdapterHTTPStatusError(501, "engine skill mapping unsupported"),
        RuntimeError("unclassified"),
    ):
        assert not is_recoverable_reconcile_failure(_wrapped_cause(unexpected)), (
            unexpected
        )


def test_recoverable_runtime_transport_failure_classifies_raw_exception():
    """The catch-all companion classifier derives its verdict from the raw
    exception itself (no wrap), and only transports the runtime treats as
    transient qualify — device-resolution errors are absent because the
    projection's own handlers above the catch-all already converge those."""
    for recoverable in (
        DeviceAdapterTimeoutError("publish deadline exceeded"),
        DeviceAdapterHTTPStatusError(500, "internal error"),
        DeviceAdapterHTTPStatusError(503, "baas unavailable"),
        DeviceAdapterHTTPStatusError(429, "too many requests"),
        DeviceAdapterHTTPStatusError(408, "request timeout"),
        DeviceAdapterHTTPStatusError(425, "too early"),
    ):
        assert is_recoverable_runtime_transport_failure(recoverable), recoverable

    # A generic ConnInfoBuildError reaches the catch-all after the dedicated
    # handlers caught its subclasses; the verdict is re-derived from the
    # chained __cause__ the builder attached with ``raise ... from e``. A
    # recoverable adapter transport chained under the build failure is the
    # same recoverable verdict as a direct transport escape — the
    # production-realistic resolver escape (resolve_for_bot raises a generic
    # ConnInfoBuildError from e).
    for recoverable in (
        _chained_cause(ConnInfoBuildError, DeviceAdapterTimeoutError("deadline")),
        _chained_cause(
            ConnInfoBuildError, DeviceAdapterHTTPStatusError(503, "baas unavailable")
        ),
        _chained_cause(
            ConnInfoBuildError, DeviceAdapterHTTPStatusError(500, "internal error")
        ),
        _chained_cause(
            ConnInfoBuildError, DeviceAdapterHTTPStatusError(429, "too many requests")
        ),
        _chained_cause(
            ConnInfoBuildError, DeviceAdapterHTTPStatusError(408, "request timeout")
        ),
    ):
        assert is_recoverable_runtime_transport_failure(recoverable), recoverable

    for unexpected in (
        TypeError("'NoneType' object is not iterable"),
        ValueError("programming error, not a transport failure"),
        AttributeError("no such attribute"),
        KeyError("missing"),
        RuntimeError("unclassified"),
        DeviceAdapterHTTPStatusError(400, "mapping payload rejected"),
        DeviceAdapterHTTPStatusError(404, "route missing"),
        DeviceAdapterHTTPStatusError(422, "validation rejected"),
        # 501 = ENGINE_SKILL_MAPPING_UNSUPPORTED (permanent): excluded from
        # the recoverable 5xx range even though it sits in 5xx.
        DeviceAdapterHTTPStatusError(501, "engine skill mapping unsupported"),
        # Device-resolution errors are deliberately NOT recoverable here:
        # the projection catches those through its own dedicated handlers
        # above the catch-all, so they never reach this classifier.
        DeviceOfflineError("device offline"),
        DeviceNotBoundError("no active binding"),
        DeviceConnectionUnavailableError("connection unavailable"),
        # A bare ConnInfoBuildError with no chained cause cannot prove a
        # recoverable transport failure, so it stays fail-closed.
        ConnInfoBuildError("baas http-info build failed"),
        UnknownProviderError("binding table carries an unknown provider"),
        # A ConnInfoBuildError chained from a NON-recoverable cause (a hard
        # 4xx, the permanent 501, or a programming error) stays fail-closed —
        # the unwrap only downgrades a classified-recoverable transport cause.
        _chained_cause(
            ConnInfoBuildError, DeviceAdapterHTTPStatusError(400, "mapping rejected")
        ),
        _chained_cause(
            ConnInfoBuildError,
            DeviceAdapterHTTPStatusError(501, "engine skill mapping unsupported"),
        ),
        _chained_cause(ConnInfoBuildError, ValueError("programming error")),
    ):
        assert not is_recoverable_runtime_transport_failure(unexpected), unexpected


# A deliberately distinctive, secret-like payload the adapter would only ever
# surface via ``response_text``: a validation response can echo request fields
# including a short-lived signed URL (see ``skills_pool/runtime.py:124-129``).
# The recoverable WARNING must NEVER replay it.
_SECRET_RESPONSE_TEXT = "sig=shortlived-signed-url-0xBEEF private-token-42"


@pytest.mark.asyncio
async def test_recoverable_warning_never_leaks_adapter_response_text_wrapped(caplog):
    """A recoverable adapter HTTP error raised below the real mapping wrapper
    downgrades to one WARNING, but the WARNING must NOT replay the adapter's
    ``response_text``: the wrapper branch builds the ``msg=`` detail from
    ``summarize_recoverable_cause``, which preserves only the class name and
    the numeric HTTP status — never the response body the status error
    embeds in its ``str()``."""
    delivery, pool_runtime = _delivery_with_publish_error(
        DeviceAdapterHTTPStatusError(503, _SECRET_RESPONSE_TEXT)
    )
    projection = PerDomainRuntimeProjection(skill_delivery=delivery)

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=_skill_only_plan(),
            scope=_skill_scope(),
            service_factory=Mock(),
        )

    _assert_pending_convergence(result)
    warnings = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "[PerDomainRuntimeProjection]" in record.getMessage()
        and "reconcile failed, will converge at the next batch" in record.getMessage()
    ]
    assert len(warnings) == 1, [record.getMessage() for record in caplog.records]
    message = warnings[0].getMessage()
    assert "cause=DeviceAdapterHTTPStatusError" in message
    # The structured, non-secret detail: class name + numeric status only.
    assert "HTTP_503" in message
    # The adapter response body is NEVER replayed in the warning text.
    assert _SECRET_RESPONSE_TEXT not in message
    assert "signed-url" not in message
    assert "private-token" not in message
    # No ERROR record and no swallowed traceback for a transient.
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert not [record for record in caplog.records if record.exc_info is not None]


@pytest.mark.asyncio
async def test_recoverable_warning_never_leaks_adapter_response_text_catch_all(caplog):
    """A recoverable adapter HTTP error escaping the delivery boundary
    UNWRAPPED reaches the catch-all, where the one-batch WARNING is built the
    same non-secret way: ``summarize_recoverable_cause`` reports only the class
    name + numeric HTTP status, so the adapter ``response_text`` (which may
    carry a short-lived signed URL) never reaches the warning line. A
    generic ``ConnInfoBuildError`` whose own message embeds the underlying
    error's ``str()`` (the conn-info builder's ``raise ConnInfoBuildError(...)
    from e``) is unwrapped to its chained ``__cause__`` first, so the same
    guard holds for the production-realistic resolver escape."""
    # Direct unwrapped adapter escape at the catch-all.
    direct_projection = _projection_with_deliver_error(
        DeviceAdapterHTTPStatusError(503, _SECRET_RESPONSE_TEXT)
    )
    with caplog.at_level(logging.WARNING):
        await direct_projection.apply(
            plan=_skill_only_plan(),
            scope=_skill_scope(),
            service_factory=Mock(),
        )
    direct_warning = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "[PerDomainRuntimeProjection]" in record.getMessage()
        and "transient runtime failure, will converge at the next batch"
        in record.getMessage()
    ]
    assert len(direct_warning) == 1, [
        record.getMessage() for record in caplog.records
    ]
    direct_msg = direct_warning[0].getMessage()
    assert "cause=DeviceAdapterHTTPStatusError" in direct_msg
    assert "HTTP_503" in direct_msg
    assert _SECRET_RESPONSE_TEXT not in direct_msg
    assert "signed-url" not in direct_msg
    assert "private-token" not in direct_msg

    caplog.clear()
    # Production-realistic resolver escape: the build failure message itself
    # embeds the underlying error's ``str()`` (so its ``str()`` carries the
    # secret payload); the catch-all must unwrap it before reporting.
    resolver_error = _chained_cause(
        ConnInfoBuildError, DeviceAdapterHTTPStatusError(503, _SECRET_RESPONSE_TEXT)
    )
    delivery = SkillRuntimeDelivery(
        pool_runtime=Mock(),
        pool_layouts=_PoolLayouts(),
        device_contexts=Mock(resolve_for_bot=Mock(side_effect=resolver_error)),
        center_content=Mock(),
    )
    chained_projection = PerDomainRuntimeProjection(skill_delivery=delivery)
    with caplog.at_level(logging.WARNING):
        await chained_projection.apply(
            plan=_skill_only_plan(),
            scope=_skill_scope(),
            service_factory=Mock(),
        )
    chained_warning = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "[PerDomainRuntimeProjection]" in record.getMessage()
        and "transient runtime failure, will converge at the next batch"
        in record.getMessage()
    ]
    assert len(chained_warning) == 1, [
        record.getMessage() for record in caplog.records
    ]
    chained_msg = chained_warning[0].getMessage()
    assert "cause=DeviceAdapterHTTPStatusError" in chained_msg
    assert "HTTP_503" in chained_msg
    assert _SECRET_RESPONSE_TEXT not in chained_msg
    # The ConnInfoBuildError message embeds the underlying str(), so the
    # secret payload would leak if the catch-all logged ``str(exc)``.
    assert "signed-url" not in chained_msg
    assert "private-token" not in chained_msg


def test_summarize_recoverable_cause_preserves_only_non_secret_diagnostics():
    """``summarize_recoverable_cause`` reports the class name plus a numeric
    HTTP status and NEVER the exception's message — so an adapter status
    error's response body stays out of any log line that uses it. A
    ``ConnInfoBuildError`` carrying the real failure as ``__cause__`` is
    unwrapped to that cause first, mirroring the verdict re-derivation in
    ``is_recoverable_runtime_transport_failure``; a build failure with no
    chained cause reports its own class. ``None`` (no carried cause at all)
    reports the empty string the warning's ``msg=`` placeholder formats."""
    assert summarize_recoverable_cause(None) == ""

    status_error = DeviceAdapterHTTPStatusError(503, "leaked-body-text")
    summary = summarize_recoverable_cause(status_error)
    assert summary == "DeviceAdapterHTTPStatusError(HTTP_503)"
    assert "leaked-body-text" not in summary

    timeout_error = DeviceAdapterTimeoutError("publish deadline exceeded")
    assert summarize_recoverable_cause(timeout_error) == "DeviceAdapterTimeoutError"
    assert "publish deadline exceeded" not in summarize_recoverable_cause(timeout_error)

    chained = _chained_cause(ConnInfoBuildError, status_error)
    # Unwrapped to the underlying cause: class + status, not the build
    # failure message that embeds ``str(cause)``.
    assert summarize_recoverable_cause(chained) == "DeviceAdapterHTTPStatusError(HTTP_503)"
    assert "leaked-body-text" not in summarize_recoverable_cause(chained)

    bare_build = ConnInfoBuildError("bare build failure: no chained cause")
    assert summarize_recoverable_cause(bare_build) == "ConnInfoBuildError"
    assert "bare build failure" not in summarize_recoverable_cause(bare_build)

    for unexpected in (
        TypeError("'NoneType' is not iterable"),
        ValueError("never classified recoverable"),
    ):
        assert summarize_recoverable_cause(unexpected) == type(unexpected).__name__
        assert str(unexpected) not in summarize_recoverable_cause(unexpected)
