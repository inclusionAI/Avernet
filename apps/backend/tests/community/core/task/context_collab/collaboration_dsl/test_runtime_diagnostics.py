"""Payload-free DSL diagnostics with native SQL/Host and external-port doubles."""

from dataclasses import replace
from datetime import datetime, timezone
import json
import logging
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from agentclaw.community.core.bot_management.addressing import (
    BotAddressResolverProtocol,
)
from agentclaw.community.core.bot_management.errors import (
    BotAddressNotFoundError,
    BotLookupAmbiguousError,
)
from agentclaw.community.core.skills_pool.models import (
    SkillMappingSourceLayout,
    MappingVerificationResult,
    MappingProjectionStatus,
)
from agentclaw.community.core.skills_pool.types import (
    BotSkillLayoutScope,
    BotSkillLayoutState,
    SkillLayout,
    SkillLayoutPhase,
)
from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScope,
    CollaborationHostNotReady,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.runtime_logging import runtime_span
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.candidates import (
    HostCandidates,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.platform_auto import (
    PlatformAutoService,
)
from .fixtures import inline, options, TEST_BINDING
from .host_fixtures import production as production, upload, report


def entries(caplog, marker, *, new_chain=False):
    result = []
    for record in caplog.records:
        if record.name != "start":
            continue
        message = record.getMessage()
        if marker not in message:
            continue
        error = "CONTEXT_COLLAB_NEW_ERROR, " if new_chain else "CONTEXT_COLLAB_ERROR, "
        normal = "CONTEXT_COLLAB_NEW， " if new_chain else "CONTEXT_COLLAB， "
        assert message.startswith(
            error if record.levelno >= logging.WARNING else normal
        )
        result.append((message, json.loads(message.split("fields=", 1)[1])))
    assert result, marker
    return result


async def admit(h, selection=None):
    profile = await h.facade.create_product_profile(
        "diagnostics",
        "",
        collaboration=selection or options(params={"max_rollout_num": 1}),
    )
    return await h.facade.create_product_collet(
        profile.id, "private task contents", candidate_scope_binding=TEST_BINDING
    )


@pytest.mark.parametrize(
    "phase,expected",
    [
        (None, SkillMappingSourceLayout.LEGACY),
        (SkillLayoutPhase.LEGACY_ACTIVE, SkillMappingSourceLayout.LEGACY),
        (SkillLayoutPhase.POOL_PREPARING, SkillMappingSourceLayout.LEGACY),
        (SkillLayoutPhase.POOL_ACTIVE, SkillMappingSourceLayout.POOL),
    ],
)
def test_verify_candidate_uses_own_layout(production, phase, expected):
    h = production
    scope = BotSkillLayoutScope("pre", "entity-bot-a", "bot-a")
    if phase is not None:
        h.pool_layouts.get.side_effect = None
        h.pool_layouts.get.return_value = replace(
            BotSkillLayoutState.legacy_default(scope), persisted=True, phase=phase,
            active_layout=SkillLayout.POOL if phase is SkillLayoutPhase.POOL_ACTIVE else SkillLayout.LEGACY,
        )
    h.candidates.check_skills("bot-a", h.settings.skills.for_task(False))
    h.pool_layouts.get.assert_called_once_with(scope)
    h.mappings.verify_mappings.assert_awaited_once()
    assert h.mappings.verify_mappings.await_args.kwargs["source_layout"] is expected


def test_layout_cutover_and_read_errors_do_not_guess_paths(production):
    h = production
    h.pool_layouts.get.side_effect = lambda scope: replace(
        BotSkillLayoutState.legacy_default(scope),
        phase=SkillLayoutPhase.POOL_ACTIVATING_PRE_CUTOVER,
    )
    with pytest.raises(Invalid, match="transition"):
        h.candidates.check_skills("bot-a", h.settings.skills.for_task(False))
    h.pool_layouts.get.side_effect = RuntimeError("layout unavailable")
    with pytest.raises(RuntimeError, match="layout unavailable"):
        h.candidates.check_skills("bot-a", h.settings.skills.for_task(False))
    h.mappings.verify_mappings.assert_not_awaited()


def test_missing_sources_are_not_retried_against_another_layout(production):
    h = production
    h.mappings.verify_mappings.return_value = MappingVerificationResult(
        False, MappingProjectionStatus.CONVERGED
    )
    with pytest.raises(Invalid, match="not verified"):
        h.candidates.check_skills("bot-a", h.settings.skills.for_task(False))
    h.mappings.verify_mappings.assert_awaited_once()


def test_candidate_address_rejections_are_not_silently_skipped(production, caplog):
    h = production
    addresses = Mock(spec=BotAddressResolverProtocol)
    addresses.resolve.side_effect = [
        BotAddressNotFoundError("private endpoint"),
        BotLookupAmbiguousError("private provider reply"),
        h.candidates.addresses.resolve(bot_id="bot-c", allow_unique_bot_id=True),
    ]
    candidates = HostCandidates(
        addresses, h.discovery, h.reader, h.mappings, h.pool_layouts
    )
    with caplog.at_level(logging.INFO, logger="start"):
        with runtime_span("test.drive", collet_id=7501, operation_id="op-a"):
            assert candidates.eligible(
                CandidateScope("allowlist", ("bot-a", "bot-b", "bot-c")),
                "private objective",
                [],
            ) == ["bot-c"]
    rejected = entries(caplog, "dsl.candidate.rejected")
    assert [fields["reason"] for _, fields in rejected] == [
        "bot_address_not_found",
        "bot_address_ambiguous",
    ]
    assert all(
        fields["collet_id"] == 7501 and fields["operation_id"] == "op-a"
        for _, fields in rejected
    )
    summary = entries(caplog, "dsl.candidates.summary")[0][1]
    assert (
        summary["candidate_count"],
        summary["checked_count"],
        summary["rejected_count"],
        summary["eligible_count"],
    ) == (3, 3, 2, 1)
    assert "private" not in caplog.text
    h.discovery.search_by_keyword.assert_not_called()


@pytest.mark.parametrize(
    "problem,reason",
    [
        ("missing", "missing_active_skill"),
        ("ambiguous", "ambiguous_active_skill"),
        ("historical", "historical_skill_mismatch"),
        ("mapping", "runtime_mapping_unverified"),
        ("mapping-shape", "runtime_mapping_unverified"),
        ("timeout", "skill_check_timeout"),
        ("probe", "skill_or_runtime_check_failed"),
    ],
)
def test_skill_rejections_identify_bot_and_safe_reason(
    production, caplog, problem, reason
):
    h = production
    assets = h.reader.active_capabilities.return_value.skills
    bindings = h.settings.skills.for_task(False)
    if problem == "missing":
        h.reader.active_capabilities.return_value = NS(skills=())
    elif problem == "ambiguous":
        h.reader.active_capabilities.return_value = NS(
            skills=(*assets, replace(assets[0], skill_id=999))
        )
    elif problem == "historical":
        bindings = [
            {
                **bindings[0],
                "skill_ref": "center://private-source",
                "skill_version": "99",
            }
        ]
    elif problem == "mapping":
        h.mappings.verify_mappings.return_value = MappingVerificationResult(
            False, MappingProjectionStatus.DEGRADED
        )
    elif problem == "mapping-shape":
        h.mappings.verify_mappings.return_value = NS(
            valid=False, status="private invalid projection"
        )
    elif problem == "timeout":
        h.mappings.probe.side_effect = TimeoutError("private credential")
    elif problem == "probe":
        h.mappings.probe.side_effect = ValueError("private probe evidence")
    with caplog.at_level(logging.INFO, logger="start"):
        with runtime_span("test.drive", collet_id=7501, operation_id="op-skills"):
            with pytest.raises(Invalid, match="no candidate"):
                h.candidates.eligible(
                    CandidateScope("allowlist", ("bot-a",)), "private goal", bindings
                )
    rejections = entries(caplog, "dsl.candidate.")
    assert any(
        fields.get("reason") == reason and fields.get("bot_id") == "bot-a"
        for _, fields in rejections
    )
    assert all(
        fields["collet_id"] == 7501 and fields["operation_id"] == "op-skills"
        for _, fields in rejections
    )
    if problem == "mapping":
        fields = entries(caplog, "dsl.candidate.skill_rejected")[0][1]
        assert fields["mapping_status"] == "DEGRADED" and fields["valid"] is False
    if problem == "probe":
        assert "state=failed" in entries(caplog, "dsl.candidate.runtime_probe")[-1][0]
    assert "private" not in caplog.text
    assert not h.providers.sent


def test_exhausted_candidate_budget_is_explicit(production, caplog, monkeypatch):
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_host import (
        candidates,
    )

    h = production
    ticks = iter((1, 22))
    monkeypatch.setattr(candidates, "time", NS(monotonic=lambda: next(ticks)))
    with caplog.at_level(logging.INFO, logger="start"):
        with pytest.raises(Invalid):
            h.candidates.eligible(
                CandidateScope("allowlist", ("bot-a",)), "private goal", []
            )
    assert (
        entries(caplog, "dsl.candidates.budget_exhausted")[0][1]["reason"]
        == "candidate_time_budget_exhausted"
    )
    summary = entries(caplog, "dsl.candidates.summary")[0][1]
    assert summary["budget_exhausted"] is True and summary["checked_count"] == 0
    h.reader.active_capabilities.assert_not_called()


@pytest.mark.asyncio
async def test_platform_auto_uses_new_logging_and_skips_skill_admission(
    production, caplog
):
    h = production
    collet = await admit(h)
    h.reader.active_capabilities.return_value = NS(skills=())
    auto = PlatformAutoService(h.dsl, NS(predict=AsyncMock()))
    try:
        with caplog.at_level(logging.INFO, logger="start"):
            await auto.recover_due(datetime.now(timezone.utc), 10)
            await auto.drain()
    finally:
        await auto.shutdown()
    entries(caplog, "PlatformAutoService.recover_due", new_chain=True)
    message, fields = entries(caplog, "dsl.worker.operation", new_chain=True)[0]
    assert fields["collet_id"] == collet.id and fields["operation_id"]
    assert not any(
        "dsl.candidate.skill_rejected" in record.getMessage()
        for record in caplog.records
        if record.name == "start"
    )
    h.reader.active_capabilities.assert_not_called()
    assert h.providers.sent
    assert "private task contents" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "problem,reason",
    [
        ("empty", "empty_candidate_scope"),
        ("sender", "no_worker_distinct_from_sender"),
        ("count", "insufficient_eligible_bots"),
    ],
)
async def test_scope_and_sender_failures_have_distinct_diagnostics(
    production, caplog, problem, reason
):
    h = production
    selection = options(
        "open_discuss",
        {"discussion_mode": "single", "min_participants": 2, "max_participants": 2},
    )
    collet = await admit(h, selection)
    h.candidate_hook.scope = CandidateScope(
        "allowlist",
        ()
        if problem == "empty"
        else (("sender",) if problem == "sender" else ("bot-a",)),
    )
    with caplog.at_level(logging.INFO, logger="start"):
        with pytest.raises((Invalid, CollaborationHostNotReady)):
            await h.dsl.worker.drive(collet.id, h.actor)
    failures = [
        record.getMessage()
        for record in caplog.records
        if record.name == "start" and record.levelno >= logging.ERROR
    ]
    assert any(
        f'"reason": "{reason}"' in message and f'"collet_id": {collet.id}' in message
        for message in failures
    )
    if problem == "sender":
        assert (
            entries(caplog, "dsl.candidate.sender_excluded")[0][1]["bot_id"] == "sender"
        )
    assert not h.providers.sent
    h.discovery.search_by_keyword.assert_not_called()


@pytest.mark.asyncio
async def test_group_preparation_logs_missing_credential_before_any_provider_mutation(
    production, caplog
):
    h = production
    collet = await admit(
        h,
        options(
            "open_discuss",
            {"discussion_mode": "group", "min_participants": 1, "max_participants": 1},
        ),
    )
    # Credential disappears between read-only preflight and create preparation.
    h.host.groups.tokens.get_token.side_effect = ["test-participant-token", ""]
    with caplog.at_level(logging.INFO, logger="start"):
        with pytest.raises(CollaborationHostNotReady):
            await h.dsl.worker.drive(collet.id, h.actor)
    fields = entries(caplog, "dsl.group.unavailable")[0][1]
    assert fields["reason"] == "bcs_credential_unavailable"
    assert fields["collet_id"] == collet.id and fields["operation_id"]
    message, fields = entries(caplog, "dsl.group.prepare state=failed")[0]
    assert fields["phase"] == "group_preparation"
    assert "error_type=ContextCollabValidationError" in message
    assert not h.providers.groups and not h.providers.sent
    assert "test-participant-token" not in caplog.text


@pytest.mark.asyncio
async def test_unknown_send_keeps_original_operation_and_redacts_provider_exception(
    production, caplog
):
    h = production
    collet = await admit(h, inline('single(candidates=["bot-a"])'))
    delivery = Mock(spec=OpenApiBotDeliveryPort)
    delivery.send_message = AsyncMock(
        side_effect=TimeoutError("private bearer and provider body")
    )
    delivery.get_run = AsyncMock(return_value={})
    h.host.delivery = delivery
    with caplog.at_level(logging.ERROR, logger="start"):
        with pytest.raises(TimeoutError):
            await h.dsl.worker.drive(collet.id, h.actor)
    message, fields = entries(caplog, "dsl.worker.execute state=failed")[0]
    assert fields["phase"] == "execute" and fields["collet_id"] == collet.id
    assert fields["operation_id"] and fields["bot_id"] == "bot-a"
    assert "error_type=TimeoutError" in message and "private" not in caplog.text
    state = h.storage.read(collet.id, h.actor)
    dispatch = next(iter(state.dispatches.values()))
    assert dispatch["members"]["bot-a"]["status"] == "UNKNOWN"
    await h.dsl.worker.drive(collet.id, h.actor)
    delivery.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_successful_plan_dispatch_report_and_evidence_have_entry_and_return_spans(
    production, caplog
):
    h = production
    with caplog.at_level(logging.INFO, logger="start"):
        collet = await admit(h)
        await h.dsl.worker.drive(collet.id, h.actor)
        state = h.storage.read(collet.id, h.actor)
        dispatch = next(
            d for d in state.dispatches.values() if d["status"] == "RUNNING"
        )
        bot = next(iter(dispatch["members"]))
        artifact = await upload(
            h, collet, dispatch, bot, content="private artifact body"
        )
        await report(
            h, collet, dispatch, bot, "report_final", {"artifacts": [artifact]}
        )
    for marker in (
        "dsl.worker.operation",
        "ProductionCollaborationHost.execute",
        "dsl.decision.decide",
        "TaskBridge.invoke",
        "HostArtifacts.put",
        "HostEvidence.verify",
    ):
        logs = entries(caplog, marker)
        assert any("state=entered" in message for message, _ in logs)
        assert any("state=returned" in message for message, _ in logs)
    assert entries(caplog, "dsl.collet.activated")[0][1]["collet_id"] == collet.id
    assert "private task contents" not in caplog.text
    assert "private artifact body" not in caplog.text
    assert "test-participant-token" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,marker",
    [
        ("COMPLETED", "dsl.decision.invalid_reply"),
        ("FAILED", "dsl.decision.provider_failed"),
    ],
)
async def test_handled_decision_failures_log_no_raw_reply(
    production, caplog, status, marker
):
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.decisions import (
        BotDecisions,
    )

    h = production
    collet = await admit(h, inline('single(candidates=["bot-a"])'))
    delivery = Mock(spec=OpenApiBotDeliveryPort)
    delivery.send_message = AsyncMock(
        return_value=NS(run_id="run-plan", session_id="session-plan")
    )
    delivery.get_run = AsyncMock(
        return_value={"status": status, "result": "private malformed model output"}
    )
    decisions = BotDecisions(delivery, h.candidates, h.journal)
    operation = "e" * 32
    with caplog.at_level(logging.INFO, logger="start"):
        result = await decisions.decide(
            operation,
            "plan",
            {
                "objective": "private goal",
                "previous_results": [],
                "artifacts": [],
                "allowed_modes": ["single"],
                "allowed_bots": ["bot-a"],
            },
            ["bot-a"],
            collet_id=collet.id,
        )
    assert result == {"status": "FAILED", "confirmed": True}
    fields = entries(caplog, marker)[0][1]
    assert fields["collet_id"] == collet.id and fields["operation_id"] == operation
    assert h.journal.get(operation, collet.id)["result"] == result
    delivery.send_message.assert_awaited_once()
    assert "private" not in caplog.text


@pytest.mark.asyncio
async def test_missing_planning_decision_pool_fails_closed(production, caplog):
    h = production
    collet = await admit(h, inline('single(candidates=["bot-a"])'))
    with caplog.at_level(logging.INFO, logger="start"):
        with pytest.raises(CollaborationHostNotReady):
            await h.host.decisions.decide(
                "d" * 32,
                "plan",
                {
                    "objective": "private goal",
                    "previous_results": [],
                    "artifacts": [],
                    "allowed_modes": ["single"],
                    "allowed_bots": ["bot-a"],
                },
                [],
                collet_id=collet.id,
            )
    fields = entries(caplog, "dsl.decision.unavailable")[0][1]
    assert fields["reason"] == "no_planning_decision_bot"
    assert fields["candidate_count"] == 0
    assert fields["phase"] == "decision_preparation"
    assert not h.providers.sent
    assert "private" not in caplog.text

def test_candidate_summary_counts_aliases_without_duplicating_workers(
    production, caplog
):
    h = production
    with caplog.at_level(logging.INFO, logger="start"):
        assert h.candidates.eligible(
            CandidateScope("allowlist", ("bot-a", "bot-a:entity-bot-a")),
            "private goal",
            [],
        ) == ["bot-a"]
    fields = entries(caplog, "dsl.candidates.summary")[0][1]
    assert fields["candidate_count"] == fields["checked_count"] == 2
    assert fields["eligible_count"] == fields["duplicate_count"] == 1


@pytest.mark.asyncio
async def test_unverified_frozen_candidates_are_distinguished_from_empty_pool(
    production, caplog
):
    h = production
    collet = await admit(h, inline('single(candidates=["bot-a", "bot-b"])'))
    snapshot = h.reader.active_capabilities.return_value
    h.reader.active_capabilities.side_effect = lambda **args: (
        snapshot if args["bot_id"] == "bot-c" else NS(skills=())
    )
    with caplog.at_level(logging.INFO, logger="start"):
        with pytest.raises(CollaborationHostNotReady):
            await h.dsl.worker.drive(collet.id, h.actor)
    summary = entries(caplog, "dsl.candidates.summary")[0][1]
    assert summary["eligible_count"] == 1 and summary["rejected_count"] == 2
    fields = entries(caplog, "dsl.candidates.unavailable")[0][1]
    assert fields["reason"] == "no_eligible_frozen_candidate"
    assert not h.providers.sent
