"""Runtime projection for engines whose halves have separate endpoints."""

from __future__ import annotations

from collections.abc import Sequence

from agentclaw.community.core.devices.services.device_context import (
    DeviceConnectionUnavailableError,
    DeviceNotBoundError,
    DeviceOfflineError,
)
from agentclaw.community.core.skill_center.errors import (
    McpProjectionNotDispatchedError,
    SkillSetRuntimeReconcileError,
)
from agentclaw.community.core.skill_center.runtime_projection_contract import (
    EngineRuntimeProjection,
    ProjectionScope,
    ResolvedCapabilityPlan,
    ResolvedSkillPlan,
    RuntimeProjectionResult,
    RuntimeProjectionStatus,
    RuntimeServiceFactoryBoundary,
)
from agentclaw.community.core.skill_center.services.runtime_projections.skill_runtime_delivery import (
    SkillRuntimeDelivery,
    is_recoverable_reconcile_failure,
    is_recoverable_runtime_transport_failure,
    summarize_recoverable_cause,
)
from agentclaw.community.core.skills_pool.models import (
    PoolSkillMapping,
    RegisteredSkillAsset,
)
from agentclaw.community.log import get_logger


logger = get_logger()


class PerDomainRuntimeProjection(EngineRuntimeProjection):
    """Write each half of the projection to its own runtime endpoint.

    The contract every filesystem engine obeys: Skills reach the device as a
    symlink/mapping publish, MCPs as configuration delivery plus an allow-list
    declaration. The two are independent writes to independent endpoints, so
    re-sending the half a mutation did not touch costs a device round trip (or
    a Pool publish plus verify) to restate what is already there — which is
    what makes ``ProjectionScope``'s halves worth honouring here.
    """

    def __init__(
        self,
        *,
        skill_delivery: SkillRuntimeDelivery,
    ) -> None:
        self._skill_delivery = skill_delivery

    def validate_plan(
        self,
        *,
        skill_assets: Sequence[RegisteredSkillAsset],
        retired_mappings: Sequence[PoolSkillMapping] = (),
    ) -> None:
        """Accept every plan: these engines have the full Center contract.

        Not an oversight and not a stub. Center-corpus Skills reach a
        filesystem engine through the Skills Pool v3 mapping contract, which
        this projection publishes and verifies below, so there is nothing here
        to refuse. The method exists because *some* engine has to be able to
        say no — see ``WholeArtifactRuntimeProjection.validate_plan``.
        """

    async def apply(
        self,
        *,
        plan: ResolvedSkillPlan,
        scope: ProjectionScope,
        retired_mappings: Sequence[PoolSkillMapping] = (),
        service_factory: RuntimeServiceFactoryBoundary,
    ) -> RuntimeProjectionResult:
        """Write the halves ``scope`` declares, and only those.

        A mutation that changed one half has nothing to say to the other, and
        both halves are whole-snapshot writes: re-sending the unchanged one
        costs a round trip to restate what is already there.
        ``ProjectionScope.everything()`` sets both flags, so a caller with
        nothing to declare still projects both.

        ``retired_mappings`` overrides the Skill flag rather than trusting it:
        those retirements were computed from the actual before/after
        snapshots, so they are evidence that Skills moved. Skipping them would
        strand a published mapping the desired state no longer holds.
        """
        results: list[RuntimeProjectionResult] = []
        if scope.skills or retired_mappings:
            try:
                results.append(
                    await self._skill_delivery.deliver(
                        plan=plan,
                        retired_mappings=retired_mappings,
                        service_factory=service_factory,
                    )
                )
            except DeviceOfflineError:
                if str(plan.bot.get("bot_type") or "").lower() != "desktop":
                    logger.warning(
                        "[PerDomainRuntimeProjection] runtime device has no "
                        "active instance bot_id=%s engine=%s bot_type=%s",
                        plan.bot_id,
                        plan.engine,
                        plan.bot.get("bot_type"),
                    )
                    results.append(
                        RuntimeProjectionResult.pending(
                            code="SKILL_RUNTIME_UNAVAILABLE",
                            reason="Skill 运行环境当前不可连接，能力状态已保存但尚未同步",
                        )
                    )
                else:
                    log = (
                        logger.info
                        if str(plan.bot.get("status") or "").upper() == "OFFLINE"
                        else logger.warning
                    )
                    log(
                        "[PerDomainRuntimeProjection] Desktop device offline "
                        "bot_id=%s engine=%s db_status=%s",
                        plan.bot_id,
                        plan.engine,
                        plan.bot.get("status"),
                    )
                    results.append(
                        RuntimeProjectionResult.pending(
                            code="DESKTOP_DEVICE_OFFLINE",
                            reason="Desktop 设备当前离线，能力状态已保存，将在设备上线后自动同步",
                            suggested_action="请启动或重新连接 Desktop 客户端。",
                        )
                    )
            except (DeviceConnectionUnavailableError, DeviceNotBoundError):
                logger.warning(
                    "[PerDomainRuntimeProjection] transient device connection "
                    "failure bot_id=%s engine=%s",
                    plan.bot_id,
                    plan.engine,
                )
                results.append(
                    RuntimeProjectionResult.pending(
                        code="SKILL_RUNTIME_UNAVAILABLE",
                        reason="Skill 运行环境当前不可连接，能力状态已保存但尚未同步",
                    )
                )
            except SkillSetRuntimeReconcileError as exc:
                # The delivery boundary wraps WHATEVER the underlying runtime
                # call raised, so the wrapper type alone classifies nothing:
                # a programming error reaches this handler exactly like a
                # transient publish/verify outage does. Re-derive the verdict
                # from the underlying cause carried on the wrap instead.
                # Only the classified recoverable causes (an adapter timeout,
                # a transient adapter HTTP status, a device-resolution
                # connection failure) degrade to the one-line WARNING: the
                # caller retries at the next batch against the same pending
                # outcome below, and one poorly converged nightly batch must
                # not become a fleet-wide ERROR storm that displaces real
                # faults in the error counters. Every other wrapped cause —
                # programming errors like TypeError, and any unclassified or
                # unchained wrap — keeps the fail-closed ERROR handler with
                # its full traceback here, so unexpected faults stay
                # diagnosable in the error counters.
                cause_name = (
                    type(exc.__cause__).__name__
                    if exc.__cause__ is not None
                    else "unknown"
                )
                # The recoverable-cause path below fires only when an exception
                # actually escapes the runtime's own swallow boundaries and
                # reaches this wrap: the production-bound ``SkillsPoolRuntime``
                # swallows a recoverable adapter 5xx/timeout into a PENDING
                # publish/verify result before it can propagate, so a
                # recoverable failure converges as PENDING without ever reaching
                # this handler (see the real-runtime reproduction in the
                # degrade suite). That keeps the WARNING downgrade a defensive
                # guard for the rare escape, not the per-batch storm reducer.
                if is_recoverable_reconcile_failure(exc):
                    # One recoverable failure per batch is a WARNING: the next
                    # batch retries the same pending mappings against the same
                    # pending result below, so a single poorly converged batch
                    # must not become a fleet-wide ERROR storm. The per-batch
                    # WARNING line carries bot_id/engine/cause plus a
                    # structured non-secret cause detail, so a SUSTAINED
                    # WARNING rate per bot_id/engine is the observable for a
                    # recoverable failure that stops converging (a chronic
                    # 503/500 downstream, or a device that never comes back):
                    # surface it with an alert on that stream, not by replaying
                    # the error-level traceback every batch. The message keeps
                    # the historical ``skill projection unavailable`` prefix so
                    # the existing alert grouping keyed on that message keeps
                    # matching, only at a corrected level; an unexpected cause
                    # keeps the fail-closed ERROR branch below and is always
                    # counted at error level. The cause detail is built by
                    # ``summarize_recoverable_cause`` so the adapter HTTP
                    # status error's response body — which a validation
                    # response can echo with a short-lived signed URL (see
                    # ``skills_pool/runtime.py:124-129``) — is never replayed
                    # in the warning text; only the class name and numeric
                    # status are preserved.
                    cause_msg = summarize_recoverable_cause(exc.__cause__)
                    logger.warning(
                        "[PerDomainRuntimeProjection] skill projection "
                        "unavailable, reconcile failed, will converge at the "
                        "next batch bot_id=%s engine=%s cause=%s msg=%s",
                        plan.bot_id,
                        plan.engine,
                        cause_name,
                        cause_msg,
                    )
                else:
                    # Byte-for-byte the baseline catch-all message: the observed
                    # ``skill projection unavailable bot_id=... engine=...``
                    # storm the error-counter family aggregates on came from the
                    # broad ``except Exception``, and an unexpected wrapped
                    # cause is the same fail-closed ERROR that branch produced —
                    # so the message keeps that exact signature (no appended
                    # ``reconcile failed with an unexpected cause ... cause=``
                    # suffix) and the alert grouping keyed on it stays unified
                    # across both fail-closed ERROR branches instead of
                    # splitting the family by which handler caught the escape.
                    # The chained ``__cause__`` (type, message, full traceback)
                    # is preserved by ``logger.exception`` so a programming
                    # error stays diagnosable and counted at error level. The
                    # classified-recoverable subset above is the only wrapped
                    # path that leaves the error stream.
                    logger.exception(
                        "[PerDomainRuntimeProjection] skill projection "
                        "unavailable bot_id=%s engine=%s",
                        plan.bot_id,
                        plan.engine,
                    )
                results.append(
                    RuntimeProjectionResult.pending(
                        code="SKILL_RUNTIME_UNAVAILABLE",
                        reason="Skill 运行环境当前不可连接，能力状态已保存但尚未同步",
                        delivery_uncertain=True,
                    )
                )
            except Exception as exc:
                # Defensive guard for an escape that bypasses BOTH the
                # delivery boundary's own swallow+wrap layers: an exception
                # that leaves ``deliver`` WITHOUT a
                # ``SkillSetRuntimeReconcileError`` wrap (handled above) and
                # is not one of the device-resolution errors handled above
                # this block. The production-bound ``SkillsPoolRuntime`` does
                # not produce such an escape for a recoverable adapter
                # timeout/5xx — it swallows those into a PENDING result
                # inside ``publish_mappings``/``verify_mappings``/``probe``
                # before they can propagate (see the real-runtime routing
                # case in the degrade suite) — so the recoverable downgrade
                # here is a guard for the routes/escapes that do NOT swallow:
                # a delivery route that raises its transport call directly
                # (the legacy device-sync route), a future adapter that stops
                # swallowing, or a contract/response builder raising below the
                # reconcile wrap. The production-realistic escape the catch-all
                # DOES see is a generic ``ConnInfoBuildError`` raised by
                # ``resolve_for_bot`` BEFORE the boundary's runtime ``try``:
                # the dedicated handlers above only match the offline /
                # connection / not-bound subclasses, so a base-class build
                # failure falls through to here, and ``is_recoverable_runtime_transport_failure``
                # re-derives the verdict from the underlying failure the
                # builder chained as ``__cause__`` — a downstream info call
                # that failed on a recoverable adapter transport is the same
                # one-batch WARNING as a direct transport escape. For those, a
                # classified recoverable transport failure (an adapter request
                # deadline, or a transient adapter HTTP status, including one
                # chained under a conn-info build failure) is the same one-batch
                # WARNING as the wrapped branch above — the next batch retries
                # the same pending mapping, so a single poorly converged batch
                # must not become a fleet-wide ERROR storm that displaces real
                # faults in the error counters — and the message keeps the
                # historical ``skill projection unavailable`` prefix so the
                # alert grouping keyed on that message keeps matching the
                # recoverable stream. Every other exception — programming
                # errors, hard 4xx adapter rejections, endpoint-not-found, and
                # anything unclassified — keeps the fail-closed
                # ``logger.exception`` below so the full traceback stays
                # diagnosable and the historical ``skill projection
                # unavailable`` ERROR signature is preserved byte-for-byte for
                # an unexpected cause (only the classified recoverable failure
                # leaves the error stream).
                if is_recoverable_runtime_transport_failure(exc):
                    # Report the underlying cause type when the recoverable
                    # failure is chained under a wrapper (a generic
                    # ``ConnInfoBuildError`` from ``resolve_for_bot`` whose
                    # ``__cause__`` is the real adapter transport failure),
                    # so the WARNING identifies the transport failure the
                    # classifier re-derived the verdict from — the same way the
                    # wrapped branch reports ``type(exc.__cause__)``. A direct
                    # transport escape carries no ``__cause__`` and reports its
                    # own type.
                    cause_name = (
                        type(exc.__cause__).__name__
                        if exc.__cause__ is not None
                        else type(exc).__name__
                    )
                    logger.warning(
                        "[PerDomainRuntimeProjection] skill projection "
                        "unavailable, transient runtime failure, will "
                        "converge at the next batch bot_id=%s engine=%s "
                        "cause=%s msg=%s",
                        plan.bot_id,
                        plan.engine,
                        cause_name,
                        # Same non-secret cause detail as the wrapped branch:
                        # ``summarize_recoverable_cause`` unwraps a
                        # ``ConnInfoBuildError`` (whose own message embeds the
                        # underlying error's ``str()``, including an adapter
                        # response body that may carry a short-lived signed
                        # URL) to its chained ``__cause__``, then reports only
                        # the class name and numeric HTTP status — mirroring the
                        # ``skills_pool/runtime.py:124-129`` guard against
                        # replaying validation response bodies.
                        summarize_recoverable_cause(exc),
                    )
                else:
                    logger.exception(
                        "[PerDomainRuntimeProjection] skill projection "
                        "unavailable bot_id=%s engine=%s",
                        plan.bot_id,
                        plan.engine,
                    )
                results.append(
                    RuntimeProjectionResult.pending(
                        code="SKILL_RUNTIME_UNAVAILABLE",
                        reason="Skill 运行环境当前不可连接，能力状态已保存但尚未同步",
                        delivery_uncertain=True,
                    )
                )
        else:
            logger.info(
                "[PerDomainRuntimeProjection] Skill projection skipped, scope "
                "declares no Skill change: bot_id=%s, engine=%s",
                plan.bot_id,
                plan.engine,
            )
            results.append(
                RuntimeProjectionResult.skipped(reason="SKILL_SCOPE_UNCHANGED")
            )
        if scope.mcp:
            if not isinstance(plan, ResolvedCapabilityPlan):
                results.append(
                    RuntimeProjectionResult.pending(
                        code="MCP_RUNTIME_PLAN_UNAVAILABLE",
                        reason="MCP 运行时配置暂不可用，能力状态已保存但尚未同步",
                    )
                )
            else:
                try:
                    results.append(
                        await self._apply_mcp_projection(plan=plan, scope=scope)
                    )
                except (
                    DeviceNotBoundError, DeviceOfflineError, DeviceConnectionUnavailableError,
                    McpProjectionNotDispatchedError,
                ):
                    results.append(
                        RuntimeProjectionResult.pending(
                            code="MCP_RUNTIME_UNAVAILABLE",
                            reason="MCP 运行环境当前不可连接，能力状态已保存但尚未同步",
                        )
                    )
                except Exception:
                    logger.exception(
                        "[PerDomainRuntimeProjection] MCP projection unavailable "
                        "bot_id=%s engine=%s",
                        plan.bot_id,
                        plan.engine,
                    )
                    results.append(
                        RuntimeProjectionResult.pending(
                            code="MCP_RUNTIME_UNAVAILABLE",
                            reason="MCP 运行环境当前不可连接，能力状态已保存但尚未同步",
                            delivery_uncertain=True,
                        )
                    )
        else:
            logger.info(
                "[PerDomainRuntimeProjection] MCP projection skipped, scope "
                "declares no MCP change: bot_id=%s, engine=%s",
                plan.bot_id,
                plan.engine,
            )
            results.append(
                RuntimeProjectionResult.skipped(reason="MCP_SCOPE_UNCHANGED")
            )
        return RuntimeProjectionResult.combine(*results)

    async def _apply_mcp_projection(
        self,
        *,
        plan: ResolvedCapabilityPlan,
        scope: ProjectionScope,
    ) -> RuntimeProjectionResult:
        codes = set(plan.projection.mcp_server_codes)
        # Explicit retirements survive a full baseline, unless the final
        # effective state still supplies the code.
        released = scope.released_mcp - codes
        if scope.claim_all_mcp:
            claimed = frozenset(codes)
        else:
            # A guard, never a source. ``claimed`` cannot grow past what the
            # mutation declared, so a single-MCP add stays a single device
            # write. ``- codes`` stops a release from deleting a code the
            # default policy or a Skill dependency still supplies without any
            # Set claiming it.
            claimed = scope.claimed_mcp & codes
            claimed = claimed | (scope.updated_mcp & codes)
            if claimed != scope.claimed_mcp or released != scope.released_mcp:
                logger.info(
                    "[PerDomainRuntimeProjection] MCP scope guarded against the "
                    "projected set: bot_id=%s, claimed %s->%s, released %s->%s",
                    plan.bot_id,
                    sorted(scope.claimed_mcp),
                    sorted(claimed),
                    sorted(scope.released_mcp),
                    sorted(released),
                )
        # One call, not two: how many device writes an MCP projection takes,
        # and in what order, is decided by the service that owns device
        # resolution. See ``SkillSetService.project_mcps``.
        if not await plan.service.project_mcps(
            claimed=claimed, released=released, declared=codes
        ):
            return RuntimeProjectionResult.pending(
                code="MCP_RUNTIME_UNAVAILABLE",
                reason="MCP 运行环境当前不可连接，能力状态已保存但尚未同步",
                delivery_uncertain=True,
            )
        return RuntimeProjectionResult(
            status=RuntimeProjectionStatus.CONVERGED,
            components={"mcp": RuntimeProjectionStatus.CONVERGED},
            delivered_mcp_codes=claimed,
        )


__all__ = ["PerDomainRuntimeProjection"]
