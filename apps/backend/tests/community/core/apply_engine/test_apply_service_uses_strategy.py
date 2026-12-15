"""The apply service runs every apply through the family's delivery strategy (W8).

Real repositories on SQLite, an inline queue, fakes for the ports — the same
shape as the lifecycle suite — so what is asserted is the service's own
behaviour: which phase table it walks, which ports it hands the registry, and
that the strategy's closing step runs once and lands on the report.
"""

from __future__ import annotations

from tests.community.core.apply_engine._capability_facts import materialiser_ports

from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agentclaw.community.core.bot_config_manifest.bot_config_manifest_service_protocol import (
    MANIFEST_STATE,
)
from agentclaw.community.core.apply_engine.delivery import (
    ArcaDelivery,
    DeliveryStrategyFactory,
    EngineFamily,
    TeclawDeliveryMode,
    TeclawDeviceDelivery,
    TeclawPlatformDelivery,
    family_from_engine_test,
)
from agentclaw.community.core.apply_engine import triggers
from agentclaw.community.core.apply_engine.order import ApplyPhase
from agentclaw.community.core.apply_engine.outcomes import ApplyStatus
from agentclaw.community.core.apply_engine.repository.apply_models import (  # noqa: F401
    BotConfigManifestApplyLockModel,
    BotConfigManifestApplyModel,
)
from agentclaw.community.core.bot_config_manifest.repository.models import (  # noqa: F401
    BotConfigManifestModel,
)
from agentclaw.community.core.apply_engine.run.service import (
    ApplyRunService,
)
from agentclaw.community.core.repository.implementations.bot.config_manifest_apply import (
    BotConfigManifestApplyLockRepository,
    BotConfigManifestApplyRepository,
)
from agentclaw.community.core.skill_center.capability_projection_reconcile import (
    CapabilityProjectionRetry,
)
from agentclaw.community.core.skills_pool.models import PoolSkillMapping
from agentclaw.community.core.skill_center.runtime_projection_contract import (
    RuntimeProjectionResult,
    RuntimeProjectionStatus,
)

from ._empty_cli_tools import EmptyCliTools
from ._fakes import (
    resource_rows_for,
    manifest_compilers,
    FakeActivationService,
    FakeCapabilityReader,
    FakeIdentityService,
    FakeManifestContent,
    FakeMcpAuth,
    FakeMcpConfigService,
    FakeResourceFileService,
    FakeSkillUploadService,
    FakeStartupScriptService,
    device_port_bundle,
    no_redeliver,
    real_validator,
    teclaw_engine_test,
)

_ENTITY = "u_owner"
_BOT = "b_teclaw"
#: Names one MCP server. Every other category remains unmanaged.
_DOCUMENT = "schema_version: 1\nmanifest:\n  mcp:\n    - server_code: github\n"
_TECLAW_BOT = {
    "bot_id": _BOT,
    "owner_id": _ENTITY,
    "entity_id": _ENTITY,
    "active_engine": "teclaw",
    "bot_type": "personal",
    "status": "ACTIVE",
    "binding_id": 7,
}
_ARCA_BOT = {**_TECLAW_BOT, "bot_id": "b_arca", "active_engine": "claude_code"}


class _Db:
    def __init__(self, engine):
        self._factory = sessionmaker(bind=engine, autoflush=False)

    @contextmanager
    def orm_session(self):
        db = self._factory()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()


class _Manifests:
    def get(self, *, entity_id, bot_id):
        return type("R", (), {"document": _DOCUMENT})()

    def validate(self, *, document, active_engine, bot_type):
        import yaml

        return type("V", (), {"parsed": yaml.safe_load(document)})()

    def capabilities_for_bot(self, bot):
        from agentclaw.community.core.apply_engine.capabilities import (
            resolve_capabilities,
        )

        return resolve_capabilities(
            active_engine=bot.get("active_engine"),
            bot_type=bot.get("bot_type"),
            is_teclaw=lambda engine: engine == "teclaw",
        )


class _Bots:
    def __init__(self, record):
        self._record = record

    def get_by_id_and_entity(self, bot_id, entity_id):
        return self._record


class _InlineQueue:
    def __init__(self):
        self.service = None

    def enqueue(self, task_type, payload, deadline_seconds, **kwargs):
        self.service.run_apply_task(payload)
        return (None, True)


def _world(
    *,
    bot,
    mode,
    platform_activation=None,
    redeliver=None,
    capability_projection=None,
    passport=None,
    server_permission_check=None,
):
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    from agentclaw.community.core.base import Base

    Base.metadata.create_all(engine)
    db = _Db(engine)
    queue = _InlineQueue()
    device_activation = FakeActivationService()
    platform_activation = platform_activation or FakeActivationService()

    def platform_ports():
        return materialiser_ports(
            script_service=FakeStartupScriptService(),
            activation_service=platform_activation,
            mcp_auth_service=FakeMcpAuth(),
            mcp_config_service=FakeMcpConfigService(),
            identity_service=FakeIdentityService(),
            upload_service=FakeSkillUploadService(),
            capability_reader=FakeCapabilityReader(),
            package_validator=real_validator(),
            content=FakeManifestContent(),
            resource_service=FakeResourceFileService(),
            resource_rows=resource_rows_for()[0],
            cli_tool_service=EmptyCliTools(),
            shared_skills=object(),
            file_sync=None,
        )

    device_ports = device_port_bundle(
        activation_service=device_activation, cli_tool_service=EmptyCliTools()
    )

    # The composition root's own assembly, over this rig's fakes: the two port
    # bundles, the teclaw strategy the deployment's mode names, and a lookup
    # over that and ARCA's. What the rig varies is the deployment's mode — the
    # same and only thing a deployment varies. In the graph itself each mode has
    # its own provider and neither can build the other's shape, so the rig
    # names the shape the effective provider would have built.
    teclaw = (
        TeclawPlatformDelivery(
            ports=platform_ports,
            redeliver=redeliver or no_redeliver,
            passport=passport,
        )
        if mode is TeclawDeliveryMode.PLATFORM
        else TeclawDeviceDelivery(ports=device_ports, cli_tool_service=EmptyCliTools)
    )
    service = ApplyRunService(
        capabilities=_Manifests(),
        apply_repository=BotConfigManifestApplyRepository(db),
        lock_repository=BotConfigManifestApplyLockRepository(db),
        compilers=manifest_compilers(manifests=_Manifests()),
        completion_handlers={},
        task_queue_provider=lambda: queue,
        bot_repository=_Bots(bot),
        capability_projection=capability_projection,
        server_permission_check=server_permission_check,
        delivery_strategies=DeliveryStrategyFactory(
            family_of=family_from_engine_test(teclaw_engine_test),
            strategies={
                EngineFamily.ARCA: ArcaDelivery(device_ports),
                EngineFamily.TECLAW: teclaw,
            },
        ),
    )
    queue.service = service
    return service, device_activation, platform_activation


def _apply(service, bot, phase):
    # A phase is a creation half, so it rides the creation trigger that names
    # it: ``start_apply`` refuses the two stated apart.
    service.start_apply(
        entity_id=_ENTITY,
        bot_id=bot["bot_id"],
        bot=bot,
        owner_id=_ENTITY,
        actor_id=_ENTITY,
        state=MANIFEST_STATE,
        trigger=(
            triggers.CREATE_PRE_CONTAINER
            if phase is ApplyPhase.PRE_CONTAINER
            else triggers.CREATE_ON_CONTAINER
        ),
        phase=phase,
    )
    return service.last_apply(entity_id=_ENTITY, bot_id=bot["bot_id"])


class _CapabilityProjection:
    defer_enabled = True

    def __init__(self):
        self.calls = []
        self.previous = []
        self.evidence = CapabilityProjectionRetry(
            "device-7",
            (
                PoolSkillMapping(
                    corpus="repo", relative_path="archived", link_name="archived"
                ),
            ),
        )
        self.result = RuntimeProjectionResult.pending(
            code="RUNTIME_UNAVAILABLE", reason="Capability synchronization is pending"
        )

    @asynccontextmanager
    async def deferred_apply(self, *, bot_id, entity_id, retry):
        self.previous.append(retry)

        @contextmanager
        def write_scope():
            self.calls.append(("write", bot_id))
            yield

        async def finish(*, initialize):
            self.calls.append(("finish", bot_id, initialize))
            return (
                self.result,
                self.evidence
                if self.result.status is RuntimeProjectionStatus.PENDING
                else None,
            )

        yield SimpleNamespace(write_scope=write_scope, finish=finish)


@pytest.mark.parametrize(
    ("bot", "mode"),
    [
        ({**_ARCA_BOT, "active_engine": "openclaw"}, TeclawDeliveryMode.PLATFORM),
        (_TECLAW_BOT, TeclawDeliveryMode.DEVICE),
    ],
)
def test_existing_device_manifest_preserves_each_manual_apply_result(bot, mode):
    projection = _CapabilityProjection()
    service, activation, _ = _world(
        bot=bot, mode=mode, capability_projection=projection
    )
    accepted = service.start_apply(
        entity_id=_ENTITY,
        bot_id=bot["bot_id"],
        bot=bot,
        owner_id=_ENTITY,
        actor_id=_ENTITY,
        state=MANIFEST_STATE,
        trigger=triggers.EXPLICIT,
    )

    report = service.get_apply(
        entity_id=_ENTITY, bot_id=bot["bot_id"], apply_id=accepted.apply_id
    )
    assert activation.installed == {"github"}
    assert report.status is ApplyStatus.SUCCEEDED
    assert report.runtime_projection.status is RuntimeProjectionStatus.DEGRADED
    assert report.runtime_projection.issues[0].suggested_action
    assert projection.calls == [
        ("write", bot["bot_id"]),
        ("finish", bot["bot_id"], True),
    ]

    projection.result = RuntimeProjectionResult.converged()
    service.start_apply(
        entity_id=_ENTITY,
        bot_id=bot["bot_id"],
        bot=bot,
        owner_id=_ENTITY,
        actor_id=_ENTITY,
        state=MANIFEST_STATE,
        trigger=triggers.EXPLICIT,
    )
    report = service.last_apply(entity_id=_ENTITY, bot_id=bot["bot_id"])
    assert report.status is ApplyStatus.SUCCEEDED
    assert report.runtime_projection.status is RuntimeProjectionStatus.CONVERGED
    assert len(projection.calls) == 4
    assert projection.previous == [None, projection.evidence]
    original = service.get_apply(
        entity_id=_ENTITY, bot_id=bot["bot_id"], apply_id=accepted.apply_id
    )
    assert original.runtime_projection.status is RuntimeProjectionStatus.DEGRADED


def test_put_does_not_request_a_full_projection_without_a_change():
    projection = _CapabilityProjection()
    bot = {**_ARCA_BOT, "active_engine": "openclaw"}
    service, _, _ = _world(
        bot=bot, mode=TeclawDeliveryMode.PLATFORM, capability_projection=projection
    )
    service.start_apply(
        entity_id=_ENTITY,
        bot_id=bot["bot_id"],
        bot=bot,
        owner_id=_ENTITY,
        actor_id=_ENTITY,
        state=MANIFEST_STATE,
        trigger=triggers.PUT,
    )
    assert projection.calls[-1] == ("finish", bot["bot_id"], False)


def test_the_service_selects_the_strategy_by_engine_alone() -> None:
    """The service asks one question — which family is this bot? — of a seam
    that was fully assembled before it existed. Which teclaw shape sits behind
    the answer is the deployment's, decided by which per-mode provider the
    composition root found effective — stood in for above."""
    service, _, _ = _world(bot=_TECLAW_BOT, mode=TeclawDeliveryMode.PLATFORM)
    assert isinstance(service.delivery_for_bot(_ARCA_BOT), ArcaDelivery)
    assert isinstance(service.delivery_for_bot(_TECLAW_BOT), TeclawPlatformDelivery)
    service_device, _, _ = _world(bot=_TECLAW_BOT, mode=TeclawDeliveryMode.DEVICE)
    assert isinstance(
        service_device.delivery_for_engine("teclaw"), TeclawDeviceDelivery
    )


def test_teclaw_on_applies_container_bound_categories_in_the_pre_container_phase() -> (
    None
):
    notes: list[object] = []

    async def redeliver(ctx):
        notes.append(ctx.bot_id)
        return None

    service, device_activation, platform_activation = _world(
        bot=_TECLAW_BOT, mode=TeclawDeliveryMode.PLATFORM, redeliver=redeliver
    )
    report = _apply(service, _TECLAW_BOT, ApplyPhase.PRE_CONTAINER)
    assert report.status is ApplyStatus.SUCCEEDED
    assert [c.construct.value for c in report.categories] == [
        "capabilities",
    ]
    # The platform ports were used, the device ports were not.
    assert platform_activation.installed == {"github"}
    assert platform_activation.configured == []
    assert device_activation.activated == []
    assert device_activation.configured == []
    # One closing redeliver, after the categories.
    assert notes == [_BOT]
    assert report.notes == ()


def test_teclaw_on_records_a_failed_closing_step_as_a_note() -> None:
    async def redeliver(ctx):
        return "redeliver failed: container unreachable"

    service, _, _ = _world(
        bot=_TECLAW_BOT, mode=TeclawDeliveryMode.PLATFORM, redeliver=redeliver
    )
    report = _apply(service, _TECLAW_BOT, ApplyPhase.PRE_CONTAINER)
    assert report.status is ApplyStatus.SUCCEEDED
    assert report.notes == ("redeliver failed: container unreachable",)
    # And it survives the round trip through the stored record.
    again = service.get_apply(entity_id=_ENTITY, bot_id=_BOT, apply_id=report.apply_id)
    assert again.notes == report.notes


def test_the_device_shape_is_the_pre_w8_shape() -> None:
    calls: list[object] = []

    async def redeliver(ctx):
        calls.append(ctx)
        return "never"

    service, device_activation, platform_activation = _world(
        bot=_TECLAW_BOT, mode=TeclawDeliveryMode.DEVICE, redeliver=redeliver
    )
    pre = _apply(service, _TECLAW_BOT, ApplyPhase.PRE_CONTAINER)
    assert [c.construct.value for c in pre.categories] == []
    on = _apply(service, _TECLAW_BOT, ApplyPhase.ON_CONTAINER)
    assert [c.construct.value for c in on.categories] == [
        "capabilities",
    ]
    assert device_activation.installed == {"github"}
    assert device_activation.configured == []
    assert platform_activation.activated == []
    assert platform_activation.configured == []
    assert calls == []
    assert on.notes == ()


def test_arca_is_unaffected_by_the_deployments_teclaw_mode() -> None:
    calls: list[object] = []

    async def redeliver(ctx):
        calls.append(ctx)
        return "never"

    service, device_activation, platform_activation = _world(
        bot=_ARCA_BOT, mode=TeclawDeliveryMode.PLATFORM, redeliver=redeliver
    )
    pre = _apply(service, _ARCA_BOT, ApplyPhase.PRE_CONTAINER)
    assert [c.construct.value for c in pre.categories] == []
    on = _apply(service, _ARCA_BOT, ApplyPhase.ON_CONTAINER)
    assert [c.construct.value for c in on.categories] == [
        "capabilities",
    ]
    assert device_activation.installed == {"github"}
    assert device_activation.configured == []
    assert platform_activation.activated == []
    assert platform_activation.configured == []
    assert calls == []


@pytest.mark.asyncio
async def test_dry_run_runs_through_the_strategy_and_writes_nothing() -> None:
    """A dry run walks both phases, so re-phasing is invisible to it; what it
    proves is that the strategy's registry is the one consulted (the platform
    activation is *read* for the plan) and that no port is written."""
    calls: list[object] = []

    async def redeliver(ctx):
        calls.append(ctx)
        return "never"

    service, device_activation, platform_activation = _world(
        bot=_TECLAW_BOT, mode=TeclawDeliveryMode.PLATFORM, redeliver=redeliver
    )
    report = await service.dry_run(
        entity_id=_ENTITY,
        bot_id=_BOT,
        bot=_TECLAW_BOT,
        owner_id=_ENTITY,
        actor_id=_ENTITY,
        state=MANIFEST_STATE,
    )
    assert [c.construct.value for c in report.categories] == [
        "capabilities",
    ]
    assert platform_activation.activated == []
    assert device_activation.activated == []
    assert calls == []  # the closing step is a real-apply thing
    assert report.notes == ()


def test_a_raising_closing_step_is_a_note_not_a_failure() -> None:
    async def redeliver(ctx):
        raise ConnectionError("container unreachable")

    service, _, platform_activation = _world(
        bot=_TECLAW_BOT, mode=TeclawDeliveryMode.PLATFORM, redeliver=redeliver
    )
    report = _apply(service, _TECLAW_BOT, ApplyPhase.PRE_CONTAINER)
    assert report.status is ApplyStatus.SUCCEEDED
    assert platform_activation.installed == {"github"}
    assert platform_activation.configured == []
    assert report.notes == ("delivery could not be closed: ConnectionError",)


def test_notes_survive_the_carry_forward_merge() -> None:
    from datetime import datetime

    from agentclaw.community.core.apply_engine.carry_forward import (
        carry_forward,
    )
    from agentclaw.community.core.apply_engine.outcomes import ApplyReport

    earlier = ApplyReport(
        apply_id="a",
        bot_id=_BOT,
        trigger="create:pre_container",
        status=ApplyStatus.SUCCEEDED,
        started_at=datetime.now(),
        notes=("phase A note",),
    )
    later = ApplyReport(
        apply_id="b",
        bot_id=_BOT,
        trigger="create:on_container",
        status=ApplyStatus.SUCCEEDED,
        started_at=datetime.now(),
        notes=("phase B note",),
    )

    class _Applies:
        def get(self, **_kw):
            return object()

    merged = carry_forward(
        later,
        ctx=type("C", (), {"env": "dev", "entity_id": _ENTITY, "bot_id": _BOT})(),
        carry_from_apply_id="a",
        applies=_Applies(),
        to_report=lambda record, **_kw: earlier,
    )
    assert merged.notes == ("phase A note", "phase B note")


def test_the_api_payload_carries_the_notes() -> None:
    from datetime import datetime

    from agentclaw.community.adapters.http.openapi_v1.bots.config_manifest_support import (
        apply_payload,
    )
    from agentclaw.community.core.apply_engine.outcomes import ApplyReport

    report = ApplyReport(
        apply_id="a",
        bot_id=_BOT,
        trigger="put",
        status=ApplyStatus.SUCCEEDED,
        started_at=datetime.now(),
        notes=("redeliver failed",),
    )
    assert apply_payload(report).notes == ["redeliver failed"]


def _folded(earlier, later):
    """``carry_forward`` over two hand-built reports, with the read stubbed out."""
    from agentclaw.community.core.apply_engine.carry_forward import (
        carry_forward,
    )

    class _Applies:
        def get(self, **_kw):
            return object()

    return carry_forward(
        later,
        ctx=type("C", (), {"env": "dev", "entity_id": _ENTITY, "bot_id": _BOT})(),
        carry_from_apply_id="a",
        applies=_Applies(),
        to_report=lambda record, **_kw: earlier,
    )


def _phase_report(apply_id, trigger, *, sources=(), categories=()):
    from datetime import datetime

    from agentclaw.community.core.apply_engine.outcomes import ApplyReport

    return ApplyReport(
        apply_id=apply_id,
        bot_id=_BOT,
        trigger=trigger,
        status=ApplyStatus.SUCCEEDED,
        started_at=datetime.now(),
        sources=tuple(sources),
        categories=tuple(categories),
    )


@pytest.mark.parametrize(
    "kind,reference",
    [
        ("manifest", None),
        ("manifest", "sha256-json-v1:" + "a" * 64),
        ("genome", "promotion-1"),
    ],
)
def test_phase_carry_preserves_current_state_in_the_api_report(kind, reference):
    from dataclasses import replace

    from agentclaw.community.core.apply_engine.compiler import StateRef
    from agentclaw.community.adapters.http.openapi_v1.bots.config_manifest_support import (
        apply_payload,
    )

    earlier = _phase_report("a", "create:pre_container")
    current = replace(
        _phase_report("b", "create:on_container"),
        state=StateRef(kind, reference),
    )
    merged = _folded(earlier, current)
    assert merged.state == current.state
    assert apply_payload(merged).state.model_dump() == {
        "kind": kind,
        "reference": reference,
    }


def test_one_source_used_by_both_phases_is_one_row() -> None:
    """The invariant the fold used to break: one declaration, one row.

    A creation's two applies carry two ``SourceSession``s, so a source serving
    categories on both sides of container provisioning is adopted twice — once
    per session, each idempotent only within itself. Concatenating the two
    reports used to publish it twice, against what the schema and
    ``SourceResolution`` both promise a reader.
    """
    from agentclaw.community.core.apply_engine.outcomes import (
        SourceResolution,
    )

    content = SourceResolution(
        name="content",
        url="https://git.corp/manifest-testing.git",
        ref="main",
        mode="non_strict",
        resolved_sha="7" * 40,
        auth="gh-readonly",
    )
    merged = _folded(
        _phase_report("a", "create:pre_container", sources=[content]),
        _phase_report("b", "create:on_container", sources=[content]),
    )
    assert merged.sources == (content,)


def test_two_resolutions_of_one_moving_ref_stay_two_rows() -> None:
    """Dedup is on the whole row, so a ref that moved between phases keeps both.

    ``(url, ref, mode)`` would collapse these, and collapsing them would report
    a delivery that did not happen: phase A served its categories from one
    commit and phase B served its own from another. Both are true, and the
    carried row goes first because that is the order they were resolved in.
    """
    from agentclaw.community.core.apply_engine.outcomes import (
        SourceResolution,
    )

    url = "https://git.corp/manifest-testing.git"
    before = SourceResolution(
        name="content", url=url, ref="main", mode="non_strict", resolved_sha="7" * 40
    )
    after = SourceResolution(
        name="content", url=url, ref="main", mode="non_strict", resolved_sha="9" * 40
    )
    merged = _folded(
        _phase_report("a", "create:pre_container", sources=[before]),
        _phase_report("b", "create:on_container", sources=[after]),
    )
    assert merged.sources == (before, after)


def test_the_folded_category_order_is_untouched() -> None:
    """Only ``sources`` is deduped; ``categories`` still concatenates in order.

    The carried categories go first because that is ``APPLY_ORDER``'s own
    order — ``script`` is position 0 — and it is what keeps a pre-container
    ``script`` from reading as though it had vanished.
    """
    from agentclaw.community.core.apply_engine.outcomes import (
        CategoryResult,
    )
    from agentclaw.community.core.apply_engine.capabilities import (
        Category,
        Section,
    )

    script = CategoryResult(construct=Section.SCRIPT)
    mcp = CategoryResult(construct=Category.MCP)
    skills = CategoryResult(construct=Category.SKILLS)
    merged = _folded(
        _phase_report("a", "create:pre_container", categories=[script]),
        _phase_report("b", "create:on_container", categories=[mcp, skills]),
    )
    assert [c.construct for c in merged.categories] == [
        Section.SCRIPT,
        Category.MCP,
        Category.SKILLS,
    ]


@pytest.mark.parametrize("trigger", [triggers.PUT, triggers.EXPLICIT])
def test_platform_apply_reports_permission_after_artifact_and_passport_confirm(trigger):
    from agentclaw.community.core.ports.manifest_delivery import (
        ManifestDeliveryReceipt,
        ManifestDeliveryStatus,
    )

    class Redelivery:
        async def deliver_with_receipt(self, ctx):
            return ManifestDeliveryReceipt(
                status=ManifestDeliveryStatus.CONFIRMED,
                delivered_mcp_codes=frozenset({"github"}),
            )

    async def passport(ctx):
        return RuntimeProjectionResult(
            status=RuntimeProjectionStatus.CONVERGED,
            passport_updated=True,
            passport_mcp_codes=frozenset({"github"}),
        )

    checks = []

    def check(user, code, timeout):
        checks.append((user, code))
        return False

    service, _, activation = _world(
        bot=_TECLAW_BOT,
        mode=TeclawDeliveryMode.PLATFORM,
        redeliver=Redelivery(),
        passport=passport,
        server_permission_check=check,
    )
    for _ in range(2):
        accepted = service.start_apply(
            entity_id=_ENTITY,
            bot_id=_BOT,
            bot=_TECLAW_BOT,
            owner_id=_ENTITY,
            actor_id=_ENTITY,
            state=MANIFEST_STATE,
            trigger=trigger,
            permission_subject=_ENTITY,
        )
        report = service.get_apply(
            entity_id=_ENTITY, bot_id=_BOT, apply_id=accepted.apply_id
        )
        assert report.status is ApplyStatus.SUCCEEDED
        assert len(report.notes) == 1 and "github" in report.notes[0]
    assert activation.installed == {"github"}
    assert checks == [(_ENTITY, "github"), (_ENTITY, "github")]
