"""Steady-state filesystem Skill delivery and compatibility routing."""

from __future__ import annotations

from collections.abc import Sequence

from agentclaw.community.core.devices.services.device_context import (
    ConnInfoBuildError,
    DeviceConnectionUnavailableError,
    DeviceNotBoundError,
    DeviceOfflineError,
)
from agentclaw.community.core.devices.services.device_context_resolver import (
    DeviceContextResolver,
)
from agentclaw.community.core.skill_center.canonical_center_store import (
    CanonicalCenterVersionIdentity,
)
from agentclaw.community.core.skill_center.center_content_distribution import (
    CenterContentDistribution,
    CenterContentRequest,
)
from agentclaw.community.core.repository.protocols.skills_pool import (
    SkillsPoolLayoutRepositoryProtocol,
)
from agentclaw.community.core.skill_center.errors import (
    SkillSetRuntimeReconcileError,
)
from agentclaw.community.core.skill_center.runtime_projection_contract import (
    ENGINE_SKILL_MAPPING_UNSUPPORTED_CODE,
    ResolvedSkillPlan,
    RuntimeProjectionIssue,
    RuntimeProjectionResult,
    RuntimeProjectionStatus,
    RuntimeServiceFactoryBoundary,
)
from agentclaw.community.core.skill_center.runtime_resolver import (
    RuntimeSkillProjection,
)
from agentclaw.community.core.skills_pool.mapping_intent import (
    MAPPING_CONTRACT_V3,
    mapping_contract_for,
)
from agentclaw.community.core.skills_pool.models import (
    MappingApplyMode,
    MappingApplyResult,
    MappingProjectionStatus,
    MappingPublishResult,
    MappingResultReason,
    MappingVerificationResult,
    PoolSkillMapping,
    SkillMappingSourceLayout,
)
from agentclaw.community.core.skills_pool.ports import (
    CenterContentContractUnsupported,
    LegacyMappingApplyRequired,
    SkillsPoolRuntimeProtocol,
)
from agentclaw.community.core.skills_pool.types import (
    BotSkillLayoutScope,
    SkillLayoutPhase,
    runtime_uses_pool_paths,
)
from agentclaw.community.core.workspace.skill_layout import (
    runtime_layout_engine_for_bot,
)
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterHTTPStatusError,
    DeviceAdapterTimeoutError,
)

#: Adapter HTTP statuses the runtime layout probe already classifies as a
#: transient control-plane condition; anything else is a hard rejection.
_TRANSIENT_ADAPTER_HTTP_STATUSES: frozenset[int] = frozenset({408, 425, 429})

#: Runtime-call failure classes the delivery boundary treats as recoverable:
#: the adapter transport's explicit request-deadline class, and the
#: device-resolution connection/unbound/offline classes. The device entries
#: are defensive for the WRAPPED form only: ``PerDomainRuntimeProjection.apply``
#: places dedicated ``except DeviceOfflineError`` /
#: ``DeviceConnectionUnavailableError`` / ``DeviceNotBoundError`` handlers
#: above the reconcile-wrap handler, so the UNWRAPPED device errors never
#: reach this classifier — but a device error that the runtime layer carries
#: as the ``__cause__`` of a ``SkillSetRuntimeReconcileError`` wrap is a
#: different exception type and bypasses those dedicated handlers, so the
#: cause is re-classified here. In the production-bound ``SkillsPoolRuntime``
#: the runtime's own ``publish_mappings`` / ``verify_mappings`` / ``probe``
#: swallow a device resolution failure into a PENDING result before it can
#: propagate, so the wrapped device cause is a guard for the escape that does
#: not swallow, not the per-batch path (see the real-runtime reproduction in
#: the degrade suite). ``DeviceAdapterHTTPStatusError`` is deliberately
#: absent — its recoverability depends on the instance's status code, which
#: is checked separately.
_RECOVERABLE_RECONCILE_CAUSES: tuple[type[BaseException], ...] = (
    DeviceAdapterTimeoutError,
    DeviceConnectionUnavailableError,
    DeviceNotBoundError,
    DeviceOfflineError,
)


def is_recoverable_reconcile_failure(
    error: SkillSetRuntimeReconcileError,
) -> bool:
    """Whether a reconcile wrap is a classified, known-recoverable failure.

    ``_apply_pool_mappings`` wraps whatever the underlying runtime call
    raised, so the wrapper type alone classifies nothing: the decision is
    re-derived from the underlying cause carried on the wrap — the chained
    ``__cause__`` instance, or the ``cause_type`` class the raise site
    recorded when no instance survived the chain. Known recoverable causes
    are the delivery boundary's transient classes: an adapter request
    deadline (timeout), the device-resolution connection failures the
    projections already converge as pending, and an adapter HTTP status the
    layout probe also classifies as transient (>= 500 or 408/425/429). A
    carried adapter-status class without its instance cannot prove the
    status was transient, so it never qualifies. A ``501`` is excluded even
    though it sits in the 5xx range: the publish/verify semantics map it to
    ``ENGINE_SKILL_MAPPING_UNSUPPORTED``, a permanent "this Engine cannot
    serve skill mappings" condition an Engine upgrade, not a batch retry,
    would fix — so it is a hard, non-retryable rejection, not a recoverable
    transient. Everything else — programming errors like ``TypeError``,
    ``ValueError`` or ``AttributeError``, and any unchained wrap without a
    carried cause — is unexpected and answers ``False`` so callers stay
    fail-closed.
    """
    cause = error.__cause__
    if isinstance(cause, BaseException):
        if isinstance(cause, DeviceAdapterHTTPStatusError):
            # 501 = ENGINE_SKILL_MAPPING_UNSUPPORTED (permanent,
            # non-retryable): excluded from the recoverable 5xx range.
            if cause.status_code == 501:
                return False
            return (
                cause.status_code >= 500
                or cause.status_code in _TRANSIENT_ADAPTER_HTTP_STATUSES
            )
        return isinstance(cause, _RECOVERABLE_RECONCILE_CAUSES)
    carried: object = getattr(error, "cause_type", None)
    if isinstance(carried, type) and issubclass(carried, BaseException):
        return issubclass(carried, _RECOVERABLE_RECONCILE_CAUSES)
    return False


def _is_recoverable_adapter_transport(error: BaseException) -> bool:
    """Whether ``error`` is itself a recoverable adapter transport failure.

    The shared transport-only recoverable set used by both the wrapped and
    the unwrapped catch-all verdicts: the adapter transport's explicit
    request-deadline class (``DeviceAdapterTimeoutError``) and an adapter HTTP
    status the runtime layout probe also classifies as transient (``>= 500``
    or ``408``/``425``/``429``). A ``501`` is excluded even though it sits in
    the 5xx range: the publish/verify semantics map it to
    ``ENGINE_SKILL_MAPPING_UNSUPPORTED``, a permanent condition an Engine
    upgrade — not a batch retry — would fix, so it is a hard, non-retryable
    rejection. Device-resolution errors (offline / not-bound /
    connection-unavailable) are NOT transport failures and stay out of this
    set: the projection's own dedicated handlers placed above the catch-all
    converge those as pending before the catch-all can see them.
    """
    if isinstance(error, DeviceAdapterTimeoutError):
        return True
    if isinstance(error, DeviceAdapterHTTPStatusError):
        # 501 = ENGINE_SKILL_MAPPING_UNSUPPORTED (permanent,
        # non-retryable): excluded from the recoverable 5xx range.
        if error.status_code == 501:
            return False
        return (
            error.status_code >= 500
            or error.status_code in _TRANSIENT_ADAPTER_HTTP_STATUSES
        )
    return False


def is_recoverable_runtime_transport_failure(error: BaseException) -> bool:
    """Whether an UNWRAPPED runtime exception is a recoverable transport failure.

    Companion to ``is_recoverable_reconcile_failure`` for the projection's
    outer catch-all: this classifies the raw exception that escaped the
    delivery boundary WITHOUT a ``SkillSetRuntimeReconcileError`` wrap (for
    example an adapter error raised by a delivery route that does not itself
    swallow the transport call), the path that produces the historical
    ``[PerDomainRuntimeProjection] skill projection unavailable`` storm
    signature. The recoverable set here is transport-only: the adapter
    transport's explicit request-deadline class (``DeviceAdapterTimeoutError``)
    and an adapter HTTP status the layout probe also classifies as transient
    (``>= 500`` or ``408``/``425``/``429``), with ``501`` excluded for the
    same permanent ``ENGINE_SKILL_MAPPING_UNSUPPORTED`` reason as the wrapped
    verdict. Device-resolution errors (offline / not-bound /
    connection-unavailable) are deliberately absent: the projection catches
    those through its own dedicated handlers placed above the catch-all, so
    they never reach this classifier. Everything else — programming
    errors like ``TypeError``/``ValueError``/``AttributeError``, a hard 4xx
    adapter rejection, a not-found endpoint, or any unclassified exception —
    answers ``False`` so the catch-all stays fail-closed at ERROR and keeps
    the full traceback plus the historical storm signature intact.

    A generic ``ConnInfoBuildError`` that escapes ``deliver`` UNWRAPPED is the
    production-realistic resolver raise site the catch-all actually sees:
    ``SkillRuntimeDelivery.deliver`` calls
    ``self._device_contexts.resolve_for_bot`` BEFORE the runtime ``try`` the
    boundary wraps in ``SkillSetRuntimeReconcileError``, so a conn-info build
    failure escapes the boundary un-wrapped, and the projection's dedicated
    device handlers above the catch-all only match the offline / connection /
    not-bound SUBCLASSES — a base-class build failure (the downstream info
    call that failed without proving the device is offline) is not one of
    those subclasses. Each conn-info builder raises that base class with the
    underlying failure chained as ``__cause__`` (``raise ConnInfoBuildError(...)
    from e``), so the verdict is re-derived from that cause the same way the
    wrapped-cause classifier re-derives its verdict from a chained cause: a
    downstream info call that failed on a recoverable adapter transport
    (an adapter request deadline, or a transient adapter HTTP status) is the
    same one-batch WARNING as a direct transport escape — the production
    recovery contract for a transient downstream BaaS/adapter 5xx during
    resolution — while a permanent 4xx, a ``501`` mapping-unsupported, a
    programming error, or a build failure with no recoverable cause keeps the
    fail-closed ERROR plus the historical storm signature and the full
    chained traceback.
    """
    if _is_recoverable_adapter_transport(error):
        return True
    # A generic conn-info build failure reaches the catch-all after the
    # dedicated device handlers caught their subclasses; re-derive the
    # verdict from the underlying failure the builder chained as __cause__,
    # not from the wrapper type. ``ConnInfoBuildError`` itself is a
    # ``RuntimeError`` subclass, and the dedicated handlers above caught
    # ``DeviceOfflineError`` / ``DeviceConnectionUnavailableError`` (its
    # subclasses) and ``DeviceNotBoundError``, so any ``ConnInfoBuildError``
    # reaching this point is the generic base-class form. A build failure
    # without a recoverable transported cause answers False and keeps the
    # fail-closed ERROR handler below.
    if isinstance(error, ConnInfoBuildError):
        cause = error.__cause__
        if isinstance(cause, BaseException) and _is_recoverable_adapter_transport(cause):
            return True
    return False


def summarize_recoverable_cause(error: BaseException | None) -> str:
    """Structured, non-secret diagnostic for a recoverable runtime cause.

    The recoverable WARNING line names the cause so a SUSTAINED warning rate
    per ``bot_id``/``engine`` is the observable for a recoverable failure that
    stops converging, but it must NOT replay the cause's own message: an
    adapter ``DeviceAdapterHTTPStatusError`` embeds the response body in its
    ``str()``, and a validation response can echo request fields including a
    short-lived signed URL (the same hazard the runtime guards against at
    ``skills_pool/runtime.py:124-129`` — "Preserve only structured non-secret
    diagnostics"). Preserve only the class name and, for an HTTP-status error,
    the numeric status code — never the raw message text. A
    ``ConnInfoBuildError`` that carries the real adapter failure as
    ``__cause__`` (the conn-info builders' ``raise ConnInfoBuildError(...) from
    e`` form) is unwrapped to that cause first, so the reported detail is the
    underlying transport failure's class + status, matching the recoverable
    verdict ``is_recoverable_runtime_transport_failure`` re-derived from the
    same cause; a ``ConnInfoBuildError`` with no chained cause reports its
    own class.
    """
    if error is None:
        return ""
    if isinstance(error, ConnInfoBuildError):
        error = error.__cause__ or error
    name = type(error).__name__
    status = getattr(error, "status_code", None)
    if isinstance(status, int):
        return f"{name}(HTTP_{status})"
    return name


class SkillRuntimeDelivery:
    """Deliver one resolved Skill plan without exposing layout compatibility.

    This is the single steady-state boundary for filesystem engines. It keeps
    the historical DeviceSync route for Legacy Local-only snapshots and owns
    the logical Mapping route for Pool, Repo, Center, and explicit retirement.
    Pool migration and recovery continue to consume ``SkillsPoolRuntimeProtocol``
    directly because their strict data-safety semantics are different.
    """

    def __init__(
        self,
        *,
        pool_runtime: SkillsPoolRuntimeProtocol,
        pool_layouts: SkillsPoolLayoutRepositoryProtocol,
        device_contexts: DeviceContextResolver,
        center_content: CenterContentDistribution,
    ) -> None:
        self._pool_runtime = pool_runtime
        self._pool_layouts = pool_layouts
        self._device_contexts = device_contexts
        self._center_content = center_content

    async def deliver(
        self,
        *,
        plan: ResolvedSkillPlan,
        retired_mappings: Sequence[PoolSkillMapping] = (),
        service_factory: RuntimeServiceFactoryBoundary,
    ) -> RuntimeProjectionResult:
        """Deliver the resolved plan without a Backend cache lease."""
        mappings = list(plan.projection.skill_mappings)
        retired = list(retired_mappings)
        bot = plan.bot

        scope = BotSkillLayoutScope(
            env=str(bot["env"]),
            entity_id=str(bot.get("entity_id") or plan.owner_id),
            bot_id=plan.bot_id,
        )
        layout_state = self._pool_layouts.get(scope)
        pool_owns_runtime = layout_state is not None and runtime_uses_pool_paths(
            layout_state
        )
        if (
            pool_owns_runtime
            and layout_state.phase is not SkillLayoutPhase.POOL_ACTIVE
        ):
            return RuntimeProjectionResult.pending(
                code="SKILLS_POOL_TRANSITION_OWNS_MAPPING",
                reason="Skills Pool transition owns runtime mapping convergence",
            )
        uses_legacy_mapping = (
            pool_owns_runtime
            or any(
                mapping.corpus in {"repo", "center"}
                for mapping in [*mappings, *retired]
            )
            or retired
        )
        source_layout = (
            SkillMappingSourceLayout.POOL
            if pool_owns_runtime
            else SkillMappingSourceLayout.LEGACY
        )
        context = self._device_contexts.resolve_for_bot(plan.bot_id, plan.owner_id)
        content_request = self._center_content_request(
            mappings=mappings,
            needs_download=context.bot_type == "desktop",
        )
        try:
            applied = await self._pool_runtime.apply_mappings(
                context=context,
                engine=runtime_layout_engine_for_bot(bot),
                mappings=mappings,
                retired_mappings=retired,
                source_layout=source_layout,
                center_content=content_request,
            )
        except CenterContentContractUnsupported:
            return self._unsupported_center_content_result()
        except LegacyMappingApplyRequired:
            if content_request is not None:
                return self._unsupported_center_content_result()
            if uses_legacy_mapping:
                return await self._apply_pool_mappings(
                    bot_id=plan.bot_id,
                    owner_id=plan.owner_id,
                    layout_engine=runtime_layout_engine_for_bot(bot),
                    mappings=mappings,
                    retired_mappings=retired,
                    source_layout=source_layout,
                )
            return await self._apply_legacy_device_sync(plan, service_factory)
        return self._logical_mapping_result(
            plan=plan,
            retired_mappings=retired,
            applied=applied,
            requires_center_content=content_request is not None,
        )

    @staticmethod
    def _unsupported_center_content_result() -> RuntimeProjectionResult:
        return RuntimeProjectionResult(
            status=RuntimeProjectionStatus.DEGRADED,
            components={"skills": RuntimeProjectionStatus.DEGRADED},
            issues=(
                RuntimeProjectionIssue(
                    resource_type="RUNTIME",
                    code="CENTER_CONTENT_CONTRACT_UNSUPPORTED",
                    reason="Desktop Engine 版本不支持 Skill Center 精确内容交付，请升级后重试",
                    status=RuntimeProjectionStatus.DEGRADED,
                    retryable=False,
                    suggested_action="请升级当前 Engine 后重试。",
                ),
            ),
        )

    def _center_content_request(
        self,
        *,
        mappings: Sequence[PoolSkillMapping],
        needs_download: bool,
    ) -> CenterContentRequest | None:
        if not needs_download:
            return None
        packages = []
        seen: set[tuple[str, str]] = set()
        for mapping in mappings:
            if mapping.corpus != "center":
                continue
            if mapping.skill_uuid is None or mapping.sc_version_number is None:
                raise ValueError("center mapping requires structured identity")
            key = (mapping.skill_uuid, mapping.sc_version_number)
            if key in seen:
                continue
            seen.add(key)
            packages.append(
                self._center_content.lookup(
                    CanonicalCenterVersionIdentity(*key)
                )
            )
        return CenterContentRequest(tuple(packages)) if packages else None

    async def _apply_legacy_device_sync(
        self,
        plan: ResolvedSkillPlan,
        service_factory: RuntimeServiceFactoryBoundary,
    ) -> RuntimeProjectionResult:
        service = service_factory.create(
            user_id=plan.owner_id,
            entity_id=str(plan.bot.get("entity_id") or plan.owner_id),
            bot_id=plan.bot_id,
            engine_type=plan.engine,
            entity_type=plan.bot.get("entity_type") or "staff",
        )
        if not await service.project_skills(
            desired_skills=self._desired_skills(plan.projection),
        ):
            return RuntimeProjectionResult.pending(
                code="SKILL_RUNTIME_UNAVAILABLE",
                reason="Skill 运行环境当前不可连接，能力状态已保存但尚未同步",
                delivery_uncertain=True,
            )
        return RuntimeProjectionResult.converged(
            components={"skills": RuntimeProjectionStatus.CONVERGED}
        )

    @staticmethod
    def _logical_mapping_result(
        *,
        plan: ResolvedSkillPlan,
        retired_mappings: Sequence[PoolSkillMapping],
        applied: MappingApplyResult,
        requires_center_content: bool = False,
    ) -> RuntimeProjectionResult:
        expected_apply = set(plan.projection.skill_mappings)
        desired_names = {mapping.link_name for mapping in expected_apply}
        expected_retire = {
            mapping
            for mapping in retired_mappings
            if mapping.link_name not in desired_names
        }
        seen_apply: dict[PoolSkillMapping, MappingProjectionStatus] = {}
        seen_retire: dict[PoolSkillMapping, MappingProjectionStatus] = {}
        issues: list[RuntimeProjectionIssue] = []
        asset_by_name = {
            asset.name: asset for asset in plan.projection.skill_assets
        }
        all_items = [*applied.items, *applied.issues]
        invalid = False
        center_evidence = (
            applied.evidence.get("center_content")
            if requires_center_content
            else None
        )
        for item in all_items:
            mapping = item.mapping
            if item.action == "APPLY" and mapping is not None:
                if mapping not in expected_apply or mapping in seen_apply:
                    invalid = True
                seen_apply[mapping] = item.status
            elif item.action == "RETIRE" and mapping is not None:
                if mapping not in expected_retire or mapping in seen_retire:
                    invalid = True
                seen_retire[mapping] = item.status
            elif item.action != "RUNTIME" or mapping is not None:
                invalid = True
            if item.status is MappingProjectionStatus.CONVERGED:
                continue
            asset = (
                asset_by_name.get(mapping.link_name)
                if mapping is not None
                else None
            )
            code, reason, suggested_action, observed, expected = (
                SkillRuntimeDelivery._mapping_message(item.code)
            )
            issues.append(
                RuntimeProjectionIssue(
                    resource_type="SKILL" if mapping is not None else "RUNTIME",
                    resource_id=str(asset.skill_id) if asset is not None else None,
                    name=(asset.name if asset is not None else mapping.link_name if mapping else None),
                    corpus=mapping.corpus.upper() if mapping is not None else None,
                    requested_action=item.action,
                    code=code,
                    reason=reason,
                    status=(
                        RuntimeProjectionStatus.PENDING
                        if item.status is MappingProjectionStatus.PENDING
                        else RuntimeProjectionStatus.DEGRADED
                    ),
                    retryable=item.retryable,
                    observed_entry_type=observed,
                    expected_entry_type=expected,
                    logical_location=(
                        f"active-skills/{mapping.link_name}" if mapping else None
                    ),
                    suggested_action=suggested_action,
                )
            )
        missing = (expected_apply - set(seen_apply)) | (
            expected_retire - set(seen_retire)
        )
        if missing and applied.status is MappingProjectionStatus.CONVERGED:
            invalid = True
        if requires_center_content and not SkillRuntimeDelivery._valid_center_evidence(
            expected_apply=expected_apply,
            seen_apply=seen_apply,
            evidence=center_evidence,
        ):
            invalid = True
        item_statuses = {item.status for item in all_items}
        severity = {
            MappingProjectionStatus.CONVERGED: 0,
            MappingProjectionStatus.PENDING: 1,
            MappingProjectionStatus.DEGRADED: 2,
        }
        if item_statuses and severity[applied.status] < max(
            severity[item_status] for item_status in item_statuses
        ):
            invalid = True
        if (
            invalid
            or applied.status is MappingProjectionStatus.DEGRADED
            or MappingProjectionStatus.DEGRADED in item_statuses
        ):
            status = RuntimeProjectionStatus.DEGRADED
        elif (
            applied.status is MappingProjectionStatus.PENDING
            or MappingProjectionStatus.PENDING in item_statuses
        ):
            status = RuntimeProjectionStatus.PENDING
        else:
            status = RuntimeProjectionStatus.CONVERGED
        if invalid:
            issues.append(
                RuntimeProjectionIssue(
                    resource_type="RUNTIME",
                    code="SKILL_MAPPING_RESULT_INVALID",
                    reason="Skill 运行时返回的逻辑映射结果不完整或相互矛盾",
                    status=RuntimeProjectionStatus.DEGRADED,
                    retryable=False,
                    suggested_action="请联系管理员并提供错误详情。",
                )
            )
        if not issues and status is not RuntimeProjectionStatus.CONVERGED:
            issues.append(
                RuntimeProjectionIssue(
                    resource_type="RUNTIME",
                    code="SKILL_MAPPING_RUNTIME_UNAVAILABLE",
                    reason="Skill 运行环境当前不可连接，能力状态已保存但尚未同步",
                    status=status,
                    retryable=status is RuntimeProjectionStatus.PENDING,
                    suggested_action="请稍后再次保存能力集；若持续失败，请联系管理员。",
                )
            )
        return RuntimeProjectionResult(
            status=status,
            components={"skills": status},
            issues=tuple(issues),
            delivery_uncertain=SkillRuntimeDelivery._mapping_delivery_uncertain(applied),
        )

    @staticmethod
    def _mapping_delivery_uncertain(applied: MappingApplyResult) -> bool:
        reason = applied.evidence.get("reason")
        error_type = applied.evidence.get("error_type")
        return (
            reason in {
                "runtime_mapping_apply_outcome_unknown", "invalid_runtime_response",
                "invalid_runtime_status",
            }
            or error_type == "HTTP_408"
            or isinstance(error_type, str) and error_type.startswith("HTTP_5")
        )

    @staticmethod
    def _valid_center_evidence(
        *,
        expected_apply: set[PoolSkillMapping],
        seen_apply: dict[PoolSkillMapping, MappingProjectionStatus],
        evidence: object,
    ) -> bool:
        if not (
            isinstance(evidence, dict)
            and evidence.get("contract_version") == 1
            and evidence.get("mode") == "DOWNLOAD"
            and isinstance(evidence.get("packages"), list)
        ):
            return False
        expected = {
            (mapping.skill_uuid, mapping.sc_version_number): mapping
            for mapping in expected_apply
            if mapping.corpus == "center"
        }
        observed: dict[tuple[object, object], str] = {}
        for raw in evidence["packages"]:
            if (
                not isinstance(raw, dict)
                or set(raw) != {"skill_uuid", "sc_version_number", "status"}
                or raw.get("status") not in {"READY", "PENDING", "UNAVAILABLE"}
            ):
                return False
            key = (raw.get("skill_uuid"), raw.get("sc_version_number"))
            if key in observed:
                return False
            observed[key] = str(raw["status"])
        if set(observed) != set(expected):
            return False
        counts = {
            "ready": sum(status == "READY" for status in observed.values()),
            "pending": sum(status == "PENDING" for status in observed.values()),
            "unavailable": sum(
                status == "UNAVAILABLE" for status in observed.values()
            ),
        }
        if any(evidence.get(name) != count for name, count in counts.items()):
            return False
        for key, mapping in expected.items():
            mapping_status = seen_apply.get(mapping)
            if mapping_status is None:
                return False
            content_status = observed[key]
            if (
                content_status == "PENDING"
                and mapping_status is not MappingProjectionStatus.PENDING
            ) or (
                content_status == "UNAVAILABLE"
                and mapping_status is not MappingProjectionStatus.DEGRADED
            ):
                return False
        return True

    async def _apply_pool_mappings(
        self,
        *,
        bot_id: str,
        owner_id: str,
        layout_engine: str,
        mappings: list[PoolSkillMapping],
        retired_mappings: list[PoolSkillMapping],
        source_layout: SkillMappingSourceLayout,
    ) -> RuntimeProjectionResult:
        try:
            contract_mappings = [*mappings, *retired_mappings]
            supported_versions: object = None
            if any(mapping.corpus == "center" for mapping in contract_mappings):
                probe = await self._pool_runtime.probe(
                    bot_id=bot_id,
                    user_id=owner_id,
                    engine=layout_engine,
                )
                supported_versions = probe.evidence.get(
                    "supported_mapping_contract_versions"
                )
                center_mount = probe.evidence.get("center_mount")
                if (
                    isinstance(center_mount, dict)
                    and center_mount.get("restart_required") is True
                    and (
                        not isinstance(supported_versions, list)
                        or MAPPING_CONTRACT_V3 not in supported_versions
                    )
                ):
                    return RuntimeProjectionResult.pending(
                        code="CENTER_RUNTIME_RESTART_REQUIRED",
                        reason="Bot 尚未加载 Skill Center 目录，请重启 Bot 后重试",
                    )
            try:
                contract = mapping_contract_for(contract_mappings, supported_versions)
            except ValueError:
                # The runtime never promised to honour the mapping version the
                # snapshot requires. That is the same permanent condition the
                # publish/verify rejection below classifies, so surfacing it as
                # an exception would only hand the retry loops a transient
                # error for something only an Engine upgrade can change.
                return self._unsupported_mapping_contract_result()
            raw_published = await self._pool_runtime.publish_mappings(
                bot_id=bot_id,
                user_id=owner_id,
                mappings=mappings,
                retired_mappings=retired_mappings,
                source_layout=source_layout,
                mapping_contract_version=contract,
                apply_mode=MappingApplyMode.BEST_EFFORT,
            )
            if self._mapping_contract_is_unsupported(raw_published):
                return self._unsupported_mapping_contract_result()
            raw_verified = await self._pool_runtime.verify_mappings(
                bot_id=bot_id,
                user_id=owner_id,
                mappings=mappings,
                retired_mappings=retired_mappings,
                source_layout=source_layout,
                mapping_contract_version=contract,
                apply_mode=MappingApplyMode.BEST_EFFORT,
            )
            if self._mapping_contract_is_unsupported(raw_verified):
                return self._unsupported_mapping_contract_result()
            published = self._publish_result(raw_published)
            verified = self._verification_result(raw_verified)
        except Exception as exc:
            # Wrap with the underlying cause class carried through, so the
            # projection layer can re-derive the recoverable/transient
            # classification from the real cause instead of trusting the
            # wrapper type for an arbitrary wrapped exception.
            raise SkillSetRuntimeReconcileError(
                cause_type=type(exc)
            ) from exc
        return self._mapping_result(
            mappings=mappings,
            published=published,
            verified=verified,
        )

    @staticmethod
    def _mapping_contract_is_unsupported(result: object) -> bool:
        return isinstance(
            result,
            (MappingPublishResult, MappingVerificationResult),
        ) and (
            result.reason is MappingResultReason.ENGINE_SKILL_MAPPING_UNSUPPORTED
        )

    @staticmethod
    def _unsupported_mapping_contract_result() -> RuntimeProjectionResult:
        return RuntimeProjectionResult(
            status=RuntimeProjectionStatus.DEGRADED,
            components={"skills": RuntimeProjectionStatus.DEGRADED},
            issues=(
                RuntimeProjectionIssue(
                    resource_type="RUNTIME",
                    code=ENGINE_SKILL_MAPPING_UNSUPPORTED_CODE,
                    reason="当前 Engine 版本不支持 Skill 逻辑映射，请升级后重试",
                    status=RuntimeProjectionStatus.DEGRADED,
                    retryable=False,
                    suggested_action="请升级当前 Engine 后重试。",
                ),
            ),
        )

    @staticmethod
    def _mapping_result(
        *,
        mappings: list[PoolSkillMapping],
        published: MappingPublishResult,
        verified: MappingVerificationResult,
    ) -> RuntimeProjectionResult:
        published_by_target = {item.target: item for item in published.items}
        verified_by_target = {item.target: item for item in verified.items}
        # Verify observes the filesystem after publish. Preserve a retryable
        # publish outage when verify can only observe the missing target.
        item_by_target = {
            target: (
                published_item
                if published_item.status is MappingProjectionStatus.PENDING
                else verified_by_target.get(target, published_item)
            )
            for target, published_item in published_by_target.items()
        }
        item_by_target.update(
            {
                target: verified_item
                for target, verified_item in verified_by_target.items()
                if target not in item_by_target
            }
        )
        issues: list[RuntimeProjectionIssue] = []
        mapping_by_name = {mapping.link_name: mapping for mapping in mappings}
        for item in item_by_target.values():
            if item.status is MappingProjectionStatus.CONVERGED:
                continue
            logical_name = item.target.rsplit("/", 1)[-1]
            mapping = mapping_by_name.get(logical_name)
            code, reason, suggested_action, observed, expected = (
                SkillRuntimeDelivery._mapping_message(item.code)
            )
            issues.append(
                RuntimeProjectionIssue(
                    resource_type="SKILL",
                    resource_id=None,
                    name=logical_name,
                    corpus=mapping.corpus.upper() if mapping is not None else None,
                    code=code,
                    reason=reason,
                    status=(
                        RuntimeProjectionStatus.PENDING
                        if item.status is MappingProjectionStatus.PENDING
                        else RuntimeProjectionStatus.DEGRADED
                    ),
                    retryable=item.retryable,
                    observed_entry_type=observed,
                    expected_entry_type=expected,
                    logical_location=f"active-skills/{logical_name}",
                    suggested_action=suggested_action,
                )
            )
        item_statuses = {item.status for item in item_by_target.values()}
        if not published.items:
            item_statuses.add(published.status)
        if not verified.items:
            item_statuses.add(verified.status)
        status = (
            RuntimeProjectionStatus.DEGRADED
            if MappingProjectionStatus.DEGRADED in item_statuses
            else (
                RuntimeProjectionStatus.PENDING
                if MappingProjectionStatus.PENDING in item_statuses
                else RuntimeProjectionStatus.CONVERGED
            )
        )
        if not issues and status is not RuntimeProjectionStatus.CONVERGED:
            issues.append(
                RuntimeProjectionIssue(
                    resource_type="RUNTIME",
                    code="SKILL_MAPPING_RUNTIME_UNAVAILABLE",
                    reason="Skill 运行环境当前不可连接，能力状态已保存但尚未同步",
                    status=status,
                    retryable=status is RuntimeProjectionStatus.PENDING,
                    suggested_action=(
                        "Bot 当前未完成运行时同步。请稍后再次保存能力集；若持续失败，"
                        "请联系管理员并提供错误详情。"
                    ),
                )
            )
        return RuntimeProjectionResult(
            status=status,
            components={"skills": status},
            issues=tuple(issues),
        )

    @staticmethod
    def _publish_result(value: object) -> MappingPublishResult:
        if isinstance(value, MappingPublishResult):
            return value
        return MappingPublishResult(
            published=bool(value),
            status=(
                MappingProjectionStatus.CONVERGED
                if value
                else MappingProjectionStatus.PENDING
            ),
        )

    @staticmethod
    def _verification_result(value: object) -> MappingVerificationResult:
        if isinstance(value, MappingVerificationResult):
            return value
        return MappingVerificationResult(
            valid=bool(value),
            status=(
                MappingProjectionStatus.CONVERGED
                if value
                else MappingProjectionStatus.PENDING
            ),
        )

    @staticmethod
    def _mapping_message(
        code: str | None,
    ) -> tuple[str, str, str, str | None, str | None]:
        messages = {
            "MANAGED_SOURCE_MISSING": (
                "MANAGED_SOURCE_MISSING",
                "Skill 的源文件已被删除或移动，平台已保留目标软链",
                "该技能的内容暂时不可用。请重新同步或重新添加该技能后，再保存能力集。",
                "DANGLING_SYMLINK",
                "SYMLINK",
            ),
            "UNMANAGED_ACTIVE_ENTRY_RETAINED": (
                "UNMANAGED_ACTIVE_ENTRY_RETAINED",
                "Bot 生效目录中存在同名实体目录，平台没有覆盖或删除该目录",
                "该技能已在 Bot 内被手动维护。为避免覆盖现有内容，平台没有替换它。"
                "请联系 Bot 管理员确认处理后，再保存能力集。",
                "DIRECTORY",
                "SYMLINK",
            ),
            "EXTERNAL_ACTIVE_ENTRY_RETAINED": (
                "EXTERNAL_ACTIVE_ENTRY_RETAINED",
                "同名软链指向平台管理目录之外，平台没有修改该软链",
                "该技能当前由其他配置管理，平台没有修改它。请联系 Bot 管理员确认"
                "是否交由平台管理后，再保存能力集。",
                "EXTERNAL_SYMLINK",
                "SYMLINK",
            ),
        }
        return messages.get(
            code or "",
            (
                code or "SKILL_MAPPING_DEGRADED",
                "Skill 运行时投影尚未完成",
                "部分技能未完成运行时同步。请稍后再次保存能力集；若持续失败，"
                "请联系管理员并提供错误详情。",
                None,
                None,
            ),
        )

    @staticmethod
    def _desired_skills(
        projection: RuntimeSkillProjection,
    ) -> list[dict[str, str | None]]:
        return [
            {
                "id": str(asset.skill_id),
                "name": asset.name,
                "git_path": asset.git_path,
                "skill_uuid": asset.skill_uuid,
                "sc_version_number": asset.sc_version_number,
            }
            for asset in projection.skill_assets
        ]


__all__ = [
    "SkillRuntimeDelivery",
    "is_recoverable_reconcile_failure",
    "is_recoverable_runtime_transport_failure",
    "summarize_recoverable_cause",
]
