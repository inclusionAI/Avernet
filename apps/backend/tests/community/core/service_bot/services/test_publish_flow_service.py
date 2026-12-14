
from agentclaw.community.core.bot_management.engines.artifact_transfer import ArtifactTransferRegistry
import copy
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest

from agentclaw.community.core.skill_center.runtime_projection_contract import (
    ProjectionScope,
)

from agentclaw.community.core.service_bot.repository.models import (
    BotPublishRecord,
    PublishOperationKind,
    PublishOperationRecord,
    PublishOperationState,
    PublishStatus,
)
from agentclaw.community.core.service_bot.services.bot_build_service import BotBuildService, BotBuildServiceError
from agentclaw.community.core.service_bot.services.arca_image_pin import (
    ImagePolicyState,
    ServiceBotImagePin,
    has_explicit_image_policy,
    image_policy_from_ext,
)
from agentclaw.community.core.service_bot.services.publish_flow_service import (
    PublishFlowService,
    PublishFlowServiceError,
)
from agentclaw.community.core.service_bot.services.bot_publish_service import (
    PublishNotFoundError,
    PublishStatusInvalidError,
)
from agentclaw.community.core.service_bot.services.publish_flow.tasks import (
    PROGRESS_POLL_TASK,
    RESTART_POLL_TASK,
)
from agentclaw.community.core.service_bot.services.publish_flow.errors import (
    DraftRestoreRetryableError,
)
from agentclaw.community.core.service_bot.services.publish_flow.operation_runner import (
    operation_request_id,
)
from agentclaw.community.core.service_bot.types import (
    OnlineDeployDecision,
    PublishStage,
)


def _make_publish_record(**kwargs):
    data = dict(
        id=kwargs.get('id', 1),
        source_bot_pk=kwargs.get('source_bot_pk', 11),
        source_bot_id=kwargs.get('source_bot_id', 'bot-source'),
        publish_bot_id=kwargs.get('publish_bot_id', 'bot-pub-1'),
        name=kwargs.get('name', 'demo'),
        description=kwargs.get('description', 'desc'),
        owner_id=kwargs.get('owner_id', 'u1'),
        owner_name=kwargs.get('owner_name', 'user1'),
        status=kwargs.get('status', PublishStatus.VALIDATING.value),
        version=kwargs.get('version', 1),
        last_pub_id=kwargs.get('last_pub_id', 0),
        env=kwargs.get('env', 'dev'),
        ext=kwargs.get('ext', {}),
        permission_owner=kwargs.get('permission_owner', 'u1'),
        gmt_create=kwargs.get('gmt_create', datetime.now()),
        gmt_modified=kwargs.get('gmt_modified', datetime.now()),
    )
    return BotPublishRecord(**data)


def _real_ledger():
    """A real PublishOperationRepository on a fresh in-memory SQLite — so the
    operation runner exercises real ledger CAS in flow tests (#197)."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from agentclaw.community.core.base import Base
    from agentclaw.community.core.service_bot.repository.models import (  # noqa: F401
        PublishOperationModel,
    )
    from agentclaw.community.core.repository.implementations.publishing.publish_operation import OrmPublishOperationRepository as PublishOperationRepository

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    class _DB:
        def __init__(self, e):
            self._f = sessionmaker(bind=e, autoflush=False)

        @contextmanager
        def orm_session(self):
            db = self._f()
            try:
                yield db
                db.commit()
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()

    return PublishOperationRepository(_DB(engine))


def _pf(*args, **kw):
    """Construct PublishFlowService for tests, defaulting the DI-required teclaw
    promotion deps to Mocks (the ARCA/verify flow tests don't exercise them)."""
    if "common_config_service" not in kw:
        common_config = Mock()
        common_config.get_value.return_value = None
        kw["common_config_service"] = common_config
    kw.setdefault("task_queue_service", Mock())
    kw.setdefault("resolver", Mock())
    kw.setdefault("device_fs_dispatcher", Mock())
    kw.setdefault("teclaw_file_promotion", Mock())
    kw.setdefault("device_binding_repo", Mock())
    kw.setdefault("publish_operation_repo", _real_ledger())
    kw.setdefault("runtime_projector", AsyncMock())
    if "runtime_layout_probe" not in kw:
        from agentclaw.community.core.skill_center.runtime_layout_probe_service_protocol import (
            RuntimeLayoutProbeResult,
            RuntimeLayoutProbeStatus,
        )

        probe = Mock()
        probe.probe_bot = AsyncMock(
            side_effect=lambda *, engine, **_: RuntimeLayoutProbeResult(
                status=RuntimeLayoutProbeStatus.NOT_CAPABLE,
                engine=engine,
                layout_contract_version="skills-pool-p3-v1",
                preparation_id=None,
                evidence={"reason": "test_runtime_without_probe"},
            )
        )
        kw["runtime_layout_probe"] = probe
    # The operation runner queries baas_service.list_bot_publishes for adopt-by-
    # query; a bare Mock returns a non-iterable Mock. Default it to "no prior
    # workflows" so upgrade/existing-bot flow tests issue normally.
    baas = args[2] if len(args) >= 3 else kw.get("baas_service")
    if isinstance(baas, Mock):
        baas.list_bot_publishes.return_value = []
    publish_service = args[0] if args else kw.get("bot_publish_service")
    if isinstance(publish_service, Mock):
        def _resolve_image_policy(record, *, device_provider):
            # Stands in for PublishImagePolicyResolver.resolve: teclaw carries no
            # ARCA policy, an explicit snapshot decodes as-is, and a record with no
            # policy stays legacy. These flow tests predate runtime-pin
            # configuration and focus on orchestration, so the resolver's lazy
            # common-config snapshot is deliberately not modelled here — dedicated
            # image-policy tests cover it.
            if device_provider == "teclaw" or not has_explicit_image_policy(record.ext):
                return ServiceBotImagePin(ImagePolicyState.LEGACY, None)
            return image_policy_from_ext(record)

        publish_service.resolve_publish_image_pin.side_effect = _resolve_image_policy
    if "channel_overrides_reader" not in kw:
        # Default to "no channels for this stage" ({}), so promotion delivers the
        # base artifact with channels cleared — tests that care about channels pass
        # an explicit reader.
        reader = Mock()
        reader.overrides_for_stage.return_value = {}
        kw["channel_overrides_reader"] = reader
    svc = PublishFlowService(*args, **kw)

    # Unit tests commonly replace get_latest_ext with a focused stub. Preserve
    # that seam while supplying the exact-snapshot API used by status+ext CAS.
    def _latest_ext_snapshot(publish_id):
        ext = svc._ext_state.get_latest_ext(publish_id)
        return copy.deepcopy(ext), copy.deepcopy(ext)

    svc._ext_state.get_latest_ext_snapshot = _latest_ext_snapshot
    return svc


def _arca_router(build_service=None):
    """ARCA-only producer router (arca/baas → ArcaSnapshotProducer, default baas).

    Mirrors what the DI root assembles; lets tests construct PublishFlowService
    without re-stating the router each time.
    """
    from agentclaw.community.core.service_bot.services.deploy.arca_snapshot_producer import (
        ArcaSnapshotProducer,
    )
    from agentclaw.community.core.service_bot.services.deploy.producer import (
        DeployArtifactProducerRouter,
    )

    skills_builder = Mock()
    skills_builder.capture.return_value = None
    arca = ArcaSnapshotProducer(build_service or Mock(), skills_builder)
    return DeployArtifactProducerRouter(
        providers={"arca": arca, "baas": arca}, default_provider_key="baas"
    )


def test_bot_build_service_upgrade_returns_structured_result_for_bot_not_found():
    baas_service = Mock()
    baas_service.upgrade_bot.side_effect = Exception(
        '{"detail":{"error_code":"BOT_NOT_FOUND","message":"Bot not found or already destroyed: BOT-xxx"}}'
    )
    svc = BotBuildService(
        user_list_repository=Mock(exists=Mock(return_value=False)),
        artifact_transfers=ArtifactTransferRegistry({}),
        build_ignore_repository=Mock(get=Mock(return_value=None)),
        env="test",
        device_service=Mock(),
        baas_service=baas_service,
        path_factory=Mock(),
        passport_plugin=Mock(),
        device_binding_repo=Mock(),
        sandbox_registry=Mock(),
        channel_service=Mock(),
        bot_repository=Mock(),
        common_whitelist_service=Mock(),
        baas_template_resolver=Mock(),
        teclaw_template_uuid="TEMPLATE-teclaw-placeholder",
    )

    result = svc.upgrade(
        bot_uuid='BOT-xxx',
        bot={'bot_id': 'b1'},
        user_id='u1',
        migration_path='/tmp/migration',
        device_count=1,
        publish_stage=PublishStage.ONLINE,
        version="1",
    )

    assert result['success'] is False
    assert result['error_code'] == 'BOT_NOT_FOUND'
    assert 'Bot not found' in result['message']
    assert result['bot_uuid'] == 'BOT-xxx'


def test_bot_build_service_upgrade_raises_for_other_errors():
    baas_service = Mock()
    baas_service.upgrade_bot.side_effect = Exception('boom')
    svc = BotBuildService(
        user_list_repository=Mock(exists=Mock(return_value=False)),
        artifact_transfers=ArtifactTransferRegistry({}),
        build_ignore_repository=Mock(get=Mock(return_value=None)),
        env="test",
        device_service=Mock(),
        baas_service=baas_service,
        path_factory=Mock(),
        passport_plugin=Mock(),
        device_binding_repo=Mock(),
        sandbox_registry=Mock(),
        channel_service=Mock(),
        bot_repository=Mock(),
        common_whitelist_service=Mock(),
        baas_template_resolver=Mock(),
        teclaw_template_uuid="TEMPLATE-teclaw-placeholder",
    )

    with pytest.raises(BotBuildServiceError, match='Bot upgrade failed: boom'):
        svc.upgrade(
            bot_uuid='BOT-xxx',
            bot={'bot_id': 'b1'},
            user_id='u1',
            migration_path='/tmp/migration',
            device_count=1,
            publish_stage=PublishStage.ONLINE,
            version="1",
        )


@pytest.mark.asyncio
async def test_verify_first_release_injects_engine_extra_envs_without_bot_type_for_service_coding_bot():
    publish_service = Mock()
    publish_service.create_device_binding.return_value = 55
    build_service = Mock()
    build_service.release_async = AsyncMock(return_value={"bot_uuid": "BOT-1", "publish_id": 9})
    svc = _pf(publish_service, build_service, Mock(), Mock(), _arca_router(build_service))
    svc._ext_state.get_latest_ext = Mock(return_value={"migration_path": "/snapshot/1/openclaw"})
    svc._ext_state.update_status = Mock()

    record = _make_publish_record(
        status=PublishStatus.BUILT.value,
        ext={"migration_path": "/snapshot/1/openclaw"},
    )

    await svc._execute_verify_first_release(
        publish_record=record,
        operator="op",
        migration_path="/snapshot/1/openclaw",
        bot={
            "bot_id": "b2",
            "owner_id": "u1",
            "bot_type": "service",
            "active_engine": "claude_code",
            "template_type": "applicationCoding",
            "template_config": {
                "devflow_workflow": {"path": "devflow/app.yaml"},
                "backend_repo": [{"repo_url": "git@x/y.git"}],
                "model": "antchat/Ling-2.6-1T",
                "runtime": "python",
            },
        },
    )

    assert build_service.release_async.await_args.kwargs["extra_envs"] == {
        "AGENTCLAW_SKILLS_LAYOUT": "legacy",
        "AIX_DEVFLOW_INFO": "devflow/app.yaml",
        "AIX_DEVFLOW_INFO_LIST": '["devflow/app.yaml"]',
        "GIT_ADDRESSES": '["git@x/y.git"]',
        "RELAY_DEFAULT_MODEL": "antchat/Ling-2.6-1T",
        "RELAY_DEFAULT_RUNTIME": "python",
    }


@pytest.mark.asyncio
async def test_verify_upgrade_preserves_skills_env_and_injects_engine_extra_envs_without_bot_type():
    publish_service = Mock()
    build_service = Mock()
    build_service.upgrade_async = AsyncMock(return_value={"publish_id": 9})
    svc = _pf(publish_service, build_service, Mock(), Mock(), _arca_router(build_service))
    svc._ext_state.get_latest_ext = Mock(return_value={
        "migration_path": "/snapshot/1/openclaw",
        "skills_manifest": {
            "schema_version": 1,
            "engine": "claude_code",
            "active_layout": "pool",
            "layout_contract_version": "skills-pool-p3-v1",
        },
    })
    svc._ext_state.update_status = Mock()
    svc.refresh_publish_handle = Mock()

    record = _make_publish_record(
        status=PublishStatus.BUILT.value,
        ext={
            "migration_path": "/snapshot/1/openclaw",
            "skills_manifest": {
                "schema_version": 1,
                "engine": "claude_code",
                "active_layout": "pool",
                "layout_contract_version": "skills-pool-p3-v1",
            },
        },
    )

    await svc._execute_verify_upgrade(
        publish_record=record,
        operator="op",
        migration_path="/snapshot/1/openclaw",
        bot={
            "bot_id": "b2",
            "owner_id": "u1",
            "bot_type": "service",
            "active_engine": "claude_code",
            "template_type": "applicationCoding",
            "template_config": {"model": "m1"},
        },
        bot_uuid="BOT-old",
        verify_binding_id=123,
    )

    assert build_service.upgrade_async.await_args.kwargs["extra_envs"] == {
        "AGENTCLAW_SKILLS_LAYOUT": "pool",
        "AGENTCLAW_SKILLS_LAYOUT_CONTRACT_VERSION": "skills-pool-p3-v1",
        "AGENTCLAW_SKILLS_LAYOUT_PHASE": "pool_active",
        "RELAY_DEFAULT_MODEL": "m1",
    }


@pytest.mark.asyncio
async def test_execute_verify_upgrade_falls_back_to_first_release_on_bot_not_found():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    publish_record = _make_publish_record(status=PublishStatus.BUILT.value)
    build_service.upgrade_async = AsyncMock(return_value={
        'success': False,
        'error_code': 'BOT_NOT_FOUND',
        'message': 'Bot not found or already destroyed',
    })
    expected = Mock()
    svc._execute_verify_first_release = AsyncMock(return_value=expected)

    result = await svc._execute_verify_upgrade(
        publish_record=publish_record,
        operator='u1',
        migration_path='/tmp/migration',
        bot={'bot_id': 'b1'},
        bot_uuid='BOT-old',
        verify_binding_id=123,
    )

    assert result is expected
    svc._execute_verify_first_release.assert_awaited_once_with(
        publish_record=publish_record,
        operator='u1',
        migration_path='/tmp/migration',
        bot={'bot_id': 'b1'},
    )


@pytest.mark.asyncio
async def test_service_release_uses_frozen_engine_layout_not_live_draft_drift():
    publish_service = Mock()
    build_service = Mock()
    build_service.release_async = AsyncMock()
    svc = _pf(
        publish_service,
        build_service,
        Mock(),
        Mock(),
        _arca_router(build_service),
    )
    publish_record = _make_publish_record(
        status=PublishStatus.BUILT.value,
        ext={
            "migration_path": "/snapshot/1/openclaw",
            "skills_manifest": {
                "schema_version": 1,
                "engine": "openclaw",
                "active_layout": "pool",
                "layout_contract_version": "skills-pool-p3-v1",
            },
        },
    )

    with pytest.raises(
        RuntimeError,
        match="engine no longer matches",
    ):
        await svc._execute_verify_first_release(
            publish_record=publish_record,
            operator="u1",
            migration_path="/snapshot/1/openclaw",
            bot={"bot_id": "b1", "active_engine": "claude_code"},
        )

    build_service.release_async.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("error_code,expect_retire", [
    ("BOT_NOT_FOUND", False),     # bot fully gone → no destroy, but still release binding
    ("DEVICE_NOT_FOUND", True),   # record lingers → retire before first release
])
async def test_execute_upgrade_release_fallback_retires_only_on_device_not_found(
    error_code, expect_retire
):
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    publish_record = _make_publish_record(status=PublishStatus.VALIDATING.value, last_pub_id=10)
    last_publish = _make_publish_record(id=10, status=PublishStatus.SUCCESS.value, ext={'binding': {'online': 88}})
    binding = Mock(device_id='BOT-old')

    publish_service.get_publish_by_id.return_value = last_publish
    publish_service.get_device_binding_by_id.return_value = binding
    build_service.upgrade_async = AsyncMock(return_value={
        'success': False,
        'error_code': error_code,
        'message': 'gone',
    })
    build_service.retire_superseded_bot.return_value = 909  # destroy publish id
    expected = Mock()
    svc._execute_first_release = AsyncMock(return_value=expected)
    svc.release_binding = Mock()

    result = await svc._execute_upgrade_release(
        publish_record=publish_record,
        operator='u1',
        migration_path='/tmp/migration',
        bot={'bot_id': 'b1'},
    )

    assert result is expected
    svc._execute_first_release.assert_awaited_once_with(
        publish_record=publish_record,
        operator='u1',
        migration_path='/tmp/migration',
        bot={'bot_id': 'b1'},
    )
    # The stale binding (id 88) is released either way so it does not linger
    # ACTIVE; only DEVICE_NOT_FOUND retires the still-registered bot first (and
    # stashes its destroy id), while BOT_NOT_FOUND is already gone (None).
    if expect_retire:
        build_service.retire_superseded_bot.assert_called_once_with(
            'BOT-old', operator='u1'
        )
        svc.release_binding.assert_called_once_with(88, destroy_publish_id=909)
    else:
        build_service.retire_superseded_bot.assert_not_called()
        svc.release_binding.assert_called_once_with(88, destroy_publish_id=None)


@pytest.mark.parametrize("provider,status,expected", [
    # ACTIVE / PENDING → reuse in place on either provider.
    ("baas", "ACTIVE", OnlineDeployDecision.UPGRADE),
    ("teclaw", "ACTIVE", OnlineDeployDecision.UPGRADE),
    ("baas", "PENDING", OnlineDeployDecision.UPGRADE),
    ("teclaw", "PENDING", OnlineDeployDecision.UPGRADE),
    # gone / self-terminating → fresh first release, nothing to reuse.
    ("baas", "RELEASED", OnlineDeployDecision.FIRST_RELEASE),
    ("teclaw", "RELEASED", OnlineDeployDecision.FIRST_RELEASE),
    ("baas", "DESTROYING", OnlineDeployDecision.FIRST_RELEASE),
    ("teclaw", "DESTROYING", OnlineDeployDecision.FIRST_RELEASE),
    # FAILED retries reuse the candidate; STOPPED remains provider-dependent.
    ("baas", "FAILED", OnlineDeployDecision.UPGRADE),
    ("teclaw", "FAILED", OnlineDeployDecision.UPGRADE),
    ("baas", "STOPPED", OnlineDeployDecision.UPGRADE),
    ("teclaw", "STOPPED", OnlineDeployDecision.RETIRE_THEN_FIRST_RELEASE),
    # STOPPING is a wait state (see test_decide_online_deploy_stopping_waits) —
    # not in this matrix because it raises rather than returning a decision.
])
def test_decide_online_deploy_matrix(provider, status, expected):
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    # This record has its OWN online binding (a prior attempt) → the reuse candidate.
    publish_record = _make_publish_record(ext={'binding': {'online': 99}})
    publish_service.get_device_binding_by_id.return_value = Mock(device_id='BOT-cand')
    baas_service.get_bot.return_value = {'status': status}
    baas_service.resolve_container_provider.return_value = provider

    assert svc._decide_online_deploy(publish_record, {'bot_id': 'b'}) is expected


def test_decide_online_deploy_no_candidate_is_first_release():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    # No own binding and no last_pub_id → nothing to reuse; never queries BaaS.
    publish_record = _make_publish_record(ext={}, last_pub_id=0)
    assert (
        svc._decide_online_deploy(publish_record, {'bot_id': 'b'})
        is OnlineDeployDecision.FIRST_RELEASE
    )
    baas_service.get_bot.assert_not_called()


def test_decide_online_deploy_get_bot_error_propagates():
    # get_bot normalizes a real 404 to RELEASED; a raised error is transient/
    # non-404, so it must propagate (durable task retries the status read) rather
    # than be treated as "gone" and create a replacement for a possibly-live bot.
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    publish_record = _make_publish_record(ext={'binding': {'online': 99}})
    publish_service.get_device_binding_by_id.return_value = Mock(device_id='BOT-cand')
    baas_service.get_bot.side_effect = RuntimeError("baas unreachable")

    with pytest.raises(RuntimeError, match="baas unreachable"):
        svc._decide_online_deploy(publish_record, {'bot_id': 'b'})


@pytest.mark.parametrize("provider", ["teclaw", "baas"])
def test_decide_online_deploy_stopping_waits(provider):
    # STOPPING has an active STOP publish in flight; BaaS create_publish rejects
    # any new publish of a different type (UPGRADE's UPDATE or a retire's DESTROY)
    # while it runs. The decision must WAIT (raise so the durable task retries)
    # rather than issue a doomed publish — for BOTH providers, no retire.
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    publish_record = _make_publish_record(ext={'binding': {'online': 99}})
    publish_service.get_device_binding_by_id.return_value = Mock(device_id='BOT-cand')
    baas_service.get_bot.return_value = {'status': 'STOPPING'}
    baas_service.resolve_container_provider.return_value = provider

    with pytest.raises(PublishFlowServiceError, match="STOPPING"):
        svc._decide_online_deploy(publish_record, {'bot_id': 'b'})
    build_service.retire_superseded_bot.assert_not_called()


def test_decide_online_deploy_missing_status_propagates():
    # A *successful* envelope with no status (get_bot returns `data`, which
    # defaults to {}) is ambiguous — NOT proof the candidate is gone. It must
    # raise (durable task retries) rather than map to FIRST_RELEASE and create a
    # replacement for a possibly-live bot. Only a real 404 (already normalized to
    # RELEASED) or an explicit terminal status recreates.
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    publish_record = _make_publish_record(ext={'binding': {'online': 99}})
    publish_service.get_device_binding_by_id.return_value = Mock(device_id='BOT-cand')
    baas_service.get_bot.return_value = {}  # 200 envelope, empty data → no status

    with pytest.raises(PublishFlowServiceError, match="no status"):
        svc._decide_online_deploy(publish_record, {'bot_id': 'b'})
    build_service.retire_superseded_bot.assert_not_called()


# (#197 all-auto) approve_baas_publish was removed — every BaaS mutation is
# auto-approved server-side, so there is no client approve method to test.


@pytest.mark.asyncio
async def test_execute_release_phase_falls_back_to_first_release_when_last_publish_not_success():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    publish_record = _make_publish_record(
        id=2,
        status=PublishStatus.VALIDATING.value,
        source_bot_id='bot-source',
        last_pub_id=10,
        ext={'migration_path': '/tmp/migration'},
    )
    publish_service.get_publish_by_id.return_value = _make_publish_record(
        id=10,
        status=PublishStatus.SUCCESS.value,
    )
    svc.get_publish_bot_status = Mock(return_value={'baas_bot_status': 'RELEASED'})

    # DI refactor replaced the module-level get_bot_service() shim with
    # the injected self._bot_service; set it directly instead of patching.
    bot_service = Mock()
    bot_service.get_bot_by_address.return_value = {'bot_id': 'bot-source'}
    svc._bot_service = bot_service
    svc._execute_first_release = AsyncMock(return_value='FIRST')
    svc._execute_upgrade_release = AsyncMock(return_value='UPGRADE')

    result = await svc.execute_release_phase(publish_record, operator='u1')

    assert result == 'FIRST'
    svc._execute_first_release.assert_awaited_once()
    svc._execute_upgrade_release.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["teclaw", "baas"])
async def test_execute_release_phase_offlined_online_bot_stopped_no_orphan(provider):
    """Offline→re-publish cycle. Offlining a SUCCESS publish tears its online bot
    down via a BaaS STOP, leaving ``baas_bot`` STOPPED. The re-publish must not
    orphan that bot:
    - teclaw: the UPDATE cannot rebuild a gone container → retire the STOPPED bot,
      then fresh first release (exactly one live bot, old destroyed).
    - baas/ARCA: the UPDATE rebuilds the device in place → upgrade (reuse)."""
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    # The re-publish record (v2) points back at the offlined publish (id=10),
    # whose online binding still references the STOPPED bot.
    publish_record = _make_publish_record(
        id=2,
        status=PublishStatus.VALIDATING.value,
        source_bot_id='bot-source',
        last_pub_id=10,
        ext={'migration_path': '/tmp/migration'},
    )
    publish_service.get_publish_by_id.return_value = _make_publish_record(
        id=10,
        status=PublishStatus.RELEASED.value,
        ext={'binding': {'online': 88}},
    )
    publish_service.get_device_binding_by_id.return_value = Mock(
        device_id='BOT-stopped'
    )
    baas_service.resolve_container_provider.return_value = provider
    baas_service.get_bot.return_value = {'status': 'STOPPED'}
    build_service.retire_superseded_bot.return_value = 777  # destroy publish id

    bot_service = Mock()
    bot_service.get_bot_by_address.return_value = {'bot_id': 'bot-source'}
    svc._bot_service = bot_service
    svc._execute_first_release = AsyncMock(return_value='FIRST')
    svc._execute_upgrade_release = AsyncMock(return_value='UPGRADE')
    svc._release_binding = Mock()

    result = await svc.execute_release_phase(publish_record, operator='u1')

    if provider == "teclaw":
        assert result == 'FIRST'
        build_service.retire_superseded_bot.assert_called_once_with(
            'BOT-stopped', operator='u1'
        )
        # The retired bot's stale binding (id 88) is released, stashing the
        # destroy workflow id — no lingering ACTIVE binding to a destroyed bot.
        svc._release_binding.assert_called_once_with(88, destroy_publish_id=777)
        svc._execute_first_release.assert_awaited_once()
        svc._execute_upgrade_release.assert_not_awaited()
    else:
        assert result == 'UPGRADE'
        build_service.retire_superseded_bot.assert_not_called()
        svc._release_binding.assert_not_called()
        svc._execute_upgrade_release.assert_awaited_once()
        svc._execute_first_release.assert_not_awaited()


@pytest.mark.asyncio
async def test_online_retire_then_first_release_is_crash_safe_on_redelivery():
    """Crash-safety: a teclaw not-live candidate retires + first-releases. If the
    durable task is redelivered after destroy(old) but before first-release
    lands, the candidate now reads gone → the decision is FIRST_RELEASE (no
    second destroy) and first-release runs again (adopting the in-doubt new bot
    via the deploy atom). Retire happens exactly once; no double-destroy."""
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    publish_record = _make_publish_record(
        source_bot_id='bot-source',
        ext={'binding': {'online': 99}, 'migration_path': '/m'},
    )
    publish_service.get_device_binding_by_id.return_value = Mock(
        device_id='BOT-old'
    )
    baas_service.resolve_container_provider.return_value = 'teclaw'
    bot_service = Mock()
    bot_service.get_bot_by_address.return_value = {'bot_id': 'bot-source'}
    svc._bot_service = bot_service
    svc._execute_first_release = AsyncMock(return_value='FIRST')

    # Delivery 1: candidate STOPPED (teclaw) → retire old + first release.
    baas_service.get_bot.return_value = {'status': 'STOPPED'}
    assert await svc.execute_release_phase(publish_record, operator='op') == 'FIRST'

    # Redelivery: the retired bot now reads gone → first release, NO second destroy.
    baas_service.get_bot.return_value = {'status': 'RELEASED'}
    assert await svc.execute_release_phase(publish_record, operator='op') == 'FIRST'

    build_service.retire_superseded_bot.assert_called_once_with('BOT-old', operator='op')
    assert svc._execute_first_release.await_count == 2


@pytest.mark.asyncio
async def test_execute_release_phase_unhandled_decision_fails_loudly():
    """The dispatch is exhaustive: a new/unknown OnlineDeployDecision must fail
    the publish loudly, never silently fall through to first-release."""
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    publish_record = _make_publish_record(
        source_bot_id='bot-source', ext={'migration_path': '/m'}
    )
    bot_service = Mock()
    bot_service.get_bot_by_address.return_value = {'bot_id': 'bot-source'}
    svc._bot_service = bot_service
    svc._decide_online_deploy = Mock(return_value="BOGUS_DECISION")
    svc._execute_first_release = AsyncMock()
    svc._execute_upgrade_release = AsyncMock()
    # Stub the failure-handling plumbing so the guard's raise surfaces as a
    # FAILED publish result (the process fails), not a silent first-release.
    svc._get_latest_ext = Mock(return_value={})
    svc._clear_retry_flag = Mock()
    svc._update_publish_status = Mock()

    result = await svc.execute_release_phase(publish_record, operator='op')

    assert result.status == PublishStatus.FAILED
    assert result.failure.code == "DEPLOYMENT_FAILED"
    assert "BOGUS_DECISION" not in result.message
    svc._execute_first_release.assert_not_awaited()
    svc._execute_upgrade_release.assert_not_awaited()


@pytest.mark.asyncio
async def test_retry_clears_retry_flag_when_restart_submit_fails():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    ext = {
        'source_status': PublishStatus.VALIDATE_PUB.value,
        'retry': False,
        'binding': {'verify': 123},
    }
    records = [
        _make_publish_record(status=PublishStatus.FAILED.value, ext=ext.copy()),
        _make_publish_record(status=PublishStatus.FAILED.value, ext=ext.copy()),
        _make_publish_record(status=PublishStatus.VALIDATE_PUB.value, ext={**ext, 'retry': True}),
    ]
    publish_service.get_publish_by_id.side_effect = records
    publish_service.update_publish_status_with_ext.return_value = _make_publish_record(
        status=PublishStatus.VALIDATE_PUB.value,
        ext={**ext, 'retry': True},
    )
    svc.execute_restart = AsyncMock(return_value={'success': False, 'message': 'submit failed'})

    result = await svc.retry(publish_id=1, operator='u1')

    assert result.message == 'Retry failed: submit failed'
    rollback_ext = publish_service.update_publish_status_with_ext.call_args.kwargs['ext']
    assert rollback_ext['retry'] is True
    publish_service.mutate_publish_ext.assert_called_once()
    cleared_ext = {**ext, 'retry': True}
    publish_service.mutate_publish_ext.call_args.args[1](cleared_ext)
    assert 'retry' not in cleared_ext
    assert cleared_ext['source_status'] == PublishStatus.VALIDATE_PUB.value


@pytest.mark.asyncio
async def test_retry_restart_enqueues_progress_poll_on_success():
    """Regression for #162 (secondary orphan): a successful BaaS-restart retry must
    enqueue the durable progress poll so the retried *_PUB record self-drives out of
    its wait state without user /sync (or /restart_status) polling."""
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    ext = {
        'source_status': PublishStatus.VALIDATE_PUB.value,
        'retry': False,
        'binding': {'verify': 123},
    }
    records = [
        _make_publish_record(status=PublishStatus.FAILED.value, ext=ext.copy()),
        _make_publish_record(status=PublishStatus.FAILED.value, ext=ext.copy()),
        _make_publish_record(status=PublishStatus.VALIDATE_PUB.value, ext={**ext, 'retry': True}),
    ]
    publish_service.get_publish_by_id.side_effect = records
    publish_service.update_publish_status_with_ext.return_value = _make_publish_record(
        status=PublishStatus.VALIDATE_PUB.value,
        ext={**ext, 'retry': True},
    )
    svc.execute_restart = AsyncMock(return_value={'success': True, 'message': 'ok', 'stage': 'verify'})

    result = await svc.retry(publish_id=1, operator='u1')

    assert result.action == 'restart'
    # Both polls were enqueued for this record; the retry flag was NOT cleared.
    enqueued = [c.args[0] for c in svc._task_queue_service.enqueue.call_args_list]
    assert enqueued == [PROGRESS_POLL_TASK, RESTART_POLL_TASK]
    for call in svc._task_queue_service.enqueue.call_args_list:
        assert call.args[1] == {'publish_id': 1}
    publish_service.update_publish_ext.assert_not_called()


@pytest.mark.asyncio
async def test_retry_restart_from_success_enqueues_restart_poll():
    """A restart retry whose rollback target is SUCCESS is outside
    _POLL_ACTIVE_STATES, so the progress poll completes immediately and cannot
    drive it. Without the restart poll this path still depended on a client
    calling /restart_status — leaving ext.restart.restarting set and a recreated
    binding PENDING."""
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    ext = {
        'source_status': PublishStatus.SUCCESS.value,
        'retry': False,
        'binding': {'online': 123},
    }
    records = [
        _make_publish_record(status=PublishStatus.FAILED.value, ext=ext.copy()),
        _make_publish_record(status=PublishStatus.FAILED.value, ext=ext.copy()),
        _make_publish_record(status=PublishStatus.SUCCESS.value, ext={**ext, 'retry': True}),
    ]
    publish_service.get_publish_by_id.side_effect = records
    publish_service.update_publish_status_with_ext.return_value = _make_publish_record(
        status=PublishStatus.SUCCESS.value,
        ext={**ext, 'retry': True},
    )
    svc.execute_restart = AsyncMock(return_value={'success': True, 'message': 'ok', 'stage': 'online'})

    result = await svc.retry(publish_id=1, operator='u1')

    assert result.action == 'restart'
    enqueued = [c.args[0] for c in svc._task_queue_service.enqueue.call_args_list]
    assert RESTART_POLL_TASK in enqueued


@pytest.mark.asyncio
async def test_retry_restart_does_not_enqueue_poll_when_submit_fails():
    """The poll must only be enqueued when the restart actually submitted; a failed
    submit clears the retry flag and leaves the queue untouched."""
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    ext = {
        'source_status': PublishStatus.VALIDATE_PUB.value,
        'retry': False,
        'binding': {'verify': 123},
    }
    records = [
        _make_publish_record(status=PublishStatus.FAILED.value, ext=ext.copy()),
        _make_publish_record(status=PublishStatus.FAILED.value, ext=ext.copy()),
        _make_publish_record(status=PublishStatus.VALIDATE_PUB.value, ext={**ext, 'retry': True}),
    ]
    publish_service.get_publish_by_id.side_effect = records
    publish_service.update_publish_status_with_ext.return_value = _make_publish_record(
        status=PublishStatus.VALIDATE_PUB.value,
        ext={**ext, 'retry': True},
    )
    svc.execute_restart = AsyncMock(return_value={'success': False, 'message': 'submit failed'})

    await svc.retry(publish_id=1, operator='u1')

    svc._task_queue_service.enqueue.assert_not_called()


@pytest.mark.asyncio
async def test_execute_rollback_enqueues_progress_poll_for_target():
    """Regression for #162: execute_rollback must enqueue the durable progress poll
    on the TARGET record, so the rollback advances ONLINE_PUB → SUCCESS through the
    durable queue instead of depending on user /sync polling (which became read-only
    in #105). Under all-auto approval (#197) there is no client approve — the runner
    issues the auto-approved rollback deploy and the poll drives it to terminal."""
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))

    target_id = 5319
    current_id = 42
    online_binding_id = 77
    baas_publish_id = 999

    target_record = _make_publish_record(
        id=target_id, status=PublishStatus.SUCCESS.value, version=7,
    )
    current_record = _make_publish_record(
        id=current_id, status=PublishStatus.DRAFT.value, source_bot_id='bot-source',
    )
    publish_service.get_publish_by_id.side_effect = lambda pid: {
        target_id: target_record, current_id: current_record,
    }[pid]

    target_ext = {
        'migration_path': '/tmp/m',
        'config_artifact': {'schema_version': 3},
        'skills_manifest': {
            'schema_version': 1,
            'engine': 'openclaw',
            'active_layout': 'pool',
            'layout_contract_version': 'skills-pool-p3-v1',
            'center_skills': [{
                'runtime_name': 'pdf',
                'skill_uuid': '00000000-0000-4000-8000-000000000001',
                'sc_version_number': '1.0.0',
                'mcp_dependencies': [],
            }],
            'shared_corpora': [
                {
                    'corpus': 'repo',
                    'runtime_path': '/home/admin/.openclaw/workspace/skills-pool/skills-repo',
                    'store_prefix': 'skills-repo/b1',
                    'layout_contract_version': 'skills-pool-p3-v1',
                    'permission': 'read_only',
                    'snapshot_policy': 'exclude',
                },
                {
                    'corpus': 'center',
                    'runtime_path': '/home/admin/.openclaw/workspace/skills-pool/skill-center',
                    'store_prefix': 'aidesktop/aidesktop_pre/bolt_shared/skills-center',
                    'layout_contract_version': 'skills-pool-p3-v1',
                    'permission': 'read_only',
                    'snapshot_policy': 'exclude',
                },
            ],
        },
        'binding': {PublishStage.ONLINE.value: online_binding_id},
        'publish': {},
    }
    svc._get_latest_ext = Mock(return_value=target_ext)
    publish_service.get_device_binding_by_id.return_value = Mock(device_id='BOT-online')
    bot_service.get_bot_by_address.return_value = {'bot_id': 'bot-source'}
    build_service.upgrade_async = AsyncMock(return_value={'publish_id': baas_publish_id})
    build_service.generate_request_id.return_value = 'rid'
    svc._update_publish_status = Mock()

    result = await svc.execute_rollback(
        current_publish_id=current_id,
        target_publish_id=target_id,
        operator='u1',
    )

    assert result.publish_id == target_id
    assert result.status == PublishStatus.ONLINE_PUB
    # The poll targets the rollback TARGET (not the current) record.
    svc._task_queue_service.enqueue.assert_called_once()
    args = svc._task_queue_service.enqueue.call_args.args
    assert args[0] == PROGRESS_POLL_TASK
    assert args[1] == {'publish_id': target_id}
    assert build_service.upgrade_async.await_args.kwargs['ext_info'] == {
        'skills_manifest': target_ext['skills_manifest']
    }
    # #197 all-auto: the rollback path never performs a client-side approve.
    svc._baas_service.approve_publish.assert_not_called()


def test_handle_sync_failure_clears_retry_flag_and_stores_source_status_value():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    ext = {
        'retry': True,
        'source_status': PublishStatus.ONLINE_PUB.value,
        'restart': {'online': '456', 'restarting': True},
    }

    result = svc._handle_sync_failure(
        publish_id=1,
        current_status=PublishStatus.ONLINE_PUB,
        ext=ext,
        progress={'status': 'FAILED', 'failed_devices': [{'id': 'd1'}]},
        baas_publish_id=456,
    )

    assert result.status == PublishStatus.FAILED
    publish_service.update_publish_status_with_ext.assert_called_once()
    updated_ext = publish_service.update_publish_status_with_ext.call_args.kwargs['ext']
    assert 'retry' not in updated_ext
    assert 'restarting' not in updated_ext['restart']
    assert updated_ext['source_status'] == PublishStatus.ONLINE_PUB.value
    assert updated_ext['error_message'] == 'BaaS publish failed: 1 device(s) failed'


def test_handle_sync_failure_cas_loses_race_reports_reconciled_record():
    # Concurrent reconcile of a terminal BaaS FAILED outcome: the loser's
    # conditional update returns no rows after the winner already marked the
    # record FAILED; it must report the reconciled record, not raise.
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    reconciled_record = _make_publish_record(
        id=41,
        status=PublishStatus.FAILED.value,
        ext={"restart": {"online": 456}},
    )
    publish_service.get_publish_by_id.return_value = reconciled_record
    publish_service.update_publish_status_with_ext.side_effect = PublishNotFoundError(
        "Publish record not found or source status mismatch: publish_id=41, "
        "expected source_status=success"
    )

    progress = {"status": "FAILED", "failed_devices": [{"id": "d1"}]}
    result = svc._handle_sync_failure(
        publish_id=41,
        current_status=PublishStatus.SUCCESS,
        ext={"restart": {"online": 456, "restarting": True}},
        progress=progress,
        baas_publish_id=456,
    )

    assert result.status == PublishStatus.FAILED
    assert "already reconciled by a concurrent writer" in result.message
    assert result.data == progress


def test_handle_sync_failure_cas_loses_ext_only_race_keeps_failure_pending():
    # Ext-only concurrent write while the record is still at SUCCESS: the FAILED
    # marking is NOT reconciled, so the result must not carry the terminal
    # progress payload that would make the restart poll give up.
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    conflicted_record = _make_publish_record(
        id=43,
        status=PublishStatus.SUCCESS.value,
        ext={"restart": {"online": 456, "restarting": True}},
    )
    publish_service.get_publish_by_id.return_value = conflicted_record
    publish_service.update_publish_status_with_ext.side_effect = PublishNotFoundError(
        "Publish record not found or source status mismatch: publish_id=43, "
        "expected source_status=success"
    )

    progress = {"status": "FAILED", "failed_devices": [{"id": "d1"}]}
    result = svc._handle_sync_failure(
        publish_id=43,
        current_status=PublishStatus.SUCCESS,
        ext={"restart": {"online": 456, "restarting": True}},
        progress=progress,
        baas_publish_id=456,
    )

    assert result.status == PublishStatus.SUCCESS
    assert "retry pending" in result.message
    assert result.data is None


def test_handle_sync_failure_cas_lose_still_raises_when_record_missing():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    publish_service.get_publish_by_id.return_value = None
    publish_service.update_publish_status_with_ext.side_effect = PublishNotFoundError("gone")

    with pytest.raises(PublishNotFoundError):
        svc._handle_sync_failure(
            publish_id=42,
            current_status=PublishStatus.SUCCESS,
            ext={},
            progress={"status": "FAILED", "failed_devices": []},
            baas_publish_id=456,
        )


# ---------------------------------------------------------------------------
# Task 12: build-phase producer selection + de-hardcoded device_provider
# ---------------------------------------------------------------------------

from agentclaw.community.core.service_bot.services.deploy.producer import (  # noqa: E402
    DeployArtifact,
    DeployArtifactProducer,
    DeployArtifactProducerRouter,
)


class _StubProducer(DeployArtifactProducer):
    def __init__(self, ext: dict) -> None:
        self.ext = ext
        self.calls = []

    def produce_artifact(self, request) -> DeployArtifact:
        self.calls.append(request)
        return DeployArtifact(success=True, ext=self.ext)


def _build_svc_with_router(router, bot, provider="baas", **publish_flow_kwargs):
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    # Container is resolved by querying baas (provider != engine). Tests stub the
    # resolved token directly; the binding-lookup + device probe is covered in
    # test_baas_service_resolve_container.py.
    baas_service.resolve_container_provider.return_value = provider
    bot_service = Mock()
    bot_service.get_bot_by_address.return_value = bot
    # teclaw build runs the file-promotion gather; default it to a no-op (empty
    # snapshot) so the build-phase routing assertions aren't perturbed. The gather
    # itself is covered by test_stage_teclaw_files_* and the endpoint test.
    from agentclaw.community.core.service_bot.services.deploy.teclaw_file_promotion import (
        PromotedRefs,
    )
    promo = Mock()
    promo.stage_files = AsyncMock(return_value=PromotedRefs())
    svc = _pf(
        publish_service, build_service, baas_service, bot_service,
        producer_router=router,
        teclaw_file_promotion=promo,
        **publish_flow_kwargs,
    )
    # Avoid touching real status/ext plumbing — isolate the build phase.
    svc._ext_state.get_latest_ext = Mock(return_value={})
    artifact_commit = Mock()
    svc._ext_state.commit_built_artifact = artifact_commit
    # Existing assertions read this historical attribute; both names point at
    # the same call recorder while build now commits through the Offline fence.
    svc._ext_state.update_status = artifact_commit
    svc._ext_state.owner_id = Mock(return_value="u1")
    publish_service.update_publish_status = Mock()
    return svc, publish_service


@pytest.mark.asyncio
async def test_build_phase_routes_arca_and_merges_mount_ext():
    arca = _StubProducer({"migration_path": "/m/3", "build_target_path": "/t/3"})
    teclaw = _StubProducer({"artifact_path": "oss://a", "content_hash": "sha256:x"})
    router = DeployArtifactProducerRouter(
        providers={"baas": arca, "teclaw": teclaw}, default_provider_key="baas"
    )
    bot = {
        "bot_id": "b1",
        "owner_id": "owner-1",
        "active_engine": "openclaw",
        "env": "prod",
    }
    svc, _ = _build_svc_with_router(router, bot)

    record = _make_publish_record(status=PublishStatus.DRAFT.value, version=3)
    await svc.execute_build_phase(record, "op")

    # openclaw → baas → ARCA producer; teclaw stub untouched.
    assert len(arca.calls) == 1
    assert dict(arca.calls[0].bot) == bot
    assert arca.calls[0].version == 3
    assert teclaw.calls == []
    # ARCA ext carries the mount chain unchanged (the durable record).
    ext_written = svc._ext_state.update_status.call_args.kwargs["ext"]
    assert ext_written["migration_path"] == "/m/3"
    assert ext_written["build_target_path"] == "/t/3"


@pytest.mark.asyncio
async def test_build_phase_projects_skills_only_before_artifact_build():
    arca = _StubProducer({"migration_path": "/m/3"})
    router = DeployArtifactProducerRouter(
        providers={"baas": arca}, default_provider_key="baas"
    )
    runtime_projector = AsyncMock()
    bot = {
        "bot_id": "b1",
        "owner_id": "owner-1",
        "active_engine": "openclaw",
        "env": "prod",
    }
    svc, _ = _build_svc_with_router(
        router,
        bot,
        runtime_projector=runtime_projector,
    )

    record = _make_publish_record(status=PublishStatus.DRAFT.value, version=3)
    await svc.execute_build_phase(record, "op")

    runtime_projector.project.assert_awaited_once_with(
        bot_id="b1",
        owner_id="owner-1",
        scope=ProjectionScope(skills=True),
    )
    assert len(arca.calls) == 1
    assert dict(arca.calls[0].bot) == bot
    assert arca.calls[0].version == 3


@pytest.mark.asyncio
async def test_build_phase_continues_when_runtime_projection_is_unavailable():
    arca = _StubProducer({"migration_path": "/m/3"})
    router = DeployArtifactProducerRouter(
        providers={"baas": arca}, default_provider_key="baas"
    )
    runtime_projector = AsyncMock()
    runtime_projector.project.side_effect = RuntimeError(
        "runtime projection unavailable"
    )
    svc, _ = _build_svc_with_router(
        router,
        {
            "bot_id": "b1",
            "owner_id": "owner-1",
            "active_engine": "openclaw",
            "env": "prod",
        },
        runtime_projector=runtime_projector,
    )

    record = _make_publish_record(status=PublishStatus.DRAFT.value, version=3)
    result = await svc.execute_build_phase(record, "op")

    # Service Artifact is a frozen published deliverable; it must not be
    # blocked by transient current-runtime projection drift.
    assert result.status == PublishStatus.BUILT
    assert len(arca.calls) == 1
    assert arca.calls[0].bot["bot_id"] == "b1"
    assert arca.calls[0].version == 3


@pytest.mark.asyncio
async def test_build_phase_routes_external_and_merges_artifact_ext():
    arca = _StubProducer({"migration_path": "/m"})
    teclaw = _StubProducer(
        {"config_artifact": {"schema_version": 2}, "content_hash": "sha256:y", "engine_ext": {"k": 1}}
    )
    router = DeployArtifactProducerRouter(
        providers={"baas": arca, "teclaw": teclaw}, default_provider_key="baas"
    )
    bot = {
        "bot_id": "b2",
        "owner_id": "owner-1",
        "active_engine": "teclaw",
        "env": "prod",
    }
    runtime_projector = AsyncMock()
    svc, _ = _build_svc_with_router(
        router,
        bot,
        provider="teclaw",
        runtime_projector=runtime_projector,
    )

    record = _make_publish_record(status=PublishStatus.DRAFT.value, version=2)
    await svc.execute_build_phase(record, "op")

    # baas reports a TECLAW container → teclaw producer.
    assert len(teclaw.calls) == 1
    assert dict(teclaw.calls[0].bot) == bot
    assert teclaw.calls[0].version == 2
    assert arca.calls == []
    runtime_projector.project.assert_awaited_once_with(
        bot_id="b2",
        owner_id="owner-1",
        scope=ProjectionScope(skills=True),
    )
    # external pins the refs-only artifact onto ext (no mount chain). The teclaw
    # file-promotion gather merges its (here empty) snapshot into the artifact,
    # so the resources/identity_files keys are present (empty).
    ext_written = svc._ext_state.update_status.call_args.kwargs["ext"]
    assert ext_written["config_artifact"] == {
        "schema_version": 2, "resources": [], "identity_files": [],
    }
    assert ext_written["content_hash"] == "sha256:y"
    assert ext_written["engine_ext"] == {"k": 1}


@pytest.mark.asyncio
async def test_build_commit_fences_exact_center_skills_before_built_status():
    skill_uuid = "11111111-1111-4111-8111-111111111111"
    teclaw = _StubProducer(
        {
            "config_artifact": {
                "schema_version": 4,
                "engine_type": "teclaw",
                "skills": [
                    {
                        "name": "center",
                        "scope": "shared",
                        "store": "skill-center",
                        "path": f"{skill_uuid}/2.0.0",
                    }
                ],
                "stores": {
                    "skill-center": {
                        "type": "oss",
                        "bucket": "bucket",
                        "base": "skills-center",
                    }
                },
            }
        }
    )
    router = DeployArtifactProducerRouter(
        providers={"teclaw": teclaw}, default_provider_key="teclaw"
    )
    bot = {
        "bot_id": "b2",
        "owner_id": "owner-1",
        "active_engine": "teclaw",
        "env": "prod",
    }
    svc, _ = _build_svc_with_router(router, bot, provider="teclaw")

    result = await svc.execute_build_phase(
        _make_publish_record(status=PublishStatus.DRAFT.value, version=2), "op"
    )

    assert result.status == PublishStatus.BUILT
    assert svc._ext_state.commit_built_artifact.call_args.kwargs[
        "center_skill_uuids"
    ] == (skill_uuid,)


@pytest.mark.asyncio
async def test_build_phase_failed_artifact_returns_failed_result():
    class _Fail(DeployArtifactProducer):
        def produce_artifact(self, request):
            return DeployArtifact(success=False, message="boom")

    router = DeployArtifactProducerRouter(
        providers={"baas": _Fail()}, default_provider_key="baas"
    )
    svc, _ = _build_svc_with_router(
        router,
        {
            "bot_id": "b",
            "owner_id": "owner-1",
            "active_engine": "openclaw",
            "env": "prod",
        },
    )
    record = _make_publish_record(status=PublishStatus.DRAFT.value, version=1)

    # The build phase catches failures and returns a FAILED result (not raises),
    # surfacing the producer's message.
    result = await svc.execute_build_phase(record, "op")
    assert result.status == PublishStatus.FAILED
    assert "boom" not in result.message
    assert result.failure is not None


def test_create_release_binding_uses_resolved_provider_for_external():
    publish_service = Mock()
    publish_service.create_device_binding.return_value = 77
    svc = _pf(publish_service, Mock(), Mock(), Mock(), _arca_router())
    # baas reports a TECLAW container for this bot.
    svc._baas_service.resolve_container_provider = Mock(return_value="teclaw")

    binding_id = svc.create_release_binding(
        bot={"bot_id": "b", "entity_id": "u", "active_engine": "teclaw"},
        bot_uuid="BOT-1",
        baas_publish_id=9,
        operator="op",
    )

    assert binding_id == 77
    # The binding records the resolved provider, not the old hardcoded "baas".
    assert publish_service.create_device_binding.call_args.kwargs["device_provider"] == "teclaw"


def test_create_release_binding_defaults_provider_to_baas():
    publish_service = Mock()
    publish_service.create_device_binding.return_value = 1
    svc = _pf(publish_service, Mock(), Mock(), Mock(), _arca_router())
    # baas does not report a teclaw container → default baas.
    svc._baas_service.resolve_container_provider = Mock(return_value="baas")

    binding_id = svc.create_release_binding(
        bot={"bot_id": "b", "active_engine": "openclaw"},
        bot_uuid="BOT-1",
        baas_publish_id=9,
        operator="op",
    )

    assert binding_id == 1
    assert publish_service.create_device_binding.call_args.kwargs["device_provider"] == "baas"


def _setup_restart(svc, record, bot_uuid="BOT-x"):
    """Wire the resolution mocks execute_restart re-reads from publish_id."""
    svc._publish_service.get_publish_by_id = Mock(return_value=record)
    svc._publish_service.get_device_binding_by_id = Mock(
        return_value=Mock(device_id=bot_uuid)
    )
    svc._bot_service.get_bot_by_address = Mock(return_value={"bot_id": "b", "entity_id": "u"})
    svc._mutate_and_update_ext = Mock()
    svc.refresh_publish_handle = Mock()


@pytest.mark.asyncio
async def test_restart_sets_restarting_flag_in_ext():
    """Test that execute_restart sets ext.restart.restarting = True at the start."""
    publish_service = Mock()
    build_service = Mock()
    build_service.upgrade_async = AsyncMock(return_value={"publish_id": 100})
    baas_service = Mock()
    svc = _pf(
        publish_service, build_service, baas_service, Mock(), _arca_router(build_service)
    )

    record = _make_publish_record(
        status=PublishStatus.SUCCESS.value,
        ext={
            "binding": {"online": 1},
            "migration_path": "/path/to/artifact",
            "sbot_pin_image": True,
            "sbot_docker_image": "registry/arca:v2",
        },
    )
    _setup_restart(svc, record)

    # Track the mutator calls
    mutate_calls = []

    def track_mutate(publish_id, mutator):
        test_ext = {}
        mutator(test_ext)
        mutate_calls.append(test_ext)
        # Return the ext for the real call (which is mocked anyway)
        return test_ext

    svc._mutate_and_update_ext = Mock(side_effect=track_mutate)

    # Mock the operation runner's complete_operation to avoid DB issues
    svc._operation_runner.complete_operation = Mock()

    # Use async mock for acquire_deploy_workflow via MonkeyPatch
    async def mock_acquire(runner, publish_id, kind, stage, operator, issue, **kwargs):
        # Create a simple object with the required attributes
        from types import SimpleNamespace
        return SimpleNamespace(id=1, baas_publish_id=100, bot_uuid="BOT-x")

    with pytest.MonkeyPatch.context() as m:
        m.setattr(
            "agentclaw.community.core.service_bot.services.publish_flow.restart_mixin.acquire_deploy_workflow",
            mock_acquire,
        )
        result = await svc.execute_restart(publish_id=1, stage="online", operator="op")

    assert result["success"] is True

    # Verify the restarting flag was set in the first mutate call
    assert len(mutate_calls) >= 1
    first_ext = mutate_calls[0]
    assert first_ext.get("restart", {}).get("restarting") is True


@pytest.mark.asyncio
@pytest.mark.parametrize("in_place", [False, True])
async def test_restart_recreate_threads_config_artifact(in_place):
    # On BOT_NOT_FOUND, restart recreates via release_async (the crash-safe
    # recreate leg) — which for a teclaw bot must carry the frozen artifact
    # (from ext), not an empty config. The creation must return bot_uuid (the
    # recreate mints a NEW bot + binding; it never reuses the gone one).
    publish_service = Mock()
    publish_service.create_device_binding.return_value = 55
    build_service = Mock()
    build_service.upgrade_async = AsyncMock(
        return_value={"success": False, "error_code": "BOT_NOT_FOUND"}
    )
    build_service.release_async = AsyncMock(
        return_value={"publish_id": 99, "bot_uuid": "BOT-recreated"}
    )
    baas_service = Mock()
    svc = _pf(
        publish_service, build_service, baas_service, Mock(), _arca_router(build_service)
    )

    artifact = {"schema_version": 2, "skills": []}
    record = _make_publish_record(
        status=PublishStatus.SUCCESS.value,
        ext={
            "binding": {"online": 1},
            "config_artifact": artifact,
            "sbot_pin_image": True,
            "sbot_docker_image": "registry/arca:v2",
        },
    )
    _setup_restart(svc, record)

    result = await svc.execute_restart(publish_id=1, stage="online", operator="op", in_place=in_place)
    assert result["success"] is True
    assert build_service.release_async.await_args.kwargs["in_place"] is in_place
    assert build_service.release_async.await_args.kwargs["delivery"].config_artifact == artifact
    assert build_service.release_async.await_args.kwargs["docker_image"] == "registry/arca:v2"
    # The recreate minted a fresh binding for the new bot.
    assert publish_service.create_device_binding.call_args.kwargs["device_id"] == "BOT-recreated"
    # BOT_NOT_FOUND = the record is already gone → nothing to retire.
    build_service.retire_superseded_bot.assert_not_called()


@pytest.mark.asyncio
async def test_restart_teclaw_not_live_target_retires_then_recreates():
    # A teclaw online bot in STOPPED can't be rebuilt by an UPDATE, so the
    # restart must retire it and recreate — never leaving it as an orphan.
    publish_service = Mock()
    publish_service.create_device_binding.return_value = 55
    build_service = Mock()
    build_service.upgrade_async = AsyncMock()  # must NOT be issued
    build_service.release_async = AsyncMock(
        return_value={"publish_id": 99, "bot_uuid": "BOT-new"}
    )
    baas_service = Mock()
    baas_service.get_bot.return_value = {"status": "STOPPED"}
    baas_service.resolve_container_provider.return_value = "teclaw"
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))
    record = _make_publish_record(
        status=PublishStatus.SUCCESS.value,
        ext={"binding": {"online": 1}, "config_artifact": {"skills": []}},
    )
    _setup_restart(svc, record, bot_uuid="BOT-old")

    result = await svc.execute_restart(publish_id=1, stage="online", operator="op")

    assert result["success"] is True
    build_service.retire_superseded_bot.assert_called_once_with("BOT-old", operator="op")
    build_service.upgrade_async.assert_not_awaited()
    build_service.release_async.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("in_place", [False, True])
async def test_restart_first_release_target_releases_stale_binding_no_retire(in_place):
    # A restart whose target is already RELEASED/DESTROYING (e.g. an external BaaS
    # deletion) → FIRST_RELEASE → recreate. No bot to destroy, but the old ACTIVE
    # binding must still be released (destroy_publish_id=None) so it does not
    # linger pointing at the gone bot after ext.binding is rewritten.
    publish_service = Mock()
    publish_service.create_device_binding.return_value = 55
    build_service = Mock()
    build_service.upgrade_async = AsyncMock()  # must NOT be issued
    build_service.release_async = AsyncMock(
        return_value={"publish_id": 99, "bot_uuid": "BOT-new"}
    )
    baas_service = Mock()
    baas_service.get_bot.return_value = {"status": "RELEASED"}
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))
    record = _make_publish_record(
        status=PublishStatus.SUCCESS.value,
        ext={"binding": {"online": 1}, "config_artifact": {"skills": []}},
    )
    _setup_restart(svc, record, bot_uuid="BOT-old")
    svc._release_binding = Mock()

    result = await svc.execute_restart(publish_id=1, stage="online", operator="op", in_place=in_place)

    assert result["success"] is True
    build_service.retire_superseded_bot.assert_not_called()  # bot already gone
    build_service.upgrade_async.assert_not_awaited()
    build_service.release_async.assert_awaited_once()  # recreate
    assert build_service.release_async.await_args.kwargs["in_place"] is in_place
    # Old binding released with no destroy id (nothing was destroyed).
    svc._release_binding.assert_called_once_with(1, destroy_publish_id=None)


@pytest.mark.asyncio
@pytest.mark.parametrize("in_place", [False, True])
async def test_restart_baas_not_live_target_upgrades_in_place(in_place):
    # A baas/ARCA online bot in FAILED is rebuilt in place by the UPDATE, so the
    # restart upgrades (reuses the bot) — no recreate, no retire.
    publish_service = Mock()
    build_service = Mock()
    build_service.upgrade_async = AsyncMock(
        return_value={"publish_id": 77, "bot_uuid": "BOT-old"}
    )
    build_service.release_async = AsyncMock()  # must NOT be called
    baas_service = Mock()
    baas_service.get_bot.return_value = {"status": "FAILED"}
    baas_service.resolve_container_provider.return_value = "baas"
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))
    record = _make_publish_record(
        status=PublishStatus.SUCCESS.value,
        ext={
            "binding": {"online": 1},
            "migration_path": "/m/1",
            "sbot_pin_image": True,
            "sbot_docker_image": "registry/arca:v2",
        },
    )
    _setup_restart(svc, record, bot_uuid="BOT-old")

    result = await svc.execute_restart(publish_id=1, stage="online", operator="op", in_place=in_place)

    assert result["success"] is True
    build_service.upgrade_async.assert_awaited_once()
    assert build_service.upgrade_async.await_args.kwargs["docker_image"] == "registry/arca:v2"
    assert build_service.upgrade_async.await_args.kwargs["in_place"] is in_place
    build_service.release_async.assert_not_awaited()
    build_service.retire_superseded_bot.assert_not_called()


@pytest.mark.asyncio
async def test_restart_device_not_found_fallback_retires_then_recreates():
    # Secondary net: proactive status said reusable (ACTIVE) but the UPDATE hit a
    # gone device (DEVICE_NOT_FOUND) → retire the lingering record, then recreate.
    publish_service = Mock()
    publish_service.create_device_binding.return_value = 55
    build_service = Mock()
    build_service.upgrade_async = AsyncMock(
        return_value={"success": False, "error_code": "DEVICE_NOT_FOUND"}
    )
    build_service.release_async = AsyncMock(
        return_value={"publish_id": 99, "bot_uuid": "BOT-new"}
    )
    baas_service = Mock()
    baas_service.get_bot.return_value = {"status": "ACTIVE"}
    baas_service.resolve_container_provider.return_value = "baas"
    build_service.retire_superseded_bot.return_value = 424  # destroy publish id
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))
    record = _make_publish_record(
        status=PublishStatus.SUCCESS.value,
        ext={"binding": {"online": 1}, "config_artifact": {"skills": []}},
    )
    _setup_restart(svc, record, bot_uuid="BOT-old")
    svc._release_binding = Mock()

    result = await svc.execute_restart(publish_id=1, stage="online", operator="op")

    assert result["success"] is True
    build_service.retire_superseded_bot.assert_called_once_with("BOT-old", operator="op")
    # The lingering bot's stale binding (id 1) is released, stashing the destroy id.
    svc._release_binding.assert_called_once_with(1, destroy_publish_id=424)
    build_service.release_async.assert_awaited_once()


@pytest.mark.asyncio
async def test_restart_bot_not_found_fallback_releases_binding_no_retire():
    # Secondary net: proactive status said reusable (ACTIVE) but the UPDATE raced
    # with deletion and returned BOT_NOT_FOUND (bot fully gone). No retire, but the
    # record's stale binding (id 1) must still be released (destroy_publish_id=None)
    # so it does not linger ACTIVE after the recreate rewrites ext.binding.
    publish_service = Mock()
    publish_service.create_device_binding.return_value = 55
    build_service = Mock()
    build_service.upgrade_async = AsyncMock(
        return_value={"success": False, "error_code": "BOT_NOT_FOUND"}
    )
    build_service.release_async = AsyncMock(
        return_value={"publish_id": 99, "bot_uuid": "BOT-new"}
    )
    baas_service = Mock()
    baas_service.get_bot.return_value = {"status": "ACTIVE"}
    baas_service.resolve_container_provider.return_value = "baas"
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))
    record = _make_publish_record(
        status=PublishStatus.SUCCESS.value,
        ext={"binding": {"online": 1}, "config_artifact": {"skills": []}},
    )
    _setup_restart(svc, record, bot_uuid="BOT-old")
    svc._release_binding = Mock()

    result = await svc.execute_restart(publish_id=1, stage="online", operator="op")

    assert result["success"] is True
    build_service.retire_superseded_bot.assert_not_called()  # bot already gone
    svc._release_binding.assert_called_once_with(1, destroy_publish_id=None)
    build_service.release_async.assert_awaited_once()


@pytest.mark.asyncio
async def test_restart_and_recreate_preserve_frozen_pool_layout():
    publish_service = Mock()
    publish_service.create_device_binding.return_value = 55
    build_service = Mock()
    build_service.upgrade_async = AsyncMock(
        return_value={"success": False, "error_code": "BOT_NOT_FOUND"}
    )
    build_service.release_async = AsyncMock(
        return_value={"publish_id": 99, "bot_uuid": "BOT-recreated"}
    )
    svc = _pf(
        publish_service, build_service, Mock(), Mock(), _arca_router(build_service)
    )
    record = _make_publish_record(
        status=PublishStatus.SUCCESS.value,
        ext={
            "binding": {"online": 1},
            "migration_path": "/snapshot/2/openclaw",
            "skills_manifest": {
                "schema_version": 1,
                "engine": "openclaw",
                "active_layout": "pool",
                "layout_contract_version": "skills-pool-p3-v1",
            },
        },
    )
    _setup_restart(svc, record)

    await svc.execute_restart(publish_id=1, stage="online", operator="op")

    expected = {
        "AGENTCLAW_SKILLS_LAYOUT": "pool",
        "AGENTCLAW_SKILLS_LAYOUT_CONTRACT_VERSION": "skills-pool-p3-v1",
        "AGENTCLAW_SKILLS_LAYOUT_PHASE": "pool_active",
    }
    assert build_service.upgrade_async.await_args.kwargs["extra_envs"] == expected
    assert build_service.release_async.await_args.kwargs["extra_envs"] == expected


# ── Task 9: restart reads stored per-stage overrides ─────────────────────────

def _enriched_artifact(stage="release", channels=None):
    art = {
        "engine_type": "teclaw",
        "engine_ext": {"bot_id": "b2", "owner_id": "u1", "stage": stage},
    }
    if channels is not None:
        art["engine_overrides"] = channels
    return art


@pytest.mark.asyncio
async def test_restart_verify_delivers_stored_verify_overrides_not_online():
    # Retry-hole regression: even though online overrides are also stored (and the
    # base may have last been restamped to release), restarting VERIFY must deliver
    # the VERIFY channels + canary stamp — never the online ones.
    build_service = Mock()
    build_service.generate_request_id = Mock(return_value="rid")
    build_service.upgrade_async = AsyncMock(return_value={"publish_id": 9})
    svc = _pf(Mock(), build_service, Mock(), Mock(), _arca_router(build_service))
    svc.refresh_publish_handle = Mock()
    svc._mutate_and_update_ext = Mock()
    svc.approve_baas_publish = Mock()

    record = _make_publish_record(
        status=PublishStatus.SUCCESS.value,
        ext={
            "binding": {"verify": 1},
            "config_artifact": _enriched_artifact(
                "release", {"channels": {"dingding": {"accounts": [{"client_id": "draft"}]}}}
            ),
            "engine_overrides_by_stage": {"verify": _VERIFY_CH, "online": _ONLINE_CH},
        }
    )
    _setup_restart(svc, record)
    await svc.execute_restart(publish_id=1, stage="verify", operator="op")

    delivered = build_service.upgrade_async.await_args.kwargs["delivery"].config_artifact
    assert delivered["engine_overrides"] == _VERIFY_CH
    assert delivered["engine_ext"]["stage"] == "canary"


@pytest.mark.asyncio
async def test_restart_no_stored_overrides_delivers_restamped_base():
    # Pre-feature record (no engine_overrides_by_stage): overlay no-ops, base
    # engine_overrides delivered unchanged; engine_ext.stage still restamped.
    base_channels = {"channels": {"dingding": {"accounts": [{"client_id": "base"}]}}}
    build_service = Mock()
    build_service.generate_request_id = Mock(return_value="rid")
    build_service.upgrade_async = AsyncMock(return_value={"publish_id": 9})
    svc = _pf(Mock(), build_service, Mock(), Mock(), _arca_router(build_service))
    svc.refresh_publish_handle = Mock()
    svc._mutate_and_update_ext = Mock()
    svc.approve_baas_publish = Mock()

    record = _make_publish_record(
        status=PublishStatus.SUCCESS.value,
        ext={"binding": {"verify": 1},
             "config_artifact": _enriched_artifact("release", base_channels)},
    )
    _setup_restart(svc, record)
    await svc.execute_restart(publish_id=1, stage="verify", operator="op")

    delivered = build_service.upgrade_async.await_args.kwargs["delivery"].config_artifact
    assert delivered["engine_overrides"] == base_channels  # unchanged (no overlay)
    assert delivered["engine_ext"]["stage"] == "canary"    # still restamped


@pytest.mark.asyncio
async def test_restart_tolerates_null_engine_overrides_by_stage():
    # A raw ext blob may carry engine_overrides_by_stage as JSON null; the lookup
    # must not raise (the {} get-default does not fire on a present-but-None value).
    build_service = Mock()
    build_service.upgrade_async = AsyncMock(return_value={"publish_id": 9})
    svc = _pf(Mock(), build_service, Mock(), Mock(), _arca_router(build_service))

    record = _make_publish_record(
        status=PublishStatus.SUCCESS.value,
        ext={"binding": {"verify": 1},
             "config_artifact": _enriched_artifact("release"),
             "engine_overrides_by_stage": None},
    )
    _setup_restart(svc, record)
    await svc.execute_restart(publish_id=1, stage="verify", operator="op")

    delivered = build_service.upgrade_async.await_args.kwargs["delivery"].config_artifact
    assert delivered["engine_ext"]["stage"] == "canary"


# ── teclaw publish_id read-handle refresh (_refresh_publish_handle) ───────────


def test_refresh_publish_handle_merges_publish_id():
    repo = Mock()
    svc = _pf(
        Mock(), Mock(), Mock(), Mock(), _arca_router(), device_binding_repo=repo
    )
    svc.refresh_publish_handle(42, "pub-9")
    repo.update_device_props.assert_called_once_with(
        binding_id=42, props={"publish_id": "pub-9"}
    )


def test_refresh_publish_handle_noop_without_repo():
    # Positional construction (no repo) — the unit-test shape; must not raise.
    svc = _pf(Mock(), Mock(), Mock(), Mock(), _arca_router())
    svc.refresh_publish_handle(42, "pub-9")


def test_refresh_publish_handle_noop_on_missing_ids():
    repo = Mock()
    svc = _pf(
        Mock(), Mock(), Mock(), Mock(), _arca_router(), device_binding_repo=repo
    )
    svc.refresh_publish_handle(None, "pub-9")
    svc.refresh_publish_handle(42, None)
    repo.update_device_props.assert_not_called()


def test_refresh_publish_handle_swallows_repo_error():
    repo = Mock()
    repo.update_device_props.side_effect = RuntimeError("db down")
    svc = _pf(
        Mock(), Mock(), Mock(), Mock(), _arca_router(), device_binding_repo=repo
    )
    svc.refresh_publish_handle(42, "pub-9")  # best-effort → must not raise


# ---------------------------------------------------------------------------
# Rollback: _mark_previous_publish_superseded clears rollback_restored_from marker
# ---------------------------------------------------------------------------


def test_mark_previous_publish_superseded_clears_rollback_restored_from_marker():
    """_mark_previous_publish_superseded should clear the target version's rollback_restored_from marker."""
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    # Current version v3 published successfully, with last_pub_id=2
    current_record = _make_publish_record(
        id=3,
        status=PublishStatus.SUCCESS.value,
        last_pub_id=2,
        version=3,
    )
    # Target version v2 was restored via rollback, carrying the rollback_restored_from marker
    last_publish = _make_publish_record(
        id=2,
        status=PublishStatus.SUCCESS.value,
        version=2,
        ext={"rollback_restored_from": 4, "migration_path": "/tmp/build"},
    )

    publish_service.get_publish_by_id.return_value = last_publish
    publish_service.update_publish_status_with_ext.return_value = last_publish

    # Call _mark_previous_publish_superseded
    svc._mark_previous_publish_superseded(
        publish_record=current_record,
        stage=PublishStage.ONLINE,
        target_status=PublishStatus.SUCCESS,
    )

    # Verify update_publish_status_with_ext was called
    assert publish_service.update_publish_status_with_ext.called
    call_kwargs = publish_service.update_publish_status_with_ext.call_args.kwargs

    # Verify the status changed to UPGRADED
    assert call_kwargs["target_status"] == PublishStatus.UPGRADED.value
    assert call_kwargs["source_status"] == PublishStatus.SUCCESS.value

    # Verify the rollback_restored_from marker was cleared
    assert "rollback_restored_from" not in call_kwargs["ext"]
    # Verify other ext fields are preserved
    assert call_kwargs["ext"]["migration_path"] == "/tmp/build"


def test_mark_previous_publish_superseded_preserves_ext_without_rollback_marker():
    """When the target version has no rollback_restored_from marker, ext stays unchanged."""
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    current_record = _make_publish_record(
        id=3,
        status=PublishStatus.SUCCESS.value,
        last_pub_id=2,
        version=3,
    )
    last_publish = _make_publish_record(
        id=2,
        status=PublishStatus.SUCCESS.value,
        version=2,
        ext={"migration_path": "/tmp/build", "other_key": "other_value"},
    )

    publish_service.get_publish_by_id.return_value = last_publish
    publish_service.update_publish_status_with_ext.return_value = last_publish

    svc._mark_previous_publish_superseded(
        publish_record=current_record,
        stage=PublishStage.ONLINE,
        target_status=PublishStatus.SUCCESS,
    )

    call_kwargs = publish_service.update_publish_status_with_ext.call_args.kwargs

    # Verify ext is preserved in full
    assert call_kwargs["ext"]["migration_path"] == "/tmp/build"
    assert call_kwargs["ext"]["other_key"] == "other_value"


def test_mark_previous_publish_superseded_no_op_for_verify_stage():
    """The VERIFY stage does not invoke the _mark_previous_publish_superseded logic."""
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    current_record = _make_publish_record(
        id=3,
        status=PublishStatus.SUCCESS.value,
        last_pub_id=2,
        version=3,
    )

    svc._mark_previous_publish_superseded(
        publish_record=current_record,
        stage=PublishStage.VERIFY,  # non-ONLINE stage
        target_status=PublishStatus.SUCCESS,
    )

    # Verify get_publish_by_id was not called (the VERIFY stage does not upgrade the previous version)
    publish_service.get_publish_by_id.assert_not_called()
    publish_service.update_publish_status_with_ext.assert_not_called()


def test_mark_previous_publish_superseded_no_op_for_non_success_status():
    """When the target status is not SUCCESS, the _mark_previous_publish_superseded logic is not invoked."""
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    current_record = _make_publish_record(
        id=3,
        status=PublishStatus.VALIDATING.value,
        last_pub_id=2,
        version=3,
    )

    svc._mark_previous_publish_superseded(
        publish_record=current_record,
        stage=PublishStage.ONLINE,
        target_status=PublishStatus.VALIDATING,  # not SUCCESS
    )

    publish_service.get_publish_by_id.assert_not_called()
    publish_service.update_publish_status_with_ext.assert_not_called()


def test_mark_previous_publish_superseded_no_op_when_last_pub_id_is_zero():
    """When last_pub_id is 0, the upgrade logic is not invoked."""
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    current_record = _make_publish_record(
        id=1,
        status=PublishStatus.SUCCESS.value,
        last_pub_id=0,  # no previous version
        version=1,
    )

    svc._mark_previous_publish_superseded(
        publish_record=current_record,
        stage=PublishStage.ONLINE,
        target_status=PublishStatus.SUCCESS,
    )

    publish_service.get_publish_by_id.assert_not_called()
    publish_service.update_publish_status_with_ext.assert_not_called()


# ---------------------------------------------------------------------------
# engine_ext.stage promotion: re-stamp delivered + persisted artifact per env
# ---------------------------------------------------------------------------


def _artifact_ext(stage="draft"):
    """A build snapshot ext carrying an enriched external config_artifact."""
    return {
        "config_artifact": {
            "schema_version": 2,
            "engine_type": "teclaw",
            "engine_ext": {"bot_id": "b2", "owner_id": "u1", "stage": stage},
        }
    }


@pytest.mark.asyncio
async def test_verify_first_release_stamps_canary_delivered_and_persisted():
    publish_service = Mock()
    publish_service.create_device_binding.return_value = 55
    build_service = Mock()
    build_service.release_async = AsyncMock(
        return_value={"bot_uuid": "BOT-1", "publish_id": 9}
    )
    build_service.generate_request_id = Mock(return_value="rid")
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "teclaw"
    svc = _pf(
        publish_service, build_service, baas_service, Mock(), _arca_router(build_service)
    )
    # _record_release_ext re-reads ext from DB (a fresh draft snapshot).
    svc._ext_state.get_latest_ext = Mock(return_value=_artifact_ext("draft"))
    svc._ext_state.update_status = Mock()
    svc.approve_baas_publish = Mock()

    record = _make_publish_record(
        status=PublishStatus.BUILT.value,
        ext={
            **_artifact_ext("draft"),
            "sbot_pin_image": True,
            "sbot_docker_image": "registry/arca:v2",
        },
    )
    await svc._execute_verify_first_release(
        publish_record=record,
        operator="op",
        migration_path="",
        bot={"bot_id": "b2", "owner_id": "u1"},
    )

    delivered = build_service.release_async.await_args.kwargs["delivery"].config_artifact
    assert delivered["engine_ext"]["stage"] == "canary"
    # identity keys stable across the promotion
    assert delivered["engine_ext"]["bot_id"] == "b2"
    assert delivered["engine_ext"]["owner_id"] == "u1"
    # TeClaw does not consume ARCA image Pin fields even if a historical row
    # happens to contain them.
    assert build_service.release_async.await_args.kwargs["docker_image"] is None

    persisted = svc._ext_state.update_status.call_args.kwargs["ext"]["config_artifact"]
    assert persisted["engine_ext"]["stage"] == "canary"
    assert persisted["engine_ext"]["bot_id"] == "b2"


@pytest.mark.asyncio
async def test_release_provider_follows_the_bot_not_a_stale_publish_ext():
    """A stale provider hint on ``ext`` must not decide the container.

    The build stage picks its producer from ``resolve_container_provider(bot)``.
    The release stage must reach the same answer, or a teclaw build is shipped to
    an ARCA create (and vice versa). Here the record still carries the ARCA mount
    chain plus an ARCA image pin from an earlier life, while the bot now runs in a
    teclaw container: the bot wins, and the ARCA image pin is not consumed.
    """
    publish_service = Mock()
    publish_service.create_device_binding.return_value = 55
    build_service = Mock()
    build_service.release_async = AsyncMock(
        return_value={"bot_uuid": "BOT-1", "publish_id": 9}
    )
    build_service.generate_request_id = Mock(return_value="rid")
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "teclaw"
    svc = _pf(
        publish_service, build_service, baas_service, Mock(), _arca_router(build_service)
    )
    svc._ext_state.get_latest_ext = Mock(return_value=_artifact_ext("draft"))
    svc._ext_state.update_status = Mock()
    svc.approve_baas_publish = Mock()

    record = _make_publish_record(
        status=PublishStatus.BUILT.value,
        ext={
            **_artifact_ext("draft"),
            "migration_path": "/build/v1",
            "sbot_pin_image": True,
            "sbot_docker_image": "registry/arca:v2",
        },
    )
    await svc._execute_verify_first_release(
        publish_record=record,
        operator="op",
        migration_path="/build/v1",
        bot={"bot_id": "b2", "owner_id": "u1"},
    )

    baas_service.resolve_container_provider.assert_called_with(
        {"bot_id": "b2", "owner_id": "u1"}
    )
    # The ARCA image policy is skipped for a teclaw container even though the
    # record still carries a pin.
    assert build_service.release_async.await_args.kwargs["docker_image"] is None


@pytest.mark.asyncio
async def test_verify_upgrade_stamps_canary_delivered_and_persisted():
    publish_service = Mock()
    build_service = Mock()
    build_service.upgrade_async = AsyncMock(return_value={"publish_id": 9})
    build_service.generate_request_id = Mock(return_value="rid")
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "teclaw"
    svc = _pf(
        publish_service, build_service, baas_service, Mock(), _arca_router(build_service)
    )
    svc._ext_state.get_latest_ext = Mock(return_value=_artifact_ext("draft"))
    svc._ext_state.update_status = Mock()
    svc.approve_baas_publish = Mock()
    svc.refresh_publish_handle = Mock()

    record = _make_publish_record(
        status=PublishStatus.BUILT.value,
        ext={
            **_artifact_ext("draft"),
            "sbot_pin_image": True,
            "sbot_docker_image": "registry/arca:v2",
        },
    )
    await svc._execute_verify_upgrade(
        publish_record=record,
        operator="op",
        migration_path="",
        bot={"bot_id": "b2", "owner_id": "u1"},
        bot_uuid="BOT-old",
        verify_binding_id=123,
    )

    delivered = build_service.upgrade_async.await_args.kwargs["delivery"].config_artifact
    assert delivered["engine_ext"]["stage"] == "canary"
    assert build_service.upgrade_async.await_args.kwargs["docker_image"] is None
    persisted = svc._ext_state.update_status.call_args.kwargs["ext"]["config_artifact"]
    assert persisted["engine_ext"]["stage"] == "canary"


@pytest.mark.asyncio
async def test_verify_upgrade_no_client_approve_and_defers_teclaw_refresh():
    # #197 all-auto: the upgrade path no longer sends a client approve, and the
    # teclaw MCP refresh moves to the progress-poll SUCCESS handler — so it must
    # NOT fire in the upgrade path itself.
    publish_service = Mock()
    build_service = Mock()
    build_service.upgrade_async = AsyncMock(return_value={"publish_id": 9})
    build_service.refresh_teclaw_mcp_outbound_rule = Mock()
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "teclaw"
    svc = _pf(
        publish_service, build_service, baas_service, Mock(), _arca_router(build_service)
    )
    svc._ext_state.get_latest_ext = Mock(return_value=_artifact_ext("draft"))
    svc._ext_state.update_status = Mock()
    svc.refresh_publish_handle = Mock()

    record = _make_publish_record(
        status=PublishStatus.BUILT.value, ext=_artifact_ext("draft")
    )
    bot = {"bot_id": "b2", "entity_id": "u1"}

    await svc._execute_verify_upgrade(
        publish_record=record,
        operator="op",
        migration_path="",
        bot=bot,
        bot_uuid="BOT-old",
        verify_binding_id=123,
    )

    baas_service.approve_publish.assert_not_called()
    build_service.refresh_teclaw_mcp_outbound_rule.assert_not_called()


# ── Task 7: verify promotion fetches + overlays + stores per-stage channels ──

_VERIFY_CH = {"channels": {"dingding": {"enabled": True, "accounts": [{"client_id": "v1"}]}}}


def _reader_returning(overrides):
    reader = Mock()
    reader.overrides_for_stage.return_value = overrides
    return reader


@pytest.mark.asyncio
async def test_verify_first_release_overlays_and_stores_stage_channels():
    publish_service = Mock()
    publish_service.create_device_binding.return_value = 55
    build_service = Mock()
    build_service.release_async = AsyncMock(
        return_value={"bot_uuid": "BOT-1", "publish_id": 9}
    )
    build_service.generate_request_id = Mock(return_value="rid")
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "teclaw"
    reader = _reader_returning(_VERIFY_CH)
    svc = _pf(
        publish_service, build_service, baas_service, Mock(), _arca_router(build_service),
        channel_overrides_reader=reader,
    )
    svc._ext_state.get_latest_ext = Mock(return_value=_artifact_ext("draft"))
    svc._ext_state.update_status = Mock()
    svc.approve_baas_publish = Mock()

    record = _make_publish_record(
        status=PublishStatus.BUILT.value, ext=_artifact_ext("draft")
    )
    await svc._execute_verify_first_release(
        publish_record=record, operator="op", migration_path="",
        bot={"bot_id": "b2", "owner_id": "u1"},
    )

    # fetched for the VERIFY stage only
    assert reader.overrides_for_stage.call_args.kwargs["accept_stages"] == {"verify"}
    # delivered artifact carries the verify channels
    delivered = build_service.release_async.await_args.kwargs["delivery"].config_artifact
    assert delivered["engine_overrides"] == _VERIFY_CH
    assert delivered["engine_ext"]["stage"] == "canary"
    # persisted per-stage map
    persisted_ext = svc._ext_state.update_status.call_args.kwargs["ext"]
    assert persisted_ext["engine_overrides_by_stage"]["verify"] == _VERIFY_CH


@pytest.mark.asyncio
async def test_verify_upgrade_overlays_and_stores_stage_channels():
    publish_service = Mock()
    build_service = Mock()
    build_service.upgrade_async = AsyncMock(return_value={"publish_id": 9})
    build_service.generate_request_id = Mock(return_value="rid")
    reader = _reader_returning(_VERIFY_CH)
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "teclaw"
    svc = _pf(
        publish_service, build_service, baas_service, Mock(), _arca_router(build_service),
        channel_overrides_reader=reader,
    )
    svc._ext_state.get_latest_ext = Mock(return_value=_artifact_ext("draft"))
    svc._ext_state.update_status = Mock()
    svc.approve_baas_publish = Mock()
    svc.refresh_publish_handle = Mock()

    record = _make_publish_record(
        status=PublishStatus.BUILT.value, ext=_artifact_ext("draft")
    )
    await svc._execute_verify_upgrade(
        publish_record=record, operator="op", migration_path="",
        bot={"bot_id": "b2", "owner_id": "u1"}, bot_uuid="BOT-old", verify_binding_id=123,
    )

    delivered = build_service.upgrade_async.await_args.kwargs["delivery"].config_artifact
    assert delivered["engine_overrides"] == _VERIFY_CH
    assert delivered["engine_ext"]["stage"] == "canary"
    persisted_ext = svc._ext_state.update_status.call_args.kwargs["ext"]
    assert persisted_ext["engine_overrides_by_stage"]["verify"] == _VERIFY_CH


@pytest.mark.asyncio
async def test_verify_first_release_raises_when_baas_returns_no_publish_id():
    # BaaS returned a bot_uuid but no publish_id → first_release raises before
    # recording, so the release path always gets a real int id.
    publish_service = Mock()
    build_service = Mock()
    build_service.release_async = AsyncMock(return_value={"bot_uuid": "BOT-1"})
    baas_service = Mock()
    svc = _pf(
        publish_service, build_service, baas_service, Mock(), _arca_router(build_service)
    )
    svc._ext_state.get_latest_ext = Mock(return_value=_artifact_ext("draft"))

    record = _make_publish_record(
        status=PublishStatus.BUILT.value, ext=_artifact_ext("draft")
    )
    # #197: the operation runner records the workflow id, so a missing publish_id
    # is caught there as a PublishOperationError (before any binding write).
    from agentclaw.community.core.service_bot.services.publish_flow.operation_runner import (
        PublishOperationError,
    )

    with pytest.raises(PublishOperationError, match="publish_id"):
        await svc._execute_verify_first_release(
            publish_record=record, operator="op", migration_path="",
            bot={"bot_id": "b2", "owner_id": "u1"},
        )
    publish_service.create_device_binding.assert_not_called()


@pytest.mark.asyncio
async def test_verify_first_release_arca_skips_channel_fetch_and_store():
    # ARCA mount path: ext has migration_path, NO config_artifact → no fetch, no
    # overlay, no per-stage store; delivery stays None.
    publish_service = Mock()
    publish_service.create_device_binding.return_value = 55
    build_service = Mock()
    build_service.release_async = AsyncMock(
        return_value={"bot_uuid": "BOT-1", "publish_id": 9}
    )
    build_service.generate_request_id = Mock(return_value="rid")
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "baas"
    reader = _reader_returning(_VERIFY_CH)
    svc = _pf(
        publish_service, build_service, baas_service, Mock(), _arca_router(build_service),
        channel_overrides_reader=reader,
    )
    svc._ext_state.get_latest_ext = Mock(return_value={"migration_path": "/m"})
    svc._ext_state.update_status = Mock()
    svc.approve_baas_publish = Mock()

    record = _make_publish_record(
        status=PublishStatus.BUILT.value,
        ext={
            "migration_path": "/m",
            "skills_manifest": {
                "schema_version": 1,
                "engine": "openclaw",
                "active_layout": "pool",
                "layout_contract_version": "skills-pool-p3-v1",
            },
        },
    )
    await svc._execute_verify_first_release(
        publish_record=record, operator="op", migration_path="/m",
        bot={"bot_id": "b2", "owner_id": "u1", "active_engine": "openclaw"},
    )

    reader.overrides_for_stage.assert_not_called()
    assert build_service.release_async.await_args.kwargs["delivery"].config_artifact is None
    assert build_service.release_async.await_args.kwargs["extra_envs"] == {
        "AGENTCLAW_SKILLS_LAYOUT": "pool",
        "AGENTCLAW_SKILLS_LAYOUT_CONTRACT_VERSION": "skills-pool-p3-v1",
        "AGENTCLAW_SKILLS_LAYOUT_PHASE": "pool_active",
    }
    persisted_ext = svc._ext_state.update_status.call_args.kwargs["ext"]
    assert "engine_overrides_by_stage" not in persisted_ext


@pytest.mark.asyncio
async def test_online_first_release_stamps_release_delivered_and_persisted():
    publish_service = Mock()
    publish_service.create_device_binding.return_value = 55
    build_service = Mock()
    build_service.release_async = AsyncMock(
        return_value={"bot_uuid": "BOT-1", "publish_id": 9}
    )
    build_service.generate_request_id = Mock(return_value="rid")
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "teclaw"
    svc = _pf(
        publish_service, build_service, baas_service, Mock(), _arca_router(build_service)
    )
    svc._ext_state.get_latest_ext = Mock(return_value=_artifact_ext("canary"))
    svc._ext_state.update_status = Mock()
    svc.approve_baas_publish = Mock()

    record = _make_publish_record(
        status=PublishStatus.VALIDATING.value, ext=_artifact_ext("canary")
    )
    await svc._execute_first_release(
        publish_record=record,
        operator="op",
        migration_path="",
        bot={"bot_id": "b2", "owner_id": "u1"},
    )

    delivered = build_service.release_async.await_args.kwargs["delivery"].config_artifact
    assert delivered["engine_ext"]["stage"] == "release"
    persisted = svc._ext_state.update_status.call_args.kwargs["ext"]["config_artifact"]
    assert persisted["engine_ext"]["stage"] == "release"
    assert persisted["engine_ext"]["bot_id"] == "b2"


@pytest.mark.asyncio
async def test_online_upgrade_stamps_release_delivered_and_persisted():
    publish_service = Mock()
    build_service = Mock()
    build_service.upgrade_async = AsyncMock(return_value={"publish_id": 9})
    build_service.generate_request_id = Mock(return_value="rid")
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "teclaw"
    svc = _pf(
        publish_service, build_service, baas_service, Mock(), _arca_router(build_service)
    )
    last_publish = _make_publish_record(
        id=10, status=PublishStatus.SUCCESS.value, ext={"binding": {"online": 88}}
    )
    publish_service.get_publish_by_id.return_value = last_publish
    publish_service.get_device_binding_by_id.return_value = Mock(device_id="BOT-old")
    svc._ext_state.get_latest_ext = Mock(return_value=_artifact_ext("canary"))
    svc._ext_state.update_status = Mock()
    svc.approve_baas_publish = Mock()
    svc.refresh_publish_handle = Mock()

    record = _make_publish_record(
        status=PublishStatus.VALIDATING.value,
        last_pub_id=10,
        ext=_artifact_ext("canary"),
    )
    await svc._execute_upgrade_release(
        publish_record=record,
        operator="op",
        migration_path="",
        bot={"bot_id": "b2", "owner_id": "u1"},
    )

    delivered = build_service.upgrade_async.await_args.kwargs["delivery"].config_artifact
    assert delivered["engine_ext"]["stage"] == "release"
    persisted = svc._ext_state.update_status.call_args.kwargs["ext"]["config_artifact"]
    assert persisted["engine_ext"]["stage"] == "release"


@pytest.mark.asyncio
async def test_online_upgrade_no_client_approve_and_defers_teclaw_refresh():
    # #197 all-auto: online upgrade sends no client approve; the teclaw MCP
    # refresh is deferred to the progress-poll SUCCESS handler.
    publish_service = Mock()
    build_service = Mock()
    build_service.upgrade_async = AsyncMock(return_value={"publish_id": 9})
    build_service.refresh_teclaw_mcp_outbound_rule = Mock()
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "teclaw"
    svc = _pf(
        publish_service, build_service, baas_service, Mock(), _arca_router(build_service)
    )
    last_publish = _make_publish_record(
        id=10, status=PublishStatus.SUCCESS.value, ext={"binding": {"online": 88}}
    )
    publish_service.get_publish_by_id.return_value = last_publish
    publish_service.get_device_binding_by_id.return_value = Mock(device_id="BOT-old")
    svc._ext_state.get_latest_ext = Mock(return_value=_artifact_ext("canary"))
    svc._ext_state.update_status = Mock()
    svc.refresh_publish_handle = Mock()

    record = _make_publish_record(
        status=PublishStatus.VALIDATING.value,
        last_pub_id=10,
        ext=_artifact_ext("canary"),
    )
    bot = {"bot_id": "b2", "entity_id": "u1"}

    await svc._execute_upgrade_release(
        publish_record=record,
        operator="op",
        migration_path="",
        bot=bot,
    )

    baas_service.approve_publish.assert_not_called()
    build_service.refresh_teclaw_mcp_outbound_rule.assert_not_called()


@pytest.mark.unit
def test_refresh_provider_mcp_after_success_repushes_for_teclaw():
    # #197 all-auto: the teclaw MCP outbound-rule refresh now keys off sync
    # SUCCESS. Teclaw → re-push via build_service; the binding's device_id is
    # the bot_uuid.
    publish_service = Mock()
    publish_service.get_device_binding_by_id.return_value = Mock(device_id="BOT-x")
    build_service = Mock()
    build_service.refresh_teclaw_mcp_outbound_rule = Mock()
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "teclaw"
    bot_service = Mock()
    bot = {"bot_id": "bot-source", "entity_id": "u1"}
    bot_service.get_bot_by_address.return_value = bot
    svc = _pf(publish_service, build_service, baas_service, bot_service,
              _arca_router(build_service))

    record = _make_publish_record(id=30, status=PublishStatus.ONLINE_PUB.value)
    svc._refresh_provider_mcp_after_success(
        record, {"binding": {PublishStage.ONLINE.value: 77}}, PublishStage.ONLINE
    )

    build_service.refresh_teclaw_mcp_outbound_rule.assert_called_once_with(
        bot_uuid="BOT-x", bot=bot
    )


@pytest.mark.unit
def test_refresh_provider_mcp_after_success_noop_for_arca():
    publish_service = Mock()
    publish_service.get_device_binding_by_id.return_value = Mock(device_id="BOT-x")
    build_service = Mock()
    build_service.refresh_teclaw_mcp_outbound_rule = Mock()
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "arca"
    bot_service = Mock()
    bot_service.get_bot_by_address.return_value = {"bot_id": "bot-source", "entity_id": "u1"}
    svc = _pf(publish_service, build_service, baas_service, bot_service,
              _arca_router(build_service))

    record = _make_publish_record(id=31, status=PublishStatus.ONLINE_PUB.value)
    svc._refresh_provider_mcp_after_success(
        record, {"binding": {PublishStage.ONLINE.value: 77}}, PublishStage.ONLINE
    )

    build_service.refresh_teclaw_mcp_outbound_rule.assert_not_called()


# ── Task 8: online promotion fetches + overlays + stores per-stage channels ──

_ONLINE_CH = {"channels": {"dingding": {"enabled": True, "accounts": [{"client_id": "o1"}]}}}


@pytest.mark.asyncio
async def test_online_first_release_overlays_and_stores_stage_channels():
    publish_service = Mock()
    publish_service.create_device_binding.return_value = 55
    build_service = Mock()
    build_service.release_async = AsyncMock(
        return_value={"bot_uuid": "BOT-1", "publish_id": 9}
    )
    build_service.generate_request_id = Mock(return_value="rid")
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "teclaw"
    reader = _reader_returning(_ONLINE_CH)
    svc = _pf(
        publish_service, build_service, baas_service, Mock(), _arca_router(build_service),
        channel_overrides_reader=reader,
    )
    svc._ext_state.get_latest_ext = Mock(return_value=_artifact_ext("canary"))
    svc._ext_state.update_status = Mock()
    svc.approve_baas_publish = Mock()

    record = _make_publish_record(
        status=PublishStatus.VALIDATING.value, ext=_artifact_ext("canary")
    )
    await svc._execute_first_release(
        publish_record=record, operator="op", migration_path="",
        bot={"bot_id": "b2", "owner_id": "u1"},
    )

    assert reader.overrides_for_stage.call_args.kwargs["accept_stages"] == {"online"}
    delivered = build_service.release_async.await_args.kwargs["delivery"].config_artifact
    assert delivered["engine_overrides"] == _ONLINE_CH
    assert delivered["engine_ext"]["stage"] == "release"
    persisted_ext = svc._ext_state.update_status.call_args.kwargs["ext"]
    assert persisted_ext["engine_overrides_by_stage"]["online"] == _ONLINE_CH


@pytest.mark.asyncio
async def test_online_upgrade_overlays_and_stores_stage_channels():
    publish_service = Mock()
    build_service = Mock()
    build_service.upgrade_async = AsyncMock(return_value={"publish_id": 9})
    build_service.generate_request_id = Mock(return_value="rid")
    reader = _reader_returning(_ONLINE_CH)
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "teclaw"
    svc = _pf(
        publish_service, build_service, baas_service, Mock(), _arca_router(build_service),
        channel_overrides_reader=reader,
    )
    last_publish = _make_publish_record(
        id=10, status=PublishStatus.SUCCESS.value, ext={"binding": {"online": 88}}
    )
    publish_service.get_publish_by_id.return_value = last_publish
    publish_service.get_device_binding_by_id.return_value = Mock(device_id="BOT-old")
    svc._ext_state.get_latest_ext = Mock(return_value=_artifact_ext("canary"))
    svc._ext_state.update_status = Mock()
    svc.approve_baas_publish = Mock()
    svc.refresh_publish_handle = Mock()

    record = _make_publish_record(
        status=PublishStatus.VALIDATING.value, last_pub_id=10, ext=_artifact_ext("canary")
    )
    await svc._execute_upgrade_release(
        publish_record=record, operator="op", migration_path="",
        bot={"bot_id": "b2", "owner_id": "u1"},
    )

    delivered = build_service.upgrade_async.await_args.kwargs["delivery"].config_artifact
    assert delivered["engine_overrides"] == _ONLINE_CH
    assert delivered["engine_ext"]["stage"] == "release"
    persisted_ext = svc._ext_state.update_status.call_args.kwargs["ext"]
    assert persisted_ext["engine_overrides_by_stage"]["online"] == _ONLINE_CH


@pytest.mark.asyncio
async def test_arca_path_has_no_config_artifact_and_is_not_restamped():
    # ARCA mount path: ext carries migration_path, not config_artifact. Re-stamp
    # must no-op — None delivered, no spurious config_artifact key persisted.
    publish_service = Mock()
    publish_service.create_device_binding.return_value = 55
    build_service = Mock()
    build_service.release_async = AsyncMock(
        return_value={"bot_uuid": "BOT-1", "publish_id": 9}
    )
    build_service.generate_request_id = Mock(return_value="rid")
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "baas"
    svc = _pf(
        publish_service, build_service, baas_service, Mock(), _arca_router(build_service)
    )
    svc._ext_state.get_latest_ext = Mock(return_value={"migration_path": "/m"})
    svc._ext_state.update_status = Mock()
    svc.approve_baas_publish = Mock()

    record = _make_publish_record(
        status=PublishStatus.BUILT.value, ext={"migration_path": "/m"}
    )
    await svc._execute_verify_first_release(
        publish_record=record,
        operator="op",
        migration_path="/m",
        bot={"bot_id": "b2", "owner_id": "u1"},
    )

    assert build_service.release_async.await_args.kwargs["delivery"].config_artifact is None
    persisted = svc._ext_state.update_status.call_args.kwargs["ext"]
    assert "config_artifact" not in persisted


def test_mark_previous_publish_superseded_warns_when_last_publish_not_found():
    """When the previous version does not exist, log a warning but do not raise."""
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    current_record = _make_publish_record(
        id=3,
        status=PublishStatus.SUCCESS.value,
        last_pub_id=999,  # nonexistent previous version
        version=3,
    )

    publish_service.get_publish_by_id.return_value = None

    # Should not raise
    svc._mark_previous_publish_superseded(
        publish_record=current_record,
        stage=PublishStage.ONLINE,
        target_status=PublishStatus.SUCCESS,
    )

    # Verify get_publish_by_id was called but update was not
    publish_service.get_publish_by_id.assert_called_once_with(999)
    publish_service.update_publish_status_with_ext.assert_not_called()


# ============================================================================
# execute_rollback tests
# ============================================================================


@pytest.mark.asyncio
async def test_execute_rollback_uses_fixed_device_count_one():
    """execute_rollback should always use a fixed device_count=1."""
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    # Mock upgrade_async
    build_service.upgrade_async = AsyncMock(return_value={"publish_id": 12345})
    build_service.generate_request_id = Mock(return_value="req-rollback-1")
    baas_service.approve_publish = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))

    # Current version (v3, DRAFT)
    current_record = _make_publish_record(
        id=3,
        status=PublishStatus.DRAFT.value,
        version=3,
        source_bot_id="bot-123",
        ext={
            "sbot_pin_image": True,
            "sbot_docker_image": "registry.example.com/arca/openclaw:v3",
        },
    )

    # Target version (v2, SUCCESS) - has a build artifact and binding
    target_record = _make_publish_record(
        id=2,
        status=PublishStatus.SUCCESS.value,
        version=2,
        ext={
            "migration_path": "/tmp/build/v2",
            "binding": {"online": 100},  # binding_id
            "sbot_pin_image": True,
            "sbot_docker_image": "registry.example.com/arca/openclaw:v2",
            "skills_manifest": {
                "schema_version": 1,
                "engine": "openclaw",
                "active_layout": "pool",
                "layout_contract_version": "skills-pool-p3-v1",
            },
        },
    )

    # Mock binding
    mock_binding = Mock()
    mock_binding.device_id = "device-uuid-001"

    publish_service.get_publish_by_id.side_effect = [target_record, current_record]
    publish_service.get_device_binding_by_id.return_value = mock_binding
    publish_service.get_publish_by_id.return_value = target_record  # subsequent calls return target
    bot_service.get_bot_by_address.return_value = {"bot_id": "bot-123", "entity_id": "e1", "entity_type": "staff"}

    # get_publish_by_id needs re-setup because it is called multiple times
    def get_publish_side_effect(pk):
        if pk == 2:
            return target_record
        elif pk == 3:
            return current_record
        return None

    publish_service.get_publish_by_id = Mock(side_effect=get_publish_side_effect)

    # Call execute_rollback - get_publish_by_id must be set up first so get_latest_ext works
    result = await svc.execute_rollback(
        current_publish_id=3,
        target_publish_id=2,
        operator="user1",
    )

    # Verify upgrade_async uses the fixed device_count
    upgrade_call = build_service.upgrade_async.call_args
    assert upgrade_call.kwargs["device_count"] == 1
    assert (
        upgrade_call.kwargs["docker_image"]
        == "registry.example.com/arca/openclaw:v2"
    )
    assert upgrade_call.kwargs["extra_envs"] == {
        "AGENTCLAW_SKILLS_LAYOUT": "pool",
        "AGENTCLAW_SKILLS_LAYOUT_CONTRACT_VERSION": "skills-pool-p3-v1",
        "AGENTCLAW_SKILLS_LAYOUT_PHASE": "pool_active",
    }

    # Verify the return value
    assert result.publish_id == 2  # returns target_publish_id
    assert result.status == PublishStatus.ONLINE_PUB


@pytest.mark.asyncio
async def test_execute_rollback_missing_build_artifact():
    """execute_rollback should raise when the build artifact is missing."""
    from agentclaw.community.core.service_bot.services.publish_flow_service import PublishFlowServiceError

    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))

    current_record = _make_publish_record(id=3, status=PublishStatus.DRAFT.value, owner_id="user1")

    # Target version has no build artifact
    target_record = _make_publish_record(
        id=2,
        status=PublishStatus.SUCCESS.value,
        ext={
            "binding": {"online": 100},
            # missing migration_path and config_artifact
        },
    )

    def get_publish_side_effect(pk):
        if pk == 2:
            return target_record
        elif pk == 3:
            return current_record
        return None

    publish_service.get_publish_by_id = Mock(side_effect=get_publish_side_effect)

    with pytest.raises(PublishFlowServiceError, match="Target version is missing build artifact"):
        await svc.execute_rollback(
            current_publish_id=3,
            target_publish_id=2,
            operator="user1",
        )


@pytest.mark.asyncio
async def test_execute_rollback_missing_binding():
    """execute_rollback should raise when the binding is missing."""
    from agentclaw.community.core.service_bot.services.publish_flow_service import PublishFlowServiceError

    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))

    current_record = _make_publish_record(id=3, status=PublishStatus.DRAFT.value, owner_id="user1")

    # Target version has a build artifact but no binding
    target_record = _make_publish_record(
        id=2,
        status=PublishStatus.SUCCESS.value,
        ext={
            "migration_path": "/tmp/build/v2",
            # missing binding
        },
    )

    def get_publish_side_effect(pk):
        if pk == 2:
            return target_record
        elif pk == 3:
            return current_record
        return None

    publish_service.get_publish_by_id = Mock(side_effect=get_publish_side_effect)

    with pytest.raises(PublishFlowServiceError, match="Target version is missing online binding"):
        await svc.execute_rollback(
            current_publish_id=3,
            target_publish_id=2,
            operator="user1",
        )


@pytest.mark.asyncio
async def test_execute_rollback_with_config_artifact():
    """execute_rollback uses config_artifact (the teclaw scenario); a target
    without engine_overrides_by_stage (pre-feature record) delivers the raw
    stored artifact unchanged (restamp/overlay no-op)."""
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    build_service.upgrade_async = AsyncMock(return_value={"publish_id": 12345})
    build_service.generate_request_id = Mock(return_value="req-rollback-2")
    baas_service.approve_publish = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))

    current_record = _make_publish_record(
        id=3,
        status=PublishStatus.DRAFT.value,
        version=3,
        source_bot_id="bot-456",
    )

# Target version has only config_artifact (no migration_path); no stored
    # per-stage overrides.
    artifact = {"schema_version": 3, "engine_type": "teclaw", "engine_ext": {}}
    target_record = _make_publish_record(
        id=2,
        status=PublishStatus.SUCCESS.value,
        version=2,
        ext={
"config_artifact": artifact,
            "binding": {"online": 200},
        },
    )

    mock_binding = Mock()
    mock_binding.device_id = "device-uuid-002"

    def get_publish_side_effect(pk):
        if pk == 2:
            return target_record
        elif pk == 3:
            return current_record
        return None

    publish_service.get_publish_by_id = Mock(side_effect=get_publish_side_effect)
    publish_service.get_device_binding_by_id.return_value = mock_binding
    bot_service.get_bot_by_address.return_value = {"bot_id": "bot-456", "entity_id": "e2", "entity_type": "staff"}

    result = await svc.execute_rollback(
        current_publish_id=3,
        target_publish_id=2,
        operator="user1",
    )

# Verify upgrade_async used the delivery artifact, unchanged (backward compat)
    upgrade_call = build_service.upgrade_async.call_args
    assert upgrade_call.kwargs["delivery"].config_artifact == artifact
    assert upgrade_call.kwargs["migration_path"] is None
    assert upgrade_call.kwargs["docker_image"] is None

    assert result.publish_id == 2
    assert result.status == PublishStatus.ONLINE_PUB


@pytest.mark.asyncio
async def test_execute_rollback_delivers_stored_online_overrides_not_live():
    """Regression for #168: rollback must overlay the target version's STORED
    online engine_overrides (DingTalk channels incl. card_template_id) onto the
    delivered artifact — the per-stage slot persisted at that version's online
    promotion — and must NOT re-fetch live channel config (which holds the state
    being rolled away from)."""
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    build_service.upgrade_async = AsyncMock(return_value={"publish_id": 12345})
    build_service.generate_request_id = Mock(return_value="req-rollback-3")
    baas_service.approve_publish = Mock()

    # A live reader that would deliver the WRONG (current) channels if consulted.
    reader = Mock()
    reader.overrides_for_stage.return_value = {
        "channels": {"dingding": {"enabled": True, "accounts": [{"client_id": "live-wrong"}]}}
    }

    svc = _pf(
        publish_service, build_service, baas_service, bot_service,
        _arca_router(build_service), channel_overrides_reader=reader,
    )

    current_record = _make_publish_record(
        id=3, status=PublishStatus.DRAFT.value, version=3, source_bot_id="bot-456",
    )

    stored_online = {
        "channels": {
            "dingding": {
                "enabled": True,
                "accounts": [{"client_id": "cid-1", "card_template_id": "card-A"}],
            }
        }
    }
    target_record = _make_publish_record(
        id=2,
        status=PublishStatus.SUCCESS.value,
        version=2,
        ext={
            # Base artifact carries stale draft channels; the stored online slot wins.
            "config_artifact": _enriched_artifact(
                "release",
                {"channels": {"dingding": {"accounts": [{"client_id": "draft"}]}}},
            ),
            "engine_overrides_by_stage": {"verify": _VERIFY_CH, "online": stored_online},
            "binding": {"online": 200},
        },
    )

    mock_binding = Mock()
    mock_binding.device_id = "device-uuid-003"

    def get_publish_side_effect(pk):
        if pk == 2:
            return target_record
        elif pk == 3:
            return current_record
        return None

    publish_service.get_publish_by_id = Mock(side_effect=get_publish_side_effect)
    publish_service.get_device_binding_by_id.return_value = mock_binding
    bot_service.get_bot_by_address.return_value = {"bot_id": "bot-456", "entity_id": "e2", "entity_type": "staff"}

    await svc.execute_rollback(
        current_publish_id=3,
        target_publish_id=2,
        operator="user1",
    )

    delivered = build_service.upgrade_async.await_args.kwargs["delivery"].config_artifact
    assert delivered["engine_overrides"] == stored_online
    assert delivered["engine_ext"]["stage"] == "release"
    # Stored slot, never a live re-fetch.
    reader.overrides_for_stage.assert_not_called()


# teclaw build-time file promotion moved to TeclawProviderBehavior; its test now
# lives in test_provider_behavior.py (test_teclaw_stage_build_files_merges_refs).


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scale_bot_success_prefers_bot_ext_device_count():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()
    common_config_service = Mock()

    svc = _pf(
        publish_service,
        build_service,
        baas_service,
        bot_service,
        _arca_router(build_service),
        common_config_service=common_config_service,
    )

    frozen_skills = {
        "schema_version": 1,
        "engine": "openclaw",
        "active_layout": "pool",
        "layout_contract_version": "skills-pool-p3-v1",
    }
    record = _make_publish_record(
        id=10,
        status=PublishStatus.SUCCESS.value,
        ext={
            "binding": {"online": 123},
            "skills_manifest": frozen_skills,
            "sbot_runtime_kind": "arca",
            "sbot_pin_image": True,
            "sbot_docker_image": "registry/arca:v2",
        },
    )
    binding = Mock()
    binding.device_id = "BOT-UUID-1"

    publish_service.get_publish_by_id = Mock(return_value=record)
    publish_service.get_device_binding_by_id = Mock(return_value=binding)
    # The mutable Draft has already switched to TeClaw, but this historical
    # Publish remains ARCA-owned and must still execute BaaS scale.
    bot_service.get_bot_by_address = Mock(return_value={
        "bot_id": "bot-source",
        "active_engine": "teclaw",
        "ext": {"service_bot_config": {"device_count": 3}},
    })
    baas_service.scale_bot = Mock(return_value={"publish_id": 888, "target_count": 3})

    result = await svc.scale_bot(publish_id=10, operator="u1")

    assert result["success"] is True
    assert result["bot_uuid"] == "BOT-UUID-1"
    assert result["target_count"] == 3
    assert result["baas_publish_id"] == 888
    common_config_service.get_value.assert_not_called()
    _, kwargs = baas_service.scale_bot.call_args
    assert kwargs["bot_uuid"] == "BOT-UUID-1"
    assert kwargs["owner_id"] == "u1"
    assert kwargs["target_count"] == 3
    assert kwargs["auto_approve_publish"] is True
    assert kwargs["config"] == {
        "deploy_config": {"docker_image": "registry/arca:v2"}
    }
    # (#197) request_id is now the runner's deterministic op id (wall-clock id gone).
    assert kwargs["request_id"] == operation_request_id(10, "scale", "online", 1)
    publish_service.mutate_publish_ext.assert_called_once()
    assert publish_service.mutate_publish_ext.call_args.args[0] == 10
    persisted_ext = dict(record.ext)
    publish_service.mutate_publish_ext.call_args.args[1](persisted_ext)
    assert persisted_ext["scale"] == {"publish_id": 888}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scale_bot_falls_back_to_common_config_default_device_count():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()
    common_config_service = Mock()

    svc = _pf(
        publish_service,
        build_service,
        baas_service,
        bot_service,
        _arca_router(build_service),
        common_config_service=common_config_service,
    )

    record = _make_publish_record(
        id=13,
        status=PublishStatus.SUCCESS.value,
        ext={"binding": {"online": 321}},
    )
    binding = Mock()
    binding.device_id = "BOT-UUID-2"

    publish_service.get_publish_by_id = Mock(return_value=record)
    publish_service.get_device_binding_by_id = Mock(return_value=binding)
    bot_service.get_bot_by_address = Mock(return_value={"bot_id": "bot-source", "ext": {}})
    common_config_service.get_value = Mock(
        side_effect=lambda **kwargs: (
            2
            if kwargs["business_code"] == "service_bot_device_count"
            else None
        )
    )
    baas_service.scale_bot = Mock(return_value={"publish_id": 999, "target_count": 2})

    result = await svc.scale_bot(publish_id=13, operator="u1")

    assert result["target_count"] == 2
    assert common_config_service.get_value.call_count == 1
    _, kwargs = baas_service.scale_bot.call_args
    assert kwargs["bot_uuid"] == "BOT-UUID-2"
    assert kwargs["owner_id"] == "u1"
    assert kwargs["target_count"] == 2
    assert kwargs["auto_approve_publish"] is True
    assert kwargs["request_id"] == operation_request_id(13, "scale", "online", 1)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scale_bot_teclaw_returns_supported_message_without_baas_call():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))

    publish_service.get_publish_by_id = Mock(
        return_value=_make_publish_record(
            id=15,
            status=PublishStatus.SUCCESS.value,
            ext={"migration_path": "/build/v1"},
        )
    )
    bot_service.get_bot_by_address = Mock(
        return_value={"bot_id": "bot-source", "active_engine": "teclaw", "ext": {}}
    )
    # Scale support follows the bot's container, not anything cached on the
    # publish record's ext.
    baas_service.resolve_container_provider.return_value = "teclaw"

    result = await svc.scale_bot(publish_id=15, operator="u1")

    assert result == {
        "success": True,
        "message": "Service bots on the teclaw engine do not support scaling",
        "publish_id": 15,
        "engine": "teclaw",
        "supported": True,
    }
    baas_service.scale_bot.assert_not_called()
    publish_service.get_device_binding_by_id.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scale_bot_invalid_status():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))
    publish_service.get_publish_by_id = Mock(return_value=_make_publish_record(id=11, status=PublishStatus.DRAFT.value))

    with pytest.raises(PublishStatusInvalidError, match="does not support scale operations"):
        await svc.scale_bot(publish_id=11, operator="u1")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scale_bot_missing_online_binding():
    from agentclaw.community.core.service_bot.services.publish_flow_service import PublishFlowServiceError
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))
    publish_service.get_publish_by_id = Mock(return_value=_make_publish_record(id=12, status=PublishStatus.SUCCESS.value, ext={}))

    with pytest.raises(PublishFlowServiceError, match="Binding info for the online stage not found"):
        await svc.scale_bot(publish_id=12, operator="u1")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_scale_bot_raises_when_ext_and_common_config_both_missing():
    from agentclaw.community.core.service_bot.services.publish_flow_service import PublishFlowServiceError
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()
    common_config_service = Mock()

    svc = _pf(
        publish_service,
        build_service,
        baas_service,
        bot_service,
        _arca_router(build_service),
        common_config_service=common_config_service,
    )
    publish_service.get_publish_by_id = Mock(
        return_value=_make_publish_record(
            id=14,
            status=PublishStatus.SUCCESS.value,
            ext={"binding": {"online": 456}},
        )
    )
    binding = Mock()
    binding.device_id = "BOT-UUID-3"
    publish_service.get_device_binding_by_id = Mock(return_value=binding)
    bot_service.get_bot_by_address = Mock(return_value={"bot_id": "bot-source", "ext": {"service_bot_config": {"device_count": 0}}})
    common_config_service.get_value = Mock(return_value=None)

    with pytest.raises(PublishFlowServiceError, match="service_bot_config\\.device_count not found"):
        await svc.scale_bot(publish_id=14, operator="u1")


@pytest.mark.unit
def test_sync_scale_progress_raises_when_publish_not_found():
    from agentclaw.community.core.service_bot.services.bot_publish_service import PublishNotFoundError

    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))
    publish_service.get_publish_by_id = Mock(return_value=None)

    with pytest.raises(PublishNotFoundError, match="Publish order not found: 101"):
        svc.sync_scale_progress(101)


@pytest.mark.unit
@pytest.mark.parametrize("ext", [None, {}, {"scale": {}}, {"scale": {"publish_id": ""}}])
def test_sync_scale_progress_returns_message_when_scale_publish_id_missing(ext):
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))
    publish_service.get_publish_by_id = Mock(
        return_value=_make_publish_record(id=102, status=PublishStatus.SUCCESS.value, ext=ext)
    )

    result = svc.sync_scale_progress(102)

    assert result.publish_id == 102
    assert result.status == PublishStatus.SUCCESS
    assert result.message == "Scale publish record ID not found"
    baas_service.get_publish_progress.assert_not_called()


@pytest.mark.unit
def test_sync_scale_progress_returns_error_when_baas_progress_query_fails():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))
    publish_service.get_publish_by_id = Mock(
        return_value=_make_publish_record(
            id=103,
            status=PublishStatus.SUCCESS.value,
            ext={"scale": {"publish_id": "777"}},
        )
    )
    baas_service.get_publish_progress = Mock(side_effect=RuntimeError("boom"))

    result = svc.sync_scale_progress(103)

    assert result.publish_id == 103
    assert result.status == PublishStatus.SUCCESS
    assert result.message == "Failed to get BaaS scale publish progress: boom"
    baas_service.get_publish_progress.assert_called_once_with(
        publish_id=777,
        include_devices=True,
    )


@pytest.mark.unit
def test_sync_scale_progress_returns_baas_status_and_progress_payload():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))
    publish_service.get_publish_by_id = Mock(
        return_value=_make_publish_record(
            id=104,
            status=PublishStatus.ONLINE_PUB.value,
            ext={"scale": {"publish_id": "888"}},
        )
    )
    progress = {"status": "APPROVING", "device_details": [{"id": 1}]}
    baas_service.get_publish_progress = Mock(return_value=progress)

    result = svc.sync_scale_progress(104)

    assert result.publish_id == 104
    assert result.status == PublishStatus.ONLINE_PUB
    assert result.message == "BaaS scale status: APPROVING"
    assert result.data == progress
    baas_service.get_publish_progress.assert_called_once_with(
        publish_id=888,
        include_devices=True,
    )


@pytest.mark.unit
def test_get_publish_bot_status_success():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))
    publish_service.get_publish_by_id = Mock(
        return_value=_make_publish_record(
            id=201,
            status=PublishStatus.SUCCESS.value,
            ext={"binding": {"online": 456}},
        )
    )
    binding = Mock()
    binding.device_id = "BOT-UUID-201"
    publish_service.get_device_binding_by_id = Mock(return_value=binding)
    baas_service.get_bot = Mock(return_value={"bot_uuid": "BOT-UUID-201", "status": "RUNNING"})

    result = svc.get_publish_bot_status(201, PublishStage.ONLINE)

    assert result["publish_id"] == 201
    assert result["stage"] == "online"
    assert result["binding_id"] == 456
    assert result["bot_uuid"] == "BOT-UUID-201"
    assert result["baas_bot_status"] == "RUNNING"


@pytest.mark.unit
def test_get_publish_bot_status_missing_binding():
    from agentclaw.community.core.service_bot.services.publish_flow_service import PublishFlowServiceError

    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))
    publish_service.get_publish_by_id = Mock(
        return_value=_make_publish_record(id=202, status=PublishStatus.SUCCESS.value, ext={})
    )

    with pytest.raises(PublishFlowServiceError, match="No binding found for the online stage"):
        svc.get_publish_bot_status(202, PublishStage.ONLINE)


@pytest.mark.unit
def test_get_publish_bot_status_publish_not_found():
    from agentclaw.community.core.service_bot.services.bot_publish_service import PublishNotFoundError

    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))
    publish_service.get_publish_by_id = Mock(return_value=None)

    with pytest.raises(PublishNotFoundError, match="Publish order not found: 203"):
        svc.get_publish_bot_status(203, PublishStage.ONLINE)


@pytest.mark.unit
def test_get_publish_bot_status_binding_record_not_found():
    from agentclaw.community.core.service_bot.services.publish_flow_service import PublishFlowServiceError

    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))
    publish_service.get_publish_by_id = Mock(
        return_value=_make_publish_record(
            id=204,
            status=PublishStatus.SUCCESS.value,
            ext={"binding": {"online": 789}},
        )
    )
    publish_service.get_device_binding_by_id = Mock(return_value=None)

    with pytest.raises(PublishFlowServiceError, match="Binding record not found: binding_id=789"):
        svc.get_publish_bot_status(204, PublishStage.ONLINE)


@pytest.mark.unit
def test_get_publish_bot_status_baas_bot_released_fallback():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))
    publish_service.get_publish_by_id = Mock(
        return_value=_make_publish_record(
            id=205,
            status=PublishStatus.SUCCESS.value,
            ext={"binding": {"online": 790}},
        )
    )
    binding = Mock()
    binding.device_id = "BOT-UUID-205"
    publish_service.get_device_binding_by_id = Mock(return_value=binding)
    baas_service.get_bot = Mock(return_value={"status": "RELEASED"})

    result = svc.get_publish_bot_status(205, PublishStage.ONLINE)

    assert result["baas_bot_status"] == "RELEASED"


@pytest.mark.unit
def test_get_publish_bot_status_binding_missing_bot_uuid():
    from agentclaw.community.core.service_bot.services.publish_flow_service import PublishFlowServiceError

    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))
    publish_service.get_publish_by_id = Mock(
        return_value=_make_publish_record(
            id=205,
            status=PublishStatus.SUCCESS.value,
            ext={"binding": {"online": 790}},
        )
    )
    binding = Mock()
    binding.device_id = ""
    publish_service.get_device_binding_by_id = Mock(return_value=binding)

    with pytest.raises(PublishFlowServiceError, match="Binding record missing bot_uuid: binding_id=790"):
        svc.get_publish_bot_status(205, PublishStage.ONLINE)


@pytest.mark.asyncio
async def test_eval_publish_success():
    publish_service = Mock()
    build_service = Mock()
    build_service.release_async = AsyncMock(
        return_value={"bot_uuid": "BOT-EVAL-1", "publish_id": 901, "status": "RUNNING"}
    )
    build_service.generate_request_id = Mock(return_value="rid-eval")
    baas_service = Mock()
    bot_service = Mock()
    bot_service.get_bot_by_address.return_value = {
        "bot_id": "bot-source",
        "entity_id": "u1",
        "entity_type": "staff",
        "ext": {},
    }

    task_queue_service = Mock()
    svc = _pf(
        publish_service, build_service, baas_service, bot_service, _arca_router(build_service),
        task_queue_service=task_queue_service,
    )
    publish_service.get_publish_by_id.return_value = _make_publish_record(
        id=301,
        version=3,
        ext={"migration_path": "/tmp/m301", "config_artifact": {"engine_ext": {}}},
    )

    result = await svc.eval_publish(301, "u1", biz_id="biz-001")

    assert result["success"] is True
    assert result["stage"] == "eval"
    assert result["bot_uuid"] == "BOT-EVAL-1"
    assert result["baas_publish_id"] == 901
    assert build_service.release_async.await_args.kwargs["publish_stage"] == PublishStage.EVAL
    assert build_service.release_async.await_args.kwargs["version"] == "3"
    assert build_service.release_async.await_args.kwargs["bot"] == bot_service.get_bot_by_address.return_value
    assert build_service.release_async.await_args.kwargs["ext_info"] == {
        "biz_id": "biz-001",
        "default_tag": "eval",
    }
    assert bot_service.get_bot_by_address.return_value["ext"] == {}
    # 未显式传 default_tag 时评估环境默认进入 eval 区
    extra_envs = build_service.release_async.await_args.kwargs["extra_envs"]
    assert extra_envs.get("AGENTCLAW_DEFAULT_TAG") == "eval"
    # #197 all-auto: eval CREATE is auto-approved server-side — no client approve.
    baas_service.approve_publish.assert_not_called()
    # #197: a TTL teardown safety-net task is enqueued for the eval bot.
    from agentclaw.community.core.service_bot.services.publish_flow.tasks import (
        EVAL_TEARDOWN_TASK,
        _EVAL_TEARDOWN_TTL_SECONDS,
    )
    task_queue_service.enqueue.assert_called_once()
    call = task_queue_service.enqueue.call_args
    assert call.args[0] == EVAL_TEARDOWN_TASK
    assert call.args[1] == {"publish_id": 301, "bot_uuid": "BOT-EVAL-1", "operator": "u1"}
    assert call.kwargs["delay_seconds"] == _EVAL_TEARDOWN_TTL_SECONDS


def test_eval_teardown_success():
    from agentclaw.community.core.service_bot.services.publish_flow.tasks import (
        EVAL_TEARDOWN_TASK,
    )

    build_service = Mock()
    baas_service = Mock()
    task_queue_service = Mock()
    svc = _pf(
        Mock(), build_service, baas_service, Mock(), _arca_router(build_service),
        task_queue_service=task_queue_service,
    )

    result = svc.eval_teardown("BOT-EVAL-2", operator="u1", publish_id=301)

    assert result == {
        "success": True,
        "bot_uuid": "BOT-EVAL-2",
        "default_tag": "",
        "message": "Eval environment teardown enqueued",
    }
    # #197: teardown is now enqueued as the durable eval_teardown task (delay 0),
    # not a direct inline destroy_bot.
    baas_service.destroy_bot.assert_not_called()
    task_queue_service.enqueue.assert_called_once()
    call = task_queue_service.enqueue.call_args
    assert call.args[0] == EVAL_TEARDOWN_TASK
    assert call.args[1] == {"publish_id": 301, "bot_uuid": "BOT-EVAL-2", "operator": "u1"}
    assert call.kwargs["delay_seconds"] == 0


@pytest.mark.asyncio
async def test_eval_publish_with_default_tag():
    """场景三：eval_publish 传入 default_tag 时写入 ext_info。"""
    publish_service = Mock()
    build_service = Mock()
    build_service.release_async = AsyncMock(
        return_value={"bot_uuid": "BOT-EVAL-TAG", "publish_id": 902, "status": "RUNNING"}
    )
    build_service.generate_request_id = Mock(return_value="rid-eval-tag")
    baas_service = Mock()
    bot_service = Mock()
    bot_service.get_bot_by_address.return_value = {
        "bot_id": "bot-source",
        "entity_id": "u1",
        "entity_type": "staff",
        "ext": {},
    }

    task_queue_service = Mock()
    svc = _pf(
        publish_service, build_service, baas_service, bot_service, _arca_router(build_service),
        task_queue_service=task_queue_service,
    )
    publish_service.get_publish_by_id.return_value = _make_publish_record(
        id=302,
        version=3,
        ext={"migration_path": "/tmp/m302", "config_artifact": {"engine_ext": {}}},
    )

    result = await svc.eval_publish(302, "u1", biz_id="eval_chat:bot-1:eval", default_tag="eval")

    assert result["success"] is True
    assert result["bot_uuid"] == "BOT-EVAL-TAG"
    ext_info = build_service.release_async.await_args.kwargs["ext_info"]
    assert ext_info["biz_id"] == "eval_chat:bot-1:eval"
    assert ext_info["default_tag"] == "eval"
    # default_tag 应注入 extra_envs[DYNAMIC_ENV_TAG_KEY]，使容器内进程可感知评测环境
    extra_envs = build_service.release_async.await_args.kwargs["extra_envs"]
    assert extra_envs.get("AGENTCLAW_DEFAULT_TAG") == "eval"


@pytest.mark.asyncio
async def test_eval_publish_rejects_empty_default_tag():
    """Default/Eval 区都必须显式携带实例子维度，不能退化为同一个 EVAL 槽位。"""

    svc = _pf(Mock(), Mock(), Mock(), Mock(), Mock(), task_queue_service=Mock())

    with pytest.raises(PublishFlowServiceError, match="default_tag"):
        await svc.eval_publish(301, "u1", biz_id="biz-001", default_tag="")


def test_eval_teardown_with_default_tag():
    """场景三：eval_teardown 传入 default_tag 时记录到 result。"""
    build_service = Mock()
    baas_service = Mock()
    task_queue_service = Mock()
    svc = _pf(
        Mock(), build_service, baas_service, Mock(), _arca_router(build_service),
        task_queue_service=task_queue_service,
    )

    result = svc.eval_teardown("BOT-EVAL-3", operator="u1", publish_id=303, default_tag="eval")

    assert result["success"] is True
    assert result["bot_uuid"] == "BOT-EVAL-3"
    assert result["default_tag"] == "eval"
    task_queue_service.enqueue.assert_called_once()


def test_get_baas_publish_progress_success_default_include_devices_public_name():
    svc = _pf(Mock(), Mock(), Mock(), Mock(), Mock())
    svc._baas_service.get_publish_progress.return_value = {"status": "SUCCESS"}

    result = svc.get_baas_publish_progress(baas_publish_id="123")

    assert result == {"status": "SUCCESS"}
    svc._baas_service.get_publish_progress.assert_called_once_with(
        publish_id=123,
        include_devices=True,
    )


def test_get_baas_publish_progress_success_custom_include_devices_public_name():
    svc = _pf(Mock(), Mock(), Mock(), Mock(), Mock())
    svc._baas_service.get_publish_progress.return_value = {"status": "RUNNING"}

    result = svc.get_baas_publish_progress(baas_publish_id=456, include_devices=False)

    assert result == {"status": "RUNNING"}
    svc._baas_service.get_publish_progress.assert_called_once_with(
        publish_id=456,
        include_devices=False,
    )


def test_get_baas_publish_progress_raises_when_baas_fails_public_name():
    svc = _pf(Mock(), Mock(), Mock(), Mock(), Mock())
    svc._baas_service.get_publish_progress.side_effect = RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        svc.get_baas_publish_progress(baas_publish_id="789")

def test_get_baas_publish_progress_404_maps_to_public_not_found_error():
    """BaaS publish-workflow-not-found surfaces as the public 404 error type (from-chain kept)."""
    from agentclaw.community.core.service_bot.baas_service_errors import (
        BaasPublishNotFoundError,
    )
    from agentclaw.community.core.service_bot.errors import (
        ServicePublishWorkflowNotFoundError,
    )

    svc = _pf(Mock(), Mock(), Mock(), Mock(), Mock())
    original = BaasPublishNotFoundError("BaaS publish not found: 1")
    svc._baas_service.get_publish_progress.side_effect = original

    with pytest.raises(ServicePublishWorkflowNotFoundError, match="publish workflow not found") as excinfo:
        svc.get_baas_publish_progress(baas_publish_id=1)
    assert excinfo.value.__cause__ is original


def test_get_baas_publish_progress_other_baas_failure_maps_to_public_upstream_error():
    """Non-404 BaaS failures surface as the public 502 upstream error type."""
    from agentclaw.community.core.service_bot.baas_service_errors import BaasServiceError
    from agentclaw.community.core.service_bot.errors import ServicePublishUpstreamError

    svc = _pf(Mock(), Mock(), Mock(), Mock(), Mock())
    original = BaasServiceError("BaaS API error: 500 - upstream exploded")
    svc._baas_service.get_publish_progress.side_effect = original

    with pytest.raises(ServicePublishUpstreamError, match="publish provider failed") as excinfo:
        svc.get_baas_publish_progress(baas_publish_id=1)
    assert excinfo.value.__cause__ is original
    # The BaaS failure detail must ride along so sync restart/scale log
    # signatures stay triageable instead of degrading to the static prefix.
    assert "upstream exploded" in str(excinfo.value)


@pytest.mark.unit
def test_handle_sync_success_skips_destroy_verify_bot_for_teclaw_online_publish():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))

    publish_record = _make_publish_record(
        id=21,
        status=PublishStatus.ONLINE_PUB.value,
        ext={"binding": {PublishStage.ONLINE.value: 200, PublishStage.VERIFY.value: 100}},
    )
    ext = dict(publish_record.ext)
    progress = {"status": "SUCCESS", "device_details": [], "overall_progress": {}}

    bot_service.get_bot_by_address = Mock(
        return_value={"bot_id": "bot-source", "active_engine": "teclaw", "ext": {}}
    )
    # teclaw → TeclawProviderBehavior (destroys_verify_bot_on_online=False).
    baas_service.resolve_container_provider.return_value = "teclaw"
    svc._mark_previous_publish_superseded = Mock()
    svc._activate_binding = Mock()
    svc._destroy_bot_by_stage = Mock()
    svc._refresh_provider_mcp_after_success = Mock()  # separately tested

    result = svc._handle_sync_success(
        publish_id=21,
        publish_record=publish_record,
        stage=PublishStage.ONLINE,
        ext=ext,
        baas_publish_id=123,
        progress=progress,
    )

    assert result.status == PublishStatus.SUCCESS
    bot_service.get_bot_by_address.assert_called_once_with(bot_id="bot-source", user_id="u1", source_bot_pk=11)
    svc._destroy_bot_by_stage.assert_not_called()


@pytest.mark.unit
def test_handle_sync_success_destroys_verify_bot_for_non_teclaw_online_publish():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))

    publish_record = _make_publish_record(
        id=22,
        status=PublishStatus.ONLINE_PUB.value,
        ext={"binding": {PublishStage.ONLINE.value: 200, PublishStage.VERIFY.value: 100}},
    )
    ext = dict(publish_record.ext)
    progress = {"status": "SUCCESS", "device_details": [], "overall_progress": {}}

    bot_service.get_bot_by_address = Mock(
        return_value={"bot_id": "bot-source", "active_engine": "openclaw", "ext": {}}
    )
    svc._mark_previous_publish_superseded = Mock()
    svc._activate_binding = Mock()
    svc._destroy_bot_by_stage = Mock()
    svc._refresh_provider_mcp_after_success = Mock()  # separately tested

    result = svc._handle_sync_success(
        publish_id=22,
        publish_record=publish_record,
        stage=PublishStage.ONLINE,
        ext=ext,
        baas_publish_id=123,
        progress=progress,
    )

    assert result.status == PublishStatus.SUCCESS
    bot_service.get_bot_by_address.assert_called_once_with(bot_id="bot-source", user_id="u1", source_bot_pk=11)
    svc._destroy_bot_by_stage.assert_called_once_with(publish_record, PublishStage.VERIFY)


@pytest.mark.unit
def test_handle_sync_success_verify_stage_updates_validating_and_clears_retry():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))

    publish_record = _make_publish_record(
        id=23,
        status=PublishStatus.VALIDATE_PUB.value,
        ext={"binding": {PublishStage.VERIFY.value: 300}, "retry": True, "restart": {"verify": 123, "restarting": True}},
    )
    ext = dict(publish_record.ext)
    progress = {"status": "SUCCESS", "device_details": []}

    svc._mark_previous_publish_superseded = Mock()
    svc._activate_binding = Mock()
    svc._destroy_bot_by_stage = Mock()
    svc._refresh_provider_mcp_after_success = Mock()  # separately tested

    result = svc._handle_sync_success(
        publish_id=23,
        publish_record=publish_record,
        stage=PublishStage.VERIFY,
        ext=ext,
        baas_publish_id=456,
        progress=progress,
    )

    assert result.status == PublishStatus.VALIDATING
    assert result.message == "Publish progress synced successfully, status: SUCCESS"
    assert result.data == progress
    assert "retry" not in ext
    assert "restarting" not in ext["restart"]
    publish_service.update_publish_status_with_ext.assert_called_once_with(
        publish_id=23,
        target_status=PublishStatus.VALIDATING,
        ext=ext,
        source_status=PublishStatus.VALIDATE_PUB,
        expected_ext={
            "binding": {PublishStage.VERIFY.value: 300},
            "retry": True,
            "restart": {"verify": 123, "restarting": True},
        },
    )
    svc._mark_previous_publish_superseded.assert_called_once_with(
        publish_record, PublishStage.VERIFY, PublishStatus.VALIDATING
    )
    svc._activate_binding.assert_called_once_with(
        ext=ext,
        stage=PublishStage.VERIFY,
        progress=progress,
        baas_status="SUCCESS",
        baas_publish_id=456,
        bot_id=publish_record.source_bot_id,
    )
    bot_service.get_bot_by_address.assert_not_called()
    svc._destroy_bot_by_stage.assert_not_called()


@pytest.mark.unit
def test_handle_sync_success_cas_loses_race_reports_reconciled_record():
    # Concurrent reconcile (durable poll task vs a /restart_status poll): the
    # loser's conditional update returns no rows and must report the record the
    # winner wrote, not raise a noisy "Order not found" 404.
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))

    reconciled_record = _make_publish_record(
        id=31,
        status=PublishStatus.VALIDATING.value,
        ext={"restart": {"verify": 456}},
    )
    publish_service.get_publish_by_id.return_value = reconciled_record
    publish_service.update_publish_status_with_ext.side_effect = PublishNotFoundError(
        "Publish record not found or source status mismatch: publish_id=31, "
        "expected source_status=validate_pub"
    )

    publish_record = _make_publish_record(
        id=31,
        status=PublishStatus.VALIDATE_PUB.value,
        ext={"restart": {"verify": 456, "restarting": True}},
    )
    svc._mark_previous_publish_superseded = Mock()
    svc._activate_binding = Mock()
    svc._destroy_bot_by_stage = Mock()
    svc._refresh_provider_mcp_after_success = Mock()

    progress = {"status": "SUCCESS", "device_details": []}
    result = svc._handle_sync_success(
        publish_id=31,
        publish_record=publish_record,
        stage=PublishStage.VERIFY,
        ext=dict(publish_record.ext),
        baas_publish_id=456,
        progress=progress,
    )

    assert result.status == PublishStatus.VALIDATING
    assert "already reconciled by a concurrent writer" in result.message
    assert result.data == progress
    # The winner ran the post-advance side effects; the loser must not repeat them.
    svc._mark_previous_publish_superseded.assert_not_called()
    svc._activate_binding.assert_not_called()
    svc._destroy_bot_by_stage.assert_not_called()
    svc._refresh_provider_mcp_after_success.assert_not_called()


@pytest.mark.unit
def test_handle_sync_success_cas_loses_ext_only_race_keeps_transition_pending():
    # An ext-only concurrent writer fences the whole-ext CAS while the record is
    # still at the source status: the transition is NOT reconciled, so the
    # result must not carry the terminal progress payload (pollers key on it
    # and would complete without reconciling) and side effects must not run.
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))

    conflicted_record = _make_publish_record(
        id=33,
        status=PublishStatus.VALIDATE_PUB.value,
        ext={"restart": {"verify": 456, "restarting": True}},
    )
    publish_service.get_publish_by_id.return_value = conflicted_record
    publish_service.update_publish_status_with_ext.side_effect = PublishNotFoundError(
        "Publish record not found or source status mismatch: publish_id=33, "
        "expected source_status=validate_pub"
    )

    publish_record = _make_publish_record(
        id=33, status=PublishStatus.VALIDATE_PUB.value, ext={"restart": {"verify": 456}}
    )
    svc._mark_previous_publish_superseded = Mock()
    svc._activate_binding = Mock()
    svc._destroy_bot_by_stage = Mock()
    svc._refresh_provider_mcp_after_success = Mock()

    progress = {"status": "SUCCESS", "device_details": []}
    result = svc._handle_sync_success(
        publish_id=33,
        publish_record=publish_record,
        stage=PublishStage.VERIFY,
        ext=dict(publish_record.ext),
        baas_publish_id=456,
        progress=progress,
    )

    assert result.status == PublishStatus.VALIDATE_PUB
    assert "retry pending" in result.message
    assert result.data is None  # no terminal payload: poll handlers reschedule
    svc._activate_binding.assert_not_called()
    svc._mark_previous_publish_superseded.assert_not_called()


@pytest.mark.unit
def test_handle_sync_success_cas_lose_still_raises_when_record_missing():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    svc = _pf(publish_service, build_service, baas_service, Mock(), _arca_router(build_service))

    publish_service.get_publish_by_id.return_value = None
    publish_service.update_publish_status_with_ext.side_effect = PublishNotFoundError("gone")

    publish_record = _make_publish_record(
        id=32, status=PublishStatus.VALIDATE_PUB.value, ext={}
    )
    with pytest.raises(PublishNotFoundError):
        svc._handle_sync_success(
            publish_id=32,
            publish_record=publish_record,
            stage=PublishStage.VERIFY,
            ext={},
            baas_publish_id=456,
            progress={"status": "SUCCESS"},
        )


@pytest.mark.unit
def test_handle_sync_success_online_publish_raises_when_bot_missing():
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))

    publish_record = _make_publish_record(
        id=24,
        status=PublishStatus.ONLINE_PUB.value,
        ext={"binding": {PublishStage.ONLINE.value: 400, PublishStage.VERIFY.value: 401}},
    )
    ext = dict(publish_record.ext)
    progress = {"status": "SUCCESS"}

    bot_service.get_bot_by_address = Mock(return_value=None)
    svc._mark_previous_publish_superseded = Mock()
    svc._activate_binding = Mock()
    svc._destroy_bot_by_stage = Mock()

    from agentclaw.community.core.service_bot.services.publish_flow_service import PublishFlowServiceError

    with pytest.raises(PublishFlowServiceError, match="Bot does not exist: bot-source"):
        svc._handle_sync_success(
            publish_id=24,
            publish_record=publish_record,
            stage=PublishStage.ONLINE,
            ext=ext,
            baas_publish_id=789,
            progress=progress,
        )

    publish_service.update_publish_status_with_ext.assert_called_once()
    svc._mark_previous_publish_superseded.assert_called_once_with(
        publish_record, PublishStage.ONLINE, PublishStatus.SUCCESS
    )
    svc._activate_binding.assert_called_once()
    svc._destroy_bot_by_stage.assert_not_called()


@pytest.mark.unit
def test_handle_sync_success_online_publish_logs_warning_when_destroy_verify_fails(caplog):
    publish_service = Mock()
    build_service = Mock()
    baas_service = Mock()
    bot_service = Mock()

    svc = _pf(publish_service, build_service, baas_service, bot_service, _arca_router(build_service))

    publish_record = _make_publish_record(
        id=25,
        status=PublishStatus.ONLINE_PUB.value,
        ext={"binding": {PublishStage.ONLINE.value: 500, PublishStage.VERIFY.value: 501}},
    )
    ext = dict(publish_record.ext)
    progress = {"status": "SUCCESS"}

    bot_service.get_bot_by_address = Mock(
        return_value={"bot_id": "bot-source", "active_engine": "openclaw", "ext": {}}
    )
    svc._mark_previous_publish_superseded = Mock()
    svc._activate_binding = Mock()
    svc._destroy_bot_by_stage = Mock(side_effect=RuntimeError("destroy failed"))

    with caplog.at_level("WARNING"):
        result = svc._handle_sync_success(
            publish_id=25,
            publish_record=publish_record,
            stage=PublishStage.ONLINE,
            ext=ext,
            baas_publish_id=790,
            progress=progress,
        )

    assert result.status == PublishStatus.SUCCESS
    svc._destroy_bot_by_stage.assert_called_once_with(publish_record, PublishStage.VERIFY)
    assert publish_service.update_publish_status_with_ext.called


# ===========================================================================
# Characterization tests (Task 1) — pin CURRENT behavior of the thin-coverage
# public entry points (process / describe_publish / advance_publish_progress /
# restart_bot / retry) before the publish-flow refactor, so the restructure can
# be shown to preserve behavior. Deliberately dispatch-level (collaborators
# mocked): they assert which branch/handler current code takes, not deep effects
# already covered elsewhere.
# ===========================================================================


def _svc_with_record(
    record, *, build_service=None, baas_service=None, bot_service=None,
    task_queue_service=None,
):
    """PublishFlowService whose publish_service.get_publish_by_id returns `record`."""
    publish_service = Mock()
    publish_service.get_publish_by_id.return_value = record
    build_service = build_service or Mock()
    kw = {}
    if task_queue_service is not None:
        kw["task_queue_service"] = task_queue_service
    svc = _pf(
        publish_service,
        build_service,
        baas_service or Mock(),
        bot_service or Mock(),
        _arca_router(build_service),
        **kw,
    )
    return svc, publish_service


_CREATE_TASK = (
    "agentclaw.community.core.service_bot.services.publish_flow.restart_mixin.asyncio.create_task"
)


# ---- process() dispatch ----------------------------------------------------

@pytest.mark.asyncio
async def test_process_draft_advances_to_building_and_enqueues_verify_flow():
    record = _make_publish_record(status=PublishStatus.DRAFT.value)
    tq = Mock()
    svc, publish_service = _svc_with_record(record, task_queue_service=tq)
    result = await svc.process(publish_id=1, operator="op")
    # User-driven advance: move DRAFT -> BUILDING synchronously under the lock,
    # then enqueue the durable verify_flow task for the remainder.
    publish_service.update_publish_status.assert_called_once_with(
        1, PublishStatus.BUILDING.value, PublishStatus.DRAFT.value,
        audit_operator_id="op",
    )
    tq.enqueue.assert_called_once()
    assert tq.enqueue.call_args.args[0] == "service_bot.publish.verify_flow"
    assert result.status == PublishStatus.BUILDING
    assert result.action == "process"
    assert "Build started" in result.message


@pytest.mark.asyncio
async def test_process_draft_lost_race_describes_without_enqueue():
    # A concurrent submit already advanced DRAFT -> BUILDING: the CAS raises, so
    # this call reports progress instead of enqueuing a second build.
    record = _make_publish_record(status=PublishStatus.DRAFT.value)
    tq = Mock()
    svc, publish_service = _svc_with_record(record, task_queue_service=tq)
    publish_service.update_publish_status.side_effect = PublishNotFoundError("lost")
    publish_service.get_publish_by_id.return_value = _make_publish_record(
        status=PublishStatus.BUILDING.value
    )
    result = await svc.process(publish_id=1, operator="op")
    tq.enqueue.assert_not_called()
    assert result.status == PublishStatus.BUILDING
    assert "Build in progress" in result.message


@pytest.mark.asyncio
async def test_process_validating_advances_to_online_pub_and_enqueues_release():
    record = _make_publish_record(status=PublishStatus.VALIDATING.value)
    tq = Mock()
    svc, publish_service = _svc_with_record(record, task_queue_service=tq)
    result = await svc.process(publish_id=1, operator="op")
    publish_service.update_publish_status_with_ext.assert_called_once()
    status_kwargs = publish_service.update_publish_status_with_ext.call_args.kwargs
    assert status_kwargs["publish_id"] == 1
    assert status_kwargs["target_status"] == PublishStatus.ONLINE_PUB
    assert status_kwargs["source_status"] == PublishStatus.VALIDATING
    assert status_kwargs["ext"]["publish_mode"] == "auto"
    assert status_kwargs["audit_operator_id"] == "op"
    tq.enqueue.assert_called_once()
    assert tq.enqueue.call_args.args[0] == "service_bot.publish.online_release"
    assert result.status == PublishStatus.ONLINE_PUB
    assert result.bot_uuid is None  # no synchronous ids in the async-submit response
    assert "submitted" in result.message


@pytest.mark.asyncio
async def test_process_validating_persists_manual_publish_mode():
    record = _make_publish_record(status=PublishStatus.VALIDATING.value)
    tq = Mock()
    svc, publish_service = _svc_with_record(record, task_queue_service=tq)

    result = await svc.process(publish_id=1, operator="op", publish_mode="manual")

    status_kwargs = publish_service.update_publish_status_with_ext.call_args.kwargs
    assert status_kwargs["ext"]["publish_mode"] == "manual"
    assert status_kwargs["target_status"] == PublishStatus.ONLINE_PUB
    tq.enqueue.assert_called_once()
    assert result.status == PublishStatus.ONLINE_PUB


@pytest.mark.asyncio
async def test_process_validating_without_mode_reuses_persisted_manual_mode():
    # The owner business-approval trigger calls process() with no mode; it must
    # not silently downgrade a manual request to auto.
    record = _make_publish_record(
        status=PublishStatus.VALIDATING.value, ext={"publish_mode": "manual"}
    )
    tq = Mock()
    svc, publish_service = _svc_with_record(record, task_queue_service=tq)

    await svc.process(publish_id=1, operator="op")

    status_kwargs = publish_service.update_publish_status_with_ext.call_args.kwargs
    assert status_kwargs["ext"]["publish_mode"] == "manual"


@pytest.mark.asyncio
async def test_process_built_is_describe_only_no_enqueue():
    record = _make_publish_record(status=PublishStatus.BUILT.value)
    tq = Mock()
    svc, _ = _svc_with_record(record, task_queue_service=tq)
    result = await svc.process(publish_id=1, operator="op")
    assert result.status == PublishStatus.BUILT
    tq.enqueue.assert_not_called()  # verify_flow task owns BUILT -> VALIDATE_PUB


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,fragment",
    [
        (PublishStatus.BUILDING, "Build in progress"),
        (PublishStatus.VALIDATE_PUB, "Verify environment publish in progress"),
        (PublishStatus.ONLINE_PUB, "Online publish in progress"),
        (PublishStatus.SUCCESS, "Publish complete"),
    ],
)
async def test_process_describe_only_states_do_not_mutate(status, fragment):
    record = _make_publish_record(status=status.value)
    tq = Mock()
    svc, publish_service = _svc_with_record(record, task_queue_service=tq)
    result = await svc.process(publish_id=1, operator="op")
    assert result.status == status
    assert fragment in result.message
    tq.enqueue.assert_not_called()
    publish_service.update_publish_status_with_ext.assert_not_called()
    publish_service.update_publish_status.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,fragment",
    [
        (PublishStatus.UPGRADED, "Superseded"),
        (PublishStatus.RELEASED, "Taken offline"),
    ],
)
async def test_process_terminal_states_describe_instead_of_raising(status, fragment):
    # A record can reach a terminal state concurrently (superseded by a newer
    # publish / taken offline) while a process() call is in flight. process()
    # describes these gracefully via the _SYNC_ONLY fallback instead of raising
    # PublishStatusInvalidError.
    record = _make_publish_record(status=status.value)
    tq = Mock()
    svc, publish_service = _svc_with_record(record, task_queue_service=tq)
    result = await svc.process(publish_id=1, operator="op")
    assert result.status == status
    assert fragment in result.message
    tq.enqueue.assert_not_called()
    publish_service.update_publish_status.assert_not_called()


@pytest.mark.asyncio
async def test_process_failed_reports_error_message():
    record = _make_publish_record(
        status=PublishStatus.FAILED.value, ext={"error_message": "boom"}
    )
    svc, _ = _svc_with_record(record)
    result = await svc.process(publish_id=1, operator="op")
    assert result.status == PublishStatus.FAILED
    assert "boom" not in result.message
    assert result.failure is not None


@pytest.mark.asyncio
async def test_process_not_found_raises():
    svc, _ = _svc_with_record(None)
    with pytest.raises(PublishNotFoundError):
        await svc.process(publish_id=999, operator="op")


# ---- describe_publish() / advance_publish_progress() dispatch --------------

# The user-facing /sync endpoint talks to describe_publish (read-only status
# report); advance_publish_progress is the poll task's engine.

def test_describe_publish_not_found_raises():
    svc, _ = _svc_with_record(None)
    with pytest.raises(PublishNotFoundError):
        svc.describe_publish(publish_id=999)


@pytest.mark.parametrize(
    "status,fragment",
    [
        (PublishStatus.DRAFT, "not started"),
        (PublishStatus.BUILDING, "Build in progress"),
        (PublishStatus.VALIDATE_PUB, "Verify environment publish in progress"),
        (PublishStatus.VALIDATING, "awaiting online publish"),
        (PublishStatus.ONLINE_PUB, "Online publish in progress"),
        (PublishStatus.SUCCESS, "Publish complete"),
        (PublishStatus.UPGRADED, "Superseded"),
        (PublishStatus.RELEASED, "Taken offline"),
    ],
)
def test_describe_publish_is_read_only(status, fragment):
    record = _make_publish_record(
        status=status.value, ext={"publish": {"verify": 500}}
    )
    svc, publish_service = _svc_with_record(record)
    svc.get_baas_publish_progress = Mock()
    result = svc.describe_publish(publish_id=1)
    assert result.status == status
    assert fragment in result.message
    # Read-only: no BaaS query, no status/ext writes.
    svc.get_baas_publish_progress.assert_not_called()
    publish_service.update_publish_status_with_ext.assert_not_called()
    publish_service.update_publish_status.assert_not_called()


def test_describe_publish_failed_reports_error_message():
    record = _make_publish_record(
        status=PublishStatus.FAILED.value, ext={"error_message": "boom"}
    )
    svc, _ = _svc_with_record(record)
    result = svc.describe_publish(publish_id=1)
    assert result.status == PublishStatus.FAILED
    assert "boom" not in result.message
    assert result.failure is not None


def test_advance_publish_progress_not_found_raises():
    svc, _ = _svc_with_record(None)
    with pytest.raises(PublishNotFoundError):
        svc.advance_publish_progress(publish_id=999)


def test_advance_publish_progress_retry_flag_redirects_to_restart_sync():
    record = _make_publish_record(
        status=PublishStatus.VALIDATE_PUB.value,
        ext={"retry": True, "source_status": PublishStatus.VALIDATE_PUB.value},
    )
    svc, _ = _svc_with_record(record)
    sentinel = Mock()
    svc.sync_restart_progress = Mock(return_value=sentinel)
    assert svc.advance_publish_progress(publish_id=1) is sentinel
    svc.sync_restart_progress.assert_called_once_with(1)


def test_advance_publish_progress_non_wait_state_is_noop_report():
    # TOCTOU catch-all: the record left the *_PUB wait state between the poll's
    # status check and the engine's re-read → nothing to drive.
    record = _make_publish_record(status=PublishStatus.FAILED.value)
    svc, publish_service = _svc_with_record(record)
    svc.get_baas_publish_progress = Mock()
    result = svc.advance_publish_progress(publish_id=1)
    assert "does not support progress sync" in result.message
    svc.get_baas_publish_progress.assert_not_called()
    publish_service.update_publish_status_with_ext.assert_not_called()


def test_advance_publish_progress_no_baas_publish_id_returns_guard():
    record = _make_publish_record(status=PublishStatus.VALIDATE_PUB.value, ext={})
    svc, _ = _svc_with_record(record)
    result = svc.advance_publish_progress(publish_id=1)
    assert "not found" in result.message


def test_advance_publish_progress_restart_marker_redirects_to_restart_sync():
    # A publish-parked restart (ext.restart.restarting set) re-enters the
    # *_PUB wait state; a stale progress poll must route to sync_restart_progress,
    # NOT fall through to _handle_sync_success (supersede).
    record = _make_publish_record(
        status=PublishStatus.ONLINE_PUB.value,
        ext={"restart": {"restarting": True, "online": 700}, "publish": {"online": 700}},
    )
    svc, publish_service = _svc_with_record(record)
    sentinel = Mock()
    svc.sync_restart_progress = Mock(return_value=sentinel)
    assert svc.advance_publish_progress(publish_id=1) is sentinel
    svc.sync_restart_progress.assert_called_once_with(1)
    publish_service.update_publish_status_with_ext.assert_not_called()


def test_park_to_deploying_skips_non_restartable_source():
    # A non-restartable-stable source (e.g. already parked at ONLINE_PUB, or any
    # status other than SUCCESS/VALIDATING) is a no-op: the poll's stable branch
    # owns ongoing terminal handling.
    record = _make_publish_record(status=PublishStatus.ONLINE_PUB.value, ext={})
    svc, publish_service = _svc_with_record(record)
    svc._park_to_deploying(1, source_status=PublishStatus.ONLINE_PUB)
    publish_service.update_publish_status_with_ext.assert_not_called()


def test_park_to_deploying_missing_record_is_noop():
    # The record was deleted between the caller's read and the park CAS: no raise,
    # nothing written (defensive — execute_restart already validated the record,
    # but a concurrent delete must not 500 the restart task).
    svc, publish_service = _svc_with_record(None)
    svc._park_to_deploying(1, source_status=PublishStatus.SUCCESS)
    publish_service.update_publish_status_with_ext.assert_not_called()


def test_park_to_deploying_cas_miss_is_reconciled_not_raised():
    # A redelivered RESTART_TASK or a concurrent /restart_status observer already
    # parked/advanced the record: the CAS raises PublishNotFoundError, the helper
    # re-reads, sees the record reconciled, and returns — no 500 to the task.
    parked = _make_publish_record(
        status=PublishStatus.ONLINE_PUB.value,
        ext={"restart": {"restarting": True, "online": 700}},
    )
    svc, publish_service = _svc_with_record(parked)
    publish_service.update_publish_status_with_ext.side_effect = PublishNotFoundError("miss")
    # Re-read after CAS miss returns the (already-parked) record.
    publish_service.get_publish_by_id.return_value = parked
    svc._park_to_deploying(1, source_status=PublishStatus.SUCCESS)
    publish_service.update_publish_status_with_ext.assert_called_once()


def test_park_to_deploying_validating_parks_to_validate_pub():
    # The verify stage parks VALIDATING -> VALIDATE_PUB (the 部署中 wait state
    # that precedes VALIDATING), distinct from the online SUCCESS -> ONLINE_PUB
    # park. The terminal is written back by sync_restart_progress's stable branch.
    record = _make_publish_record(
        status=PublishStatus.VALIDATING.value,
        ext={"restart": {"restarting": True, "verify": 701}},
    )
    svc, publish_service = _svc_with_record(record)
    svc._park_to_deploying(1, source_status=PublishStatus.VALIDATING)
    publish_service.update_publish_status_with_ext.assert_called_once()
    kwargs = publish_service.update_publish_status_with_ext.call_args.kwargs
    assert kwargs["target_status"] == PublishStatus.VALIDATE_PUB.value
    assert kwargs["source_status"] == PublishStatus.VALIDATING.value


def test_park_to_deploying_cas_miss_missing_record_reraises():
    # CAS misses AND the re-read (inside the except) finds the record gone: the
    # helper re-raises PublishNotFoundError rather than swallowing — the caller
    # (RESTART_TASK) must see the record is gone, not a false success. The first
    # read (before the CAS) returns the record so the park proceeds; the re-read
    # after the CAS miss returns None → re-raise.
    record = _make_publish_record(status=PublishStatus.SUCCESS.value)
    svc, publish_service = _svc_with_record(record)
    publish_service.update_publish_status_with_ext.side_effect = PublishNotFoundError("miss")
    publish_service.get_publish_by_id.side_effect = [record, None]
    with pytest.raises(PublishNotFoundError):
        svc._park_to_deploying(1, source_status=PublishStatus.SUCCESS)


def test_sync_restart_progress_parked_write_back_cas_miss_missing_record_reraises():
    # The C write-back's reconcile re-reads after a CAS miss; if the record was
    # deleted in the window, re-raise PublishNotFoundError (not a silent 500 / not
    # a false terminal report). First read returns the parked record so the sync
    # proceeds to the write-back; the re-read after the CAS miss returns None.
    from agentclaw.community.core.service_bot.services.bot_publish_service import (
        PublishNotFoundError,
    )
    record = _make_publish_record(
        status=PublishStatus.ONLINE_PUB.value,
        source_bot_id="bot-src",
        ext={"restart": {"restarting": True, "online": 700}, "binding": {"online": 88}},
    )
    svc, publish_service = _svc_with_record(record)
    svc.get_baas_publish_progress = Mock(return_value={"status": "SUCCESS"})
    svc._activate_binding = Mock()
    svc._refresh_provider_mcp_after_success = Mock()
    svc.refresh_publish_handle = Mock()
    publish_service.update_publish_status_with_ext.side_effect = PublishNotFoundError("miss")
    svc.get_publish_record = Mock(side_effect=[record, None])
    with pytest.raises(PublishNotFoundError):
        svc.sync_restart_progress(publish_id=1)



def test_sync_restart_progress_parked_write_back_cas_conflict_returns_retryable():
    # Concurrent dual-driver (durable restart_poll + client /restart_status): the
    # loser's terminal write-back CAS hits zero rows while an ext-only writer
    # fenced the snapshot without advancing. Re-read still parked → retryable
    # conflict result, no 500, no terminal progress payload reported.
    from agentclaw.community.core.service_bot.services.bot_publish_service import (
        PublishNotFoundError,
    )
    record = _make_publish_record(
        status=PublishStatus.ONLINE_PUB.value,
        source_bot_id="bot-src",
        ext={"restart": {"restarting": True, "online": 700}, "binding": {"online": 88}},
    )
    svc, publish_service = _svc_with_record(record)
    svc.get_baas_publish_progress = Mock(return_value={"status": "SUCCESS"})
    svc._activate_binding = Mock()
    svc._refresh_provider_mcp_after_success = Mock()
    svc.refresh_publish_handle = Mock()
    publish_service.update_publish_status_with_ext.side_effect = PublishNotFoundError("miss")
    # Re-read after CAS miss: status unchanged (still parked) → retryable conflict.
    svc.get_publish_record = Mock(return_value=record)
    result = svc.sync_restart_progress(publish_id=1)
    assert result.status == PublishStatus.ONLINE_PUB
    assert "retry pending" in result.message

    record = _make_publish_record(
        status=PublishStatus.VALIDATE_PUB.value, ext={"publish": {"verify": 500}}
    )
    svc, _ = _svc_with_record(record)
    svc.get_baas_publish_progress = Mock(return_value={"status": "SUCCESS"})
    sentinel = Mock()
    svc._handle_sync_success = Mock(return_value=sentinel)
    assert svc.advance_publish_progress(publish_id=1) is sentinel
    svc._handle_sync_success.assert_called_once()


def test_advance_publish_progress_failed_baas_dispatches_handle_failure():
    record = _make_publish_record(
        status=PublishStatus.VALIDATE_PUB.value, ext={"publish": {"verify": 500}}
    )
    svc, _ = _svc_with_record(record)
    svc.get_baas_publish_progress = Mock(return_value={"status": "FAILED"})
    sentinel = Mock()
    svc._handle_sync_failure = Mock(return_value=sentinel)
    assert svc.advance_publish_progress(publish_id=1) is sentinel
    svc._handle_sync_failure.assert_called_once()


def test_advance_publish_progress_other_status_reports_without_mutation():
    record = _make_publish_record(
        status=PublishStatus.VALIDATE_PUB.value, ext={"publish": {"verify": 500}}
    )
    svc, publish_service = _svc_with_record(record)
    svc.get_baas_publish_progress = Mock(return_value={"status": "PENDING"})
    result = svc.advance_publish_progress(publish_id=1)
    assert "PENDING" in result.message
    publish_service.update_publish_status_with_ext.assert_not_called()


# ---- sync_restart_progress() dispatch (previously zero coverage) -----------

def test_sync_restart_progress_not_found_raises():
    svc, _ = _svc_with_record(None)
    with pytest.raises(PublishNotFoundError):
        svc.sync_restart_progress(publish_id=999)


def test_sync_restart_progress_unsupported_status_returns_guard():
    record = _make_publish_record(status=PublishStatus.BUILT.value)
    svc, _ = _svc_with_record(record)
    result = svc.sync_restart_progress(publish_id=1)
    assert "does not support querying restart progress" in result.message


def test_sync_restart_progress_no_handle_returns_guard():
    record = _make_publish_record(status=PublishStatus.ONLINE_PUB.value, ext={})
    svc, _ = _svc_with_record(record)
    result = svc.sync_restart_progress(publish_id=1)
    assert "not found" in result.message


def test_sync_restart_progress_success_dispatches_handle_success():
    record = _make_publish_record(
        status=PublishStatus.ONLINE_PUB.value, ext={"restart": {"online": 700}}
    )
    svc, _ = _svc_with_record(record)
    svc.get_baas_publish_progress = Mock(return_value={"status": "SUCCESS"})
    sentinel = Mock()
    svc._handle_sync_success = Mock(return_value=sentinel)
    assert svc.sync_restart_progress(publish_id=1) is sentinel
    svc._handle_sync_success.assert_called_once()


def test_sync_restart_progress_reads_workflow_id_from_ledger_when_ext_missing():
    # (#197) The operation ledger is the source of truth: even with no ext.restart
    # marker (e.g. a failed best-effort ext write), the restart workflow id is
    # still found via the ledger op, so restart status stays queryable.
    record = _make_publish_record(status=PublishStatus.ONLINE_PUB.value, ext={})
    svc, _ = _svc_with_record(record)
    svc._publish_operation_repo.get_latest_by_kind = Mock(
        return_value=Mock(baas_publish_id=700)
    )
    svc.get_baas_publish_progress = Mock(return_value={"status": "SUCCESS"})
    sentinel = Mock()
    svc._handle_sync_success = Mock(return_value=sentinel)

    assert svc.sync_restart_progress(publish_id=1) is sentinel
    svc.get_baas_publish_progress.assert_called_once_with(baas_publish_id=700)


def test_sync_restart_progress_stable_status_still_fails_on_baas_failed():
    # VALIDATING is a stable state → no forward advance, but a BaaS FAILED still
    # routes to _handle_sync_failure.
    record = _make_publish_record(
        status=PublishStatus.VALIDATING.value, ext={"restart": {"verify": 700}}
    )
    svc, _ = _svc_with_record(record)
    svc.get_baas_publish_progress = Mock(return_value={"status": "FAILED"})
    sentinel = Mock()
    svc._handle_sync_failure = Mock(return_value=sentinel)
    assert svc.sync_restart_progress(publish_id=1) is sentinel
    svc._handle_sync_failure.assert_called_once()


def test_sync_restart_progress_stable_success_activates_recreated_binding():
    # A restart that RECREATED the target minted a NEW binding as PENDING and
    # pointed ext.binding.online at it. The record stays SUCCESS (no forward
    # advance), but on BaaS SUCCESS the recreated binding must be activated here
    # or it stays PENDING forever. (The in-place upgrade path is unaffected —
    # _activate_binding is idempotent for an already-ACTIVE binding.)
    record = _make_publish_record(
        status=PublishStatus.SUCCESS.value,
        source_bot_id="bot-src",
        ext={"restart": {"online": 700}, "binding": {"online": 88}},
    )
    svc, _ = _svc_with_record(record)
    svc.get_baas_publish_progress = Mock(return_value={"status": "SUCCESS"})
    svc._activate_binding = Mock()
    svc.refresh_publish_handle = Mock()
    svc._refresh_provider_mcp_after_success = Mock()

    result = svc.sync_restart_progress(publish_id=1)

    # No status advance (still SUCCESS), but the recreated binding is activated.
    assert result.status == PublishStatus.SUCCESS
    svc._activate_binding.assert_called_once()
    kwargs = svc._activate_binding.call_args.kwargs
    assert kwargs["stage"] == PublishStage.ONLINE
    assert kwargs["baas_publish_id"] == 700
    assert kwargs["bot_id"] == "bot-src"
    # Activation replaces device_props (reuse_binding), so the teclaw status
    # handle publish_id is re-merged afterward, pointing at the restart workflow.
    svc.refresh_publish_handle.assert_called_once_with(88, 700)
    # A recreated teclaw container needs the post-deploy MCP outbound rule that
    # _handle_sync_success would apply; this stable branch runs it too.
    svc._refresh_provider_mcp_after_success.assert_called_once()


def test_sync_restart_progress_stable_success_clears_restarting_flag():
    # When a restart completes with SUCCESS for a stable record (VALIDATING/SUCCESS),
    # the restarting in-progress marker must be cleared. This test verifies the fix
    # for the bug where the marker persisted because the stable-state branch did not
    # call _handle_sync_success (which normally clears this flag).
    record = _make_publish_record(
        status=PublishStatus.SUCCESS.value,
        source_bot_id="bot-src",
        ext={
            "restart": {"online": 700, "restarting": True},
            "binding": {"online": 88},
        },
    )
    svc, mock_pub_service = _svc_with_record(record)
    svc.get_baas_publish_progress = Mock(return_value={"status": "SUCCESS"})
    svc._activate_binding = Mock()
    svc.refresh_publish_handle = Mock()
    svc._refresh_provider_mcp_after_success = Mock()
    # Mock _mutate_and_update_ext to capture the mutator and verify it clears restarting
    original_mutate = svc._mutate_and_update_ext
    captured_mutator = None

    def capture_mutator(publish_id, mutator):
        nonlocal captured_mutator
        captured_mutator = mutator
        return original_mutate(publish_id, mutator)

    svc._mutate_and_update_ext = Mock(side_effect=capture_mutator)

    result = svc.sync_restart_progress(publish_id=1)

    # No status advance (still SUCCESS)
    assert result.status == PublishStatus.SUCCESS

    # Verify that _mutate_and_update_ext was called to clear the restarting flag
    assert svc._mutate_and_update_ext.called, "Expected _mutate_and_update_ext to be called"
    assert captured_mutator is not None, "Expected mutator to be captured"

    # Verify the mutator function clears the restarting flag
    test_ext = {"restart": {"online": 700, "restarting": True}}
    captured_mutator(test_ext)
    assert "restarting" not in test_ext.get("restart", {}), "restarting flag should be cleared"


def test_sync_restart_progress_validating_success_clears_restarting_flag():
    # Same as above but for VALIDATING status (the other stable state).
    record = _make_publish_record(
        status=PublishStatus.VALIDATING.value,
        source_bot_id="bot-src",
        ext={
            "restart": {"verify": 600, "restarting": True},
            "binding": {"verify": 77},
        },
    )
    svc, mock_pub_service = _svc_with_record(record)
    svc.get_baas_publish_progress = Mock(return_value={"status": "SUCCESS"})
    svc._activate_binding = Mock()
    svc.refresh_publish_handle = Mock()
    svc._refresh_provider_mcp_after_success = Mock()
    original_mutate = svc._mutate_and_update_ext
    captured_mutator = None

    def capture_mutator(publish_id, mutator):
        nonlocal captured_mutator
        captured_mutator = mutator
        return original_mutate(publish_id, mutator)

    svc._mutate_and_update_ext = Mock(side_effect=capture_mutator)

    result = svc.sync_restart_progress(publish_id=1)

    # No status advance (still VALIDATING)
    assert result.status == PublishStatus.VALIDATING
    assert svc._mutate_and_update_ext.called, "Expected _mutate_and_update_ext to be called"
    assert captured_mutator is not None, "Expected mutator to be captured"

    # Verify the mutator clears restarting
    test_ext = {"restart": {"verify": 600, "restarting": True}}
    captured_mutator(test_ext)
    assert "restarting" not in test_ext.get("restart", {}), "restarting flag should be cleared"


# ---- restart_bot() submit path ---------------------------------------------

def test_restart_bot_not_found_returns_failure():
    svc, _ = _svc_with_record(None)
    result = svc.restart_bot(publish_id=999, operator="op")
    assert result["success"] is False


def test_restart_bot_unsupported_status_returns_failure():
    record = _make_publish_record(status=PublishStatus.DRAFT.value)
    svc, _ = _svc_with_record(record)
    result = svc.restart_bot(publish_id=1, operator="op")
    assert result["success"] is False
    assert "does not support restart operation" in result["message"]


def test_restart_bot_missing_binding_returns_failure():
    record = _make_publish_record(status=PublishStatus.SUCCESS.value, ext={})
    svc, _ = _svc_with_record(record)
    result = svc.restart_bot(publish_id=1, operator="op")
    assert result["success"] is False


@pytest.mark.parametrize("in_place", [False, True])
def test_restart_bot_success_enqueues_durable_task_and_returns_stage(in_place):
    # #197: restart_bot no longer fire-and-forgets; it enqueues the durable
    # RESTART_TASK and returns the resolved stage/bot_uuid synchronously.
    from agentclaw.community.core.service_bot.services.publish_flow.tasks import (
        RESTART_TASK,
    )

    record = _make_publish_record(
        status=PublishStatus.SUCCESS.value,
        ext={"binding": {"online": 42}, "migration_path": "/m"},
    )
    svc, publish_service = _svc_with_record(record)
    publish_service.get_device_binding_by_id.return_value = Mock(device_id="BOT-x")
    svc._bot_service.get_bot_by_address = Mock(return_value={"bot_id": "bot-source"})
    svc._task_queue_service = Mock()

    result = svc.restart_bot(publish_id=1, operator="op", in_place=in_place)

    svc._task_queue_service.enqueue.assert_called_once()
    assert svc._task_queue_service.enqueue.call_args.args[1].get("in_place", False) is in_place
    assert svc._task_queue_service.enqueue.call_args.args[0] == RESTART_TASK
    assert result["success"] is True
    assert result["stage"] == PublishStage.ONLINE.value
    assert result["bot_uuid"] == "BOT-x"


def test_eval_teardown_handler_dispatches_to_execute_eval_teardown():
    # #197: the durable eval_teardown handler unpacks the payload and runs the
    # runner-based teardown; a non-success result becomes a Fail outcome.
    from agentclaw.community.core.service_bot.services.publish_flow.tasks import (
        EVAL_TEARDOWN_TASK,
        PublishEvalTeardownHandler,
    )
    from agentclaw.community.core.task_queue.types import Complete, Fail

    flow = Mock()
    flow.execute_eval_teardown = AsyncMock(
        return_value={"success": True, "bot_uuid": "BOT-eval", "baas_publish_id": 5}
    )
    handler = PublishEvalTeardownHandler(flow=flow, task_queue_service=Mock())
    assert handler.task_type == EVAL_TEARDOWN_TASK

    outcome = handler.handle(
        {"publish_id": 9, "bot_uuid": "BOT-eval", "operator": "op"}
    )
    assert isinstance(outcome, Complete)
    flow.execute_eval_teardown.assert_awaited_once_with(
        publish_id=9, bot_uuid="BOT-eval", operator="op"
    )

    flow.execute_eval_teardown = AsyncMock(return_value={"success": False, "message": "boom"})
    outcome = handler.handle(
        {"publish_id": 9, "bot_uuid": "BOT-eval", "operator": "op"}
    )
    assert isinstance(outcome, Fail)


def test_destroy_handler_dispatches_to_execute_offline_destroy():
    # #197 (H2/H3): the durable destroy handler runs the runner-based
    # execute_offline_destroy (idempotent via the offline_destroy op) and returns
    # Fail on a non-success result so a failed destroy retries instead of masking.
    from agentclaw.community.core.service_bot.services.publish_flow.tasks import (
        DESTROY_TASK,
        PublishDestroyHandler,
    )
    from agentclaw.community.core.task_queue.types import Complete, Fail

    flow = Mock()
    flow.execute_offline_destroy = AsyncMock(
        return_value={"success": True, "message": "ok", "baas_publish_id": 5}
    )
    handler = PublishDestroyHandler(flow=flow, task_queue_service=Mock())
    assert handler.task_type == DESTROY_TASK

    outcome = handler.handle({"publish_id": 4, "stage": "online", "operator": "op"})
    assert isinstance(outcome, Complete)
    flow.execute_offline_destroy.assert_awaited_once_with(
        publish_id=4, stage="online", operator="op"
    )

    flow.execute_offline_destroy = AsyncMock(return_value={"success": False, "message": "boom"})
    outcome = handler.handle({"publish_id": 4, "stage": "online", "operator": "op"})
    assert isinstance(outcome, Fail)


def test_approval_trigger_handler_dispatches_to_execute_approval_trigger():
    # #197: the durable AGREED-trigger handler unpacks the payload and drives the
    # approval service's status-CAS-guarded trigger; a non-success is a Fail.
    from agentclaw.community.core.service_bot.services.publish_flow.tasks import (
        APPROVAL_TRIGGER_TASK,
        PublishApprovalTriggerHandler,
    )
    from agentclaw.community.core.task_queue.types import Complete, Fail

    approval_service = Mock()
    approval_service.execute_approval_trigger = AsyncMock(
        return_value={"success": True, "message": "ok"}
    )
    handler = PublishApprovalTriggerHandler(
        approval_service_provider=lambda: approval_service
    )
    assert handler.task_type == APPROVAL_TRIGGER_TASK

    outcome = handler.handle({"publish_id": 3, "action": "online", "operator": "op"})
    assert isinstance(outcome, Complete)
    approval_service.execute_approval_trigger.assert_awaited_once_with(
        publish_id=3, action="online", operator="op"
    )

    approval_service.execute_approval_trigger = AsyncMock(
        return_value={"success": False, "message": "bad"}
    )
    outcome = handler.handle({"publish_id": 3, "action": "offline", "operator": "op"})
    assert isinstance(outcome, Fail)


# ---- retry() across source_status ------------------------------------------

@pytest.mark.asyncio
async def test_retry_rejects_non_failed_status():
    record = _make_publish_record(status=PublishStatus.VALIDATING.value)
    svc, _ = _svc_with_record(record)
    with pytest.raises(PublishFlowServiceError):
        await svc.retry(publish_id=1, operator="op")


@pytest.mark.asyncio
async def test_retry_missing_source_status_raises():
    record = _make_publish_record(status=PublishStatus.FAILED.value, ext={})
    svc, _ = _svc_with_record(record)
    with pytest.raises(PublishFlowServiceError):
        await svc.retry(publish_id=1, operator="op")


@pytest.mark.asyncio
async def test_retry_from_online_pub_always_reenqueues_online_release_even_when_current():
    """An ONLINE_PUB retry never pre-judges restart-vs-rerun: even with a
    COMPLETED, still-current online release in the ledger, retry re-enqueues the
    online_release task and lets its is_current_online_deployment gate decide
    (skip + poll). The old restart heuristic was the #341-era regression."""
    record = _make_publish_record(
        status=PublishStatus.FAILED.value,
        ext={"source_status": PublishStatus.ONLINE_PUB.value},
    )
    tq = Mock()
    svc, publish_service = _svc_with_record(record, task_queue_service=tq)
    op = svc._operation_runner.open_operation(
        publish_id=1, kind="upgrade", stage=PublishStage.ONLINE, bot_uuid="BOT-live"
    )
    svc._publish_operation_repo.record_workflow(op.id, baas_publish_id=9, bot_uuid="BOT-live")
    svc._publish_operation_repo.complete(op.id)
    assert svc.is_current_online_deployment(1) is True

    svc.execute_restart = AsyncMock()
    result = await svc.retry(publish_id=1, operator="op")

    svc.execute_restart.assert_not_awaited()
    tq.enqueue.assert_called_once()
    assert tq.enqueue.call_args.args[0] == "service_bot.publish.online_release"
    assert result.action == "process"
    # Release-branch rollback write must NOT carry the poll-redirect flag —
    # the poll must follow ext.publish.online, not a stale restart workflow.
    rollback_ext = publish_service.update_publish_status_with_ext.call_args.kwargs["ext"]
    assert "retry" not in rollback_ext


@pytest.mark.asyncio
async def test_retry_from_online_pub_not_recorded_reenqueues_online_release():
    # Online release never landed → the release work itself failed → retry re-runs
    # the online_release task rather than restarting a bot that was never created.
    record = _make_publish_record(
        status=PublishStatus.FAILED.value,
        ext={"source_status": PublishStatus.ONLINE_PUB.value},
    )
    tq = Mock()
    svc, publish_service = _svc_with_record(record, task_queue_service=tq)
    svc.restart_bot = Mock()
    result = await svc.retry(publish_id=1, operator="op")
    svc.restart_bot.assert_not_called()
    tq.enqueue.assert_called_once()
    assert tq.enqueue.call_args.args[0] == "service_bot.publish.online_release"
    assert result.action == "process"
    rollback_ext = publish_service.update_publish_status_with_ext.call_args.kwargs["ext"]
    assert "retry" not in rollback_ext


@pytest.mark.asyncio
async def test_retry_from_online_pub_clears_stale_retry_flag():
    """A stale retry=True from a prior retry cycle must be cleared in the same
    atomic rollback write on the release branch, or the poll would redirect to
    sync_restart_progress and sync a stale restart workflow (stranding)."""
    record = _make_publish_record(
        status=PublishStatus.FAILED.value,
        ext={"source_status": PublishStatus.ONLINE_PUB.value, "retry": True},
    )
    tq = Mock()
    svc, publish_service = _svc_with_record(record, task_queue_service=tq)
    await svc.retry(publish_id=1, operator="op")
    rollback_ext = publish_service.update_publish_status_with_ext.call_args.kwargs["ext"]
    assert "retry" not in rollback_ext


@pytest.mark.asyncio
async def test_retry_from_success_calls_restart_with_flag():
    """A SUCCESS record only fails via a failed restart-sync → retry re-restarts.
    It must NOT route through the release path: the record's release IS the
    current deployment, so the gate would skip BaaS and the retry would no-op."""
    record = _make_publish_record(
        status=PublishStatus.FAILED.value,
        ext={"source_status": PublishStatus.SUCCESS.value},
    )
    svc, publish_service = _svc_with_record(record)
    svc.execute_restart = AsyncMock(return_value={"success": True})
    result = await svc.retry(publish_id=1, operator="op")
    svc.execute_restart.assert_awaited_once()
    assert result.action == "restart"
    rollback_ext = publish_service.update_publish_status_with_ext.call_args.kwargs["ext"]
    assert rollback_ext["retry"] is True


@pytest.mark.asyncio
async def test_retry_from_validate_pub_calls_restart_with_flag():
    """VALIDATE_PUB stays on the restart branch (verify release cannot re-enter;
    verify/online symmetry deferred) and its rollback write carries retry=True
    so the poll redirects to sync_restart_progress."""
    record = _make_publish_record(
        status=PublishStatus.FAILED.value,
        ext={"source_status": PublishStatus.VALIDATE_PUB.value},
    )
    svc, publish_service = _svc_with_record(record)
    svc.execute_restart = AsyncMock(return_value={"success": True})
    result = await svc.retry(publish_id=1, operator="op")
    svc.execute_restart.assert_awaited_once()
    assert result.action == "restart"
    rollback_ext = publish_service.update_publish_status_with_ext.call_args.kwargs["ext"]
    assert rollback_ext["retry"] is True


@pytest.mark.asyncio
async def test_retry_from_built_source_enqueues_verify_flow():
    # retry must enqueue directly (NOT via process(), which is describe-only on BUILT)
    record = _make_publish_record(
        status=PublishStatus.FAILED.value,
        ext={"source_status": PublishStatus.BUILT.value},
    )
    tq = Mock()
    svc, _ = _svc_with_record(record, task_queue_service=tq)
    result = await svc.retry(publish_id=1, operator="op")
    tq.enqueue.assert_called_once()
    assert tq.enqueue.call_args.args[0] == "service_bot.publish.verify_flow"
    assert result.action == "process"


@pytest.mark.asyncio
async def test_execute_restore_draft_uses_migration_path_and_keeps_state():
    publish_service = Mock()
    build_service = Mock()
    bot_service = Mock()
    operation_repo = _real_ledger()
    operation = operation_repo.insert(
        {
            "publish_id": 2,
            "operation_kind": str(PublishOperationKind.DRAFT_RESTORE),
            "stage": PublishStage.DRAFT.value,
            "attempt": 1,
            "request_id": "draft-restore-2-1",
            "operator": "admin",
            "params": {
                "source_publish_id": 1,
                "source_version": 1,
                "deadline_at": (datetime.now() + timedelta(minutes=30)).isoformat(),
            },
        }
    )
    assert operation.id is not None
    svc = _pf(
        publish_service,
        build_service,
        Mock(),
        bot_service,
        _arca_router(build_service),
        publish_operation_repo=operation_repo,
    )
    draft = _make_publish_record(
        id=2, status=PublishStatus.DRAFT.value, version=2, last_pub_id=1
    )
    source = _make_publish_record(
        id=1,
        status=PublishStatus.UPGRADED.value,
        version=1,
        ext={"migration_path": "/artifact/v1/openclaw"},
    )
    publish_service.get_publish_by_id.side_effect = [draft, source]
    publish_service.get_device_binding_by_id.return_value = Mock(
        device_id="BOT-draft", status="ACTIVE"
    )
    bot_service.get_bot_by_address.return_value = {
        "bot_id": "bot-source",
        "entity_id": "u1",
        "binding_id": 77,
        "active_engine": "openclaw",
    }
    build_service.restore_draft_async = AsyncMock(return_value={
        "restore_type": "migration_path",
        "artifact_path": "/artifact/v1/openclaw",
        "draft_path": "/draft/openclaw",
    })

    result = await svc.execute_restore_draft(
        draft_publish_id=2, operation_id=operation.id, operator="admin"
    )

    assert result["status"] == "success"
    assert result["draft_binding_id"] == 77
    kwargs = build_service.restore_draft_async.await_args.kwargs
    assert kwargs["bot"] is bot_service.get_bot_by_address.return_value
    assert "device_id" not in kwargs["bot"]
    assert "bot_uuid" not in kwargs
    assert kwargs["source_version"] == 1
    assert kwargs["artifact_ext"]["migration_path"] == "/artifact/v1/openclaw"
    assert "config_artifact" not in kwargs["artifact_ext"]
    publish_service.update_publish_status.assert_not_called()


@pytest.mark.asyncio
async def test_execute_restore_draft_rejects_changed_last_publish_id():
    publish_service = Mock()
    build_service = Mock()
    bot_service = Mock()
    operation_repo = _real_ledger()
    operation = operation_repo.insert(
        {
            "publish_id": 2,
            "operation_kind": str(PublishOperationKind.DRAFT_RESTORE),
            "stage": PublishStage.DRAFT.value,
            "attempt": 1,
            "request_id": "draft-restore-2-1",
            "operator": "admin",
            "params": {
                "source_publish_id": 1,
                "source_version": 1,
                "deadline_at": (datetime.now() + timedelta(minutes=30)).isoformat(),
            },
        }
    )
    assert operation.id is not None
    svc = _pf(
        publish_service,
        build_service,
        Mock(),
        bot_service,
        _arca_router(build_service),
        publish_operation_repo=operation_repo,
    )
    publish_service.get_publish_by_id.return_value = _make_publish_record(
        id=2,
        status=PublishStatus.DRAFT.value,
        version=3,
        last_pub_id=9,
    )

    with pytest.raises(PublishFlowServiceError, match="上一版本已变化"):
        await svc.execute_restore_draft(
            draft_publish_id=2,
            operation_id=operation.id,
            operator="admin",
        )

    recorded = operation_repo.get_by_id(operation.id)
    assert recorded is not None
    assert recorded.state == PublishOperationState.FAILED.value
    assert "上一版本已变化" in recorded.last_error
    build_service.restore_draft_async.assert_not_called()
    build_service.restore_teclaw_draft_async.assert_not_called()


@pytest.mark.asyncio
async def test_execute_restore_draft_operation_mismatch_does_not_fail_other_operation():
    publish_service = Mock()
    build_service = Mock()
    operation_repo = Mock()
    operation_repo.get_by_id.return_value = PublishOperationRecord(
        id=7,
        publish_id=999,
        operation_kind=str(PublishOperationKind.DRAFT_RESTORE),
        stage=PublishStage.DRAFT.value,
        attempt=1,
        state=PublishOperationState.PENDING.value,
        request_id="draft-restore-999-1",
        params={
            "source_publish_id": 1,
            "source_version": 1,
            "deadline_at": (datetime.now() + timedelta(minutes=30)).isoformat(),
        },
        operator="admin",
    )
    publish_service.get_publish_by_id.return_value = _make_publish_record(
        id=2, status=PublishStatus.DRAFT.value, version=2, last_pub_id=1
    )
    svc = _pf(
        publish_service,
        build_service,
        Mock(),
        Mock(),
        _arca_router(build_service),
        publish_operation_repo=operation_repo,
    )

    with pytest.raises(PublishFlowServiceError, match="operation 与当前发布单不匹配"):
        await svc.execute_restore_draft(
            draft_publish_id=2,
            operation_id=7,
            operator="admin",
        )

    operation_repo.fail.assert_not_called()
    build_service.restore_draft_async.assert_not_called()
    build_service.restore_teclaw_draft_async.assert_not_called()


@pytest.mark.asyncio
async def test_execute_restore_draft_teclaw_uses_current_binding_and_historical_artifact():
    publish_service = Mock()
    build_service = Mock()
    bot_service = Mock()
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "teclaw"
    operation_repo = _real_ledger()
    operation = operation_repo.insert(
        {
            "publish_id": 2,
            "operation_kind": str(PublishOperationKind.DRAFT_RESTORE),
            "stage": PublishStage.DRAFT.value,
            "attempt": 1,
            "request_id": "draft-restore-2-1",
            "operator": "admin",
            "bot_uuid": "BOT-current-draft",
            "params": {
                "source_publish_id": 1,
                "source_version": 1,
                "deadline_at": (datetime.now() + timedelta(minutes=30)).isoformat(),
            },
        }
    )
    assert operation.id is not None
    svc = _pf(
        publish_service,
        build_service,
        baas_service,
        bot_service,
        _arca_router(build_service),
        publish_operation_repo=operation_repo,
    )
    draft = _make_publish_record(
        id=2, status=PublishStatus.DRAFT.value, version=2, last_pub_id=1
    )
    historical_artifact = {
        "schema_version": 4,
        "engine_type": "teclaw",
        "resources": [{"name": "old.txt", "store": "bot-data", "path": "old"}],
        "engine_ext": {"stage": "release"},
    }
    source = _make_publish_record(
        id=1,
        status=PublishStatus.UPGRADED.value,
        version=1,
        ext={"config_artifact": historical_artifact},
    )
    publish_service.get_publish_by_id.side_effect = [draft, source]
    publish_service.get_device_binding_by_id.return_value = Mock(
        device_id="BOT-current-draft", status="ACTIVE"
    )
    bot_service.get_bot_by_address.return_value = {
        "bot_id": "bot-source",
        "entity_id": "u1",
        "binding_id": 77,
        "active_engine": "teclaw",
    }
    async def _restore_teclaw_draft(**kwargs):
        if kwargs.get("baas_publish_id") is None:
            return {
                "restore_type": "config_artifact",
                "publish_id": 901,
                "bot_uuid": "BOT-current-draft",
                "baas_status": "SUBMITTED",
                "status": "restoring",
            }
        return {
            "restore_type": "config_artifact",
            "baas_publish_id": 901,
            "baas_status": "SUCCESS",
            "status": "success",
        }
    build_service.restore_teclaw_draft_async = AsyncMock(
        side_effect=_restore_teclaw_draft
    )

    result = await svc.execute_restore_draft(
        draft_publish_id=2,
        operation_id=operation.id,
        operator="admin",
    )

    assert result["status"] == "success"
    assert result["draft_binding_id"] == 77
    assert build_service.restore_teclaw_draft_async.await_count == 2
    kwargs = build_service.restore_teclaw_draft_async.await_args_list[0].kwargs
    assert kwargs["bot"] is bot_service.get_bot_by_address.return_value
    assert "device_id" not in kwargs["bot"]
    assert kwargs["bot_uuid"] == "BOT-current-draft"
    assert kwargs["owner_id"] == "u1"
    assert kwargs["source_version"] == 1
    assert kwargs["artifact_ext"]["config_artifact"] == historical_artifact
    assert kwargs["artifact_ext"]["config_artifact"] is not historical_artifact
    assert kwargs["request_id"]
    progress_kwargs = build_service.restore_teclaw_draft_async.await_args_list[1].kwargs
    assert progress_kwargs["baas_publish_id"] == 901
    recorded = operation_repo.get_by_id(operation.id)
    assert recorded is not None
    assert recorded.baas_publish_id == 901
    assert recorded.bot_uuid == "BOT-current-draft"
    assert recorded.state == "completed"
    build_service.restore_draft_async.assert_not_called()

@pytest.mark.asyncio
async def test_execute_restore_draft_teclaw_resumes_recorded_workflow_without_reissue():
    publish_service = Mock()
    build_service = Mock()
    bot_service = Mock()
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "teclaw"
    operation_repo = _real_ledger()
    operation = operation_repo.insert(
        {
            "publish_id": 2,
            "operation_kind": str(PublishOperationKind.DRAFT_RESTORE),
            "stage": PublishStage.DRAFT.value,
            "attempt": 1,
            "request_id": "draft-restore-2-1",
            "operator": "admin",
            "bot_uuid": "BOT-current-draft",
            "params": {
                "source_publish_id": 1,
                "source_version": 1,
                "deadline_at": (datetime.now() + timedelta(minutes=30)).isoformat(),
            },
        }
    )
    operation = operation_repo.record_workflow(
        operation.id, baas_publish_id=901, bot_uuid="BOT-current-draft"
    )
    assert operation is not None

    svc = _pf(
        publish_service,
        build_service,
        baas_service,
        bot_service,
        _arca_router(build_service),
        publish_operation_repo=operation_repo,
    )
    draft = _make_publish_record(
        id=2, status=PublishStatus.DRAFT.value, version=2, last_pub_id=1
    )
    historical_artifact = {
        "schema_version": 4,
        "engine_type": "teclaw",
        "resources": [],
    }
    source = _make_publish_record(
        id=1,
        status=PublishStatus.UPGRADED.value,
        version=1,
        ext={"config_artifact": historical_artifact},
    )
    publish_service.get_publish_by_id.side_effect = [draft, source]
    publish_service.get_device_binding_by_id.return_value = Mock(
        device_id="BOT-current-draft", status="ACTIVE"
    )
    bot_service.get_bot_by_address.return_value = {
        "bot_id": "bot-source",
        "entity_id": "u1",
        "binding_id": 77,
        "active_engine": "teclaw",
    }
    build_service.restore_teclaw_draft_async = AsyncMock(
        return_value={
            "restore_type": "config_artifact",
            "baas_publish_id": 901,
            "baas_status": "SUCCESS",
            "status": "success",
        }
    )

    result = await svc.execute_restore_draft(
        draft_publish_id=2,
        operation_id=operation.id,
        operator="admin",
    )

    assert result["status"] == "success"
    build_service.restore_teclaw_draft_async.assert_awaited_once()
    kwargs = build_service.restore_teclaw_draft_async.await_args.kwargs
    assert kwargs["baas_publish_id"] == 901
    assert kwargs["request_id"] is None
    recorded = operation_repo.get_by_id(operation.id)
    assert recorded.state == PublishOperationState.COMPLETED.value


@pytest.mark.asyncio
async def test_execute_restore_draft_teclaw_crash_after_issue_resumes_via_adopt():
    publish_service = Mock()
    build_service = Mock()
    bot_service = Mock()
    baas_service = Mock()
    baas_service.resolve_container_provider.return_value = "teclaw"
    operation_repo = _real_ledger()
    operation = operation_repo.insert(
        {
            "publish_id": 2,
            "operation_kind": str(PublishOperationKind.DRAFT_RESTORE),
            "stage": PublishStage.DRAFT.value,
            "attempt": 1,
            "request_id": "draft-restore-2-1",
            "operator": "admin",
            "bot_uuid": "BOT-current-draft",
            "params": {
                "source_publish_id": 1,
                "source_version": 1,
                "deadline_at": (datetime.now() + timedelta(minutes=30)).isoformat(),
            },
        }
    )
    assert operation.id is not None

    real_record_workflow = operation_repo.record_workflow
    record_attempts = 0

    def _record_workflow_crashes_once(*args, **kwargs):
        nonlocal record_attempts
        record_attempts += 1
        if record_attempts == 1:
            raise RuntimeError("database unavailable after BaaS accepted update")
        return real_record_workflow(*args, **kwargs)

    operation_repo.record_workflow = Mock(side_effect=_record_workflow_crashes_once)
    svc = _pf(
        publish_service,
        build_service,
        baas_service,
        bot_service,
        _arca_router(build_service),
        publish_operation_repo=operation_repo,
    )
    draft = _make_publish_record(
        id=2, status=PublishStatus.DRAFT.value, version=2, last_pub_id=1
    )
    source = _make_publish_record(
        id=1,
        status=PublishStatus.UPGRADED.value,
        version=1,
        ext={
            "config_artifact": {
                "schema_version": 4,
                "engine_type": "teclaw",
                "resources": [],
            }
        },
    )
    publish_service.get_publish_by_id.side_effect = [draft, source, draft, source]
    publish_service.get_device_binding_by_id.return_value = Mock(
        device_id="BOT-current-draft", status="ACTIVE"
    )
    bot_service.get_bot_by_address.return_value = {
        "bot_id": "bot-source",
        "entity_id": "u1",
        "binding_id": 77,
        "active_engine": "teclaw",
    }
    baas_service.list_bot_publishes.side_effect = [
        [],
        [{"id": 901, "publish_type": "UPDATE"}],
    ]
    build_service.restore_teclaw_draft_async = AsyncMock(
        side_effect=[
            {
                "restore_type": "config_artifact",
                "publish_id": 901,
                "bot_uuid": "BOT-current-draft",
                "baas_status": "SUBMITTED",
                "status": "restoring",
            },
            {
                "restore_type": "config_artifact",
                "baas_publish_id": 901,
                "baas_status": "SUCCESS",
                "status": "success",
            },
        ]
    )

    with pytest.raises(DraftRestoreRetryableError, match="database unavailable"):
        await svc.execute_restore_draft(
            draft_publish_id=2, operation_id=operation.id, operator="admin"
        )

    in_doubt = operation_repo.get_by_id(operation.id)
    assert in_doubt.state == PublishOperationState.PENDING.value
    assert in_doubt.baas_publish_id is None

    result = await svc.execute_restore_draft(
        draft_publish_id=2, operation_id=operation.id, operator="admin"
    )

    assert result["status"] == "success"
    assert build_service.restore_teclaw_draft_async.await_count == 2
    issue_call, poll_call = build_service.restore_teclaw_draft_async.await_args_list
    assert issue_call.kwargs["baas_publish_id"] is None
    assert issue_call.kwargs["request_id"]
    assert poll_call.kwargs["baas_publish_id"] == 901
    assert poll_call.kwargs["request_id"] is None
    recorded = operation_repo.get_by_id(operation.id)
    assert recorded.baas_publish_id == 901
    assert recorded.state == PublishOperationState.COMPLETED.value


@pytest.mark.asyncio
async def test_execute_restore_draft_rejects_operation_without_deadline():
    publish_service = Mock()
    build_service = Mock()
    operation_repo = Mock()
    operation_repo.get_by_id.return_value = PublishOperationRecord(
        id=7,
        publish_id=2,
        operation_kind=str(PublishOperationKind.DRAFT_RESTORE),
        stage=PublishStage.DRAFT.value,
        attempt=1,
        state=PublishOperationState.PENDING.value,
        request_id="draft-restore-2-1",
        bot_uuid="BOT-current-draft",
        params={"source_publish_id": 1, "source_version": 1},
        operator="admin",
    )
    publish_service.get_publish_by_id.return_value = _make_publish_record(
        id=2, status=PublishStatus.DRAFT.value, version=2, last_pub_id=1
    )
    svc = _pf(
        publish_service,
        build_service,
        Mock(),
        Mock(),
        _arca_router(build_service),
        publish_operation_repo=operation_repo,
    )

    with pytest.raises(PublishFlowServiceError, match="缺少有效的 deadline_at"):
        await svc.execute_restore_draft(
            draft_publish_id=2,
            operation_id=7,
            operator="admin",
        )

    operation_repo.fail.assert_called_once_with(
        7, "草稿恢复 operation 缺少有效的 deadline_at"
    )
    build_service.restore_teclaw_draft_async.assert_not_called()
    build_service.restore_draft_async.assert_not_called()


@pytest.mark.asyncio
async def test_execute_restore_draft_marks_operation_failed_after_30_minutes():
    publish_service = Mock()
    build_service = Mock()
    operation_repo = Mock()
    operation_repo.get_by_id.return_value = PublishOperationRecord(
        id=7,
        publish_id=2,
        operation_kind=str(PublishOperationKind.DRAFT_RESTORE),
        stage=PublishStage.DRAFT.value,
        attempt=1,
        state=PublishOperationState.ID_RECORDED.value,
        request_id="draft-restore-2-1",
        bot_uuid="BOT-current-draft",
        baas_publish_id=901,
        params={
            "source_publish_id": 1,
            "source_version": 1,
            "deadline_at": (datetime.now() - timedelta(minutes=1)).isoformat(),
        },
        operator="admin",
    )
    publish_service.get_publish_by_id.return_value = _make_publish_record(
        id=2, status=PublishStatus.DRAFT.value, version=2, last_pub_id=1
    )
    svc = _pf(
        publish_service,
        build_service,
        Mock(),
        Mock(),
        _arca_router(build_service),
        publish_operation_repo=operation_repo,
    )

    with pytest.raises(PublishFlowServiceError, match="默认限制 30 分钟"):
        await svc.execute_restore_draft(
            draft_publish_id=2,
            operation_id=7,
            operator="admin",
        )

    operation_repo.fail.assert_called_once_with(
        7, "恢复草稿超时（默认限制 30 分钟）"
    )
    build_service.restore_teclaw_draft_async.assert_not_called()
    build_service.restore_draft_async.assert_not_called()


@pytest.mark.asyncio
async def test_execute_restore_draft_completed_operation_replay_is_noop():
    publish_service = Mock()
    build_service = Mock()
    operation_repo = Mock()
    operation_repo.get_by_id.return_value = PublishOperationRecord(
        id=7,
        publish_id=2,
        operation_kind=str(PublishOperationKind.DRAFT_RESTORE),
        stage=PublishStage.DRAFT.value,
        attempt=1,
        state=PublishOperationState.COMPLETED.value,
        request_id="draft-restore-2-1",
        result={"restore_type": "config_artifact", "draft_binding_id": 77},
        operator="admin",
    )
    # The user may already have advanced the draft after restore completed. A
    # redelivered queue task must still acknowledge the completed ledger row.
    publish_service.get_publish_by_id.return_value = _make_publish_record(
        id=2, status=PublishStatus.BUILDING.value, version=2, last_pub_id=1
    )
    svc = _pf(
        publish_service,
        build_service,
        Mock(),
        Mock(),
        _arca_router(build_service),
        publish_operation_repo=operation_repo,
    )

    result = await svc.execute_restore_draft(
        draft_publish_id=2, operation_id=7, operator="admin"
    )

    assert result == {
        "restore_type": "config_artifact",
        "draft_binding_id": 77,
        "status": "success",
    }
    operation_repo.fail.assert_not_called()
    build_service.restore_teclaw_draft_async.assert_not_called()
    build_service.restore_draft_async.assert_not_called()


@pytest.mark.asyncio
async def test_retry_audit_actor_is_separate_from_execution_owner():
    record = _make_publish_record(
        status=PublishStatus.FAILED.value,
        ext={"source_status": PublishStatus.ONLINE_PUB.value},
    )
    queue = Mock()
    svc, publish_service = _svc_with_record(record, task_queue_service=queue)

    result = await svc.retry(
        publish_id=1, operator="execution-owner", audit_operator_id="admin-actor"
    )

    assert result.status == PublishStatus.ONLINE_PUB
    assert publish_service.update_publish_status_with_ext.call_args.kwargs[
        "audit_operator_id"
    ] == "admin-actor"
    assert queue.enqueue.call_args.args[1]["operator"] == "execution-owner"


# ---- manual online publish mode -------------------------------------------

def test_resolve_auto_approve_publish_maps_online_manual_and_keeps_verify_auto():
    from agentclaw.community.core.service_bot.services.publish_flow.release_stage import (
        ONLINE_SPEC,
        VERIFY_SPEC,
        resolve_auto_approve_publish,
    )

    auto_record = _make_publish_record(ext={})
    manual_record = _make_publish_record(ext={"publish_mode": "manual"})

    assert resolve_auto_approve_publish(auto_record, ONLINE_SPEC) is True
    assert resolve_auto_approve_publish(manual_record, ONLINE_SPEC) is False
    # Verify never gains manual mode: the stage alone forces all-auto.
    assert resolve_auto_approve_publish(manual_record, VERIFY_SPEC) is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "expected"), [("auto", True), (None, True), ("manual", False)])
async def test_online_first_release_forwards_publish_mode_to_baas(mode, expected):
    publish_service = Mock()
    publish_service.create_device_binding.return_value = 55
    build_service = Mock()
    build_service.release_async = AsyncMock(
        return_value={"bot_uuid": "BOT-1", "publish_id": 9}
    )
    svc = _pf(publish_service, build_service, Mock(), Mock(), _arca_router(build_service))
    ext = {"migration_path": "/snapshot/1"}
    if mode is not None:
        ext["publish_mode"] = mode
    svc._ext_state.get_latest_ext = Mock(return_value=ext)
    svc._ext_state.update_status = Mock()
    record = _make_publish_record(status=PublishStatus.ONLINE_PUB.value, ext=ext)

    await svc._execute_first_release(
        publish_record=record,
        operator="op",
        migration_path="/snapshot/1",
        bot={
            "bot_id": "b2",
            "owner_id": "u1",
            "bot_type": "service",
            "active_engine": "claude_code",
        },
    )

    assert build_service.release_async.await_args.kwargs["auto_approve_publish"] is expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "expected"), [("auto", True), (None, True), ("manual", False)])
async def test_online_upgrade_release_forwards_publish_mode_to_baas(
    monkeypatch, mode, expected
):
    from agentclaw.community.core.service_bot.services.publish_flow import (
        release_stage as release_stage_module,
    )
    from agentclaw.community.core.service_bot.services.publish_flow.release_stage import (
        ONLINE_SPEC,
    )

    publish_service = Mock()
    build_service = Mock()
    build_service.upgrade_async = AsyncMock(
        return_value={"bot_uuid": "BOT-1", "publish_id": 9}
    )
    svc = _pf(publish_service, build_service, Mock(), Mock(), _arca_router(build_service))
    svc._ext_state.get_latest_ext_snapshot = Mock(return_value=({}, None))
    svc._ext_state.update_status = Mock()
    svc._release_runner._operation_runner = Mock()

    op = Mock(bot_uuid="BOT-1", baas_publish_id=88, result={})

    async def fake_acquire(_runner, *, issue, **kwargs):
        await issue()
        return op

    monkeypatch.setattr(
        release_stage_module, "acquire_deploy_workflow", fake_acquire
    )
    ext = {"migration_path": "/snapshot/1"}
    if mode is not None:
        ext["publish_mode"] = mode
    record = _make_publish_record(status=PublishStatus.ONLINE_PUB.value, ext=ext)

    await svc._release_runner.upgrade_release(
        ONLINE_SPEC,
        record,
        "op",
        "/snapshot/1",
        {"bot_id": "b2", "owner_id": "u1", "bot_type": "service",
         "active_engine": "claude_code"},
        bot_uuid="BOT-1",
        existing_binding_id=88,
        fallback=AsyncMock(),
    )

    assert build_service.upgrade_async.await_args.kwargs["auto_approve_publish"] is expected


@pytest.mark.asyncio
async def test_advance_publish_progress_keeps_manual_batch_gate_polling():
    # Manual mode leaves BaaS at APPROVING between batches; the poll must report
    # progress without advancing the record, so the durable poll task reschedules.
    record = _make_publish_record(
        status=PublishStatus.ONLINE_PUB.value,
        ext={"publish_mode": "manual", "publish": {"online": 7701}},
    )
    svc, _ = _svc_with_record(record)
    svc.get_baas_publish_progress = Mock(return_value={"status": "APPROVING"})

    result = svc.advance_publish_progress(1)

    assert result.status == PublishStatus.ONLINE_PUB
    assert result.data["status"] == "APPROVING"
    assert "APPROVING" in result.message
