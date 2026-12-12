"""Unit coverage for the lossless (co-existing) service-bot release."""

from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace

import pytest

from agentclaw.community.core.service_bot.services.lossless_release_routing import (
    DEFAULT_TRAFFIC_STAGES,
    LOSSLESS_RELEASE_KEY,
    STATE_READY,
    STATE_RETIRED,
    STATE_ROLLED_BACK,
    STATE_SWITCHED,
    STATE_SWITCHING,
    TRAFFIC_SIDE_NEW,
    TRAFFIC_SIDE_OLD,
    build_lossless_state,
    normalize_stages,
    persist_session_affinity,
    pin_session_affinity,
    select_routed_binding,
    side_for_percent,
    traffic_bucket,
)
from agentclaw.community.core.service_bot.services.publish_flow.errors import (
    PublishFlowServiceError,
)
from agentclaw.community.core.service_bot.services.publish_flow.lossless_release_mixin import (
    LosslessReleaseMixin,
)
from agentclaw.community.core.service_bot.services.publish_flow.release_phase_mixin import (
    ReleasePhaseMixin,
)
from agentclaw.community.core.service_bot.services.publish_flow.upgrade_resolution_mixin import (
    UpgradeResolutionMixin,
)
from agentclaw.community.core.service_bot.repository.models import PublishStatus
from agentclaw.community.core.devices.services.device_instance_service import (
    DeviceInstanceService,
)


class _FakeBuildService:
    def __init__(self) -> None:
        self.retired: list[str] = []

    def retire_superseded_bot(self, bot_uuid: str, operator: str = "system"):
        self.retired.append(bot_uuid)
        return 900 + len(self.retired)


class _FakePublishService:
    def __init__(self, binding_device_id: str = "new-uuid") -> None:
        self.binding_device_id = binding_device_id

    def get_device_binding_by_id(self, binding_id: int):
        return SimpleNamespace(device_id=self.binding_device_id)


class _FakeFacade(LosslessReleaseMixin):
    def __init__(self, *, state: dict, health: dict | None = None) -> None:
        self.record = SimpleNamespace(
            id=1,
            ext={LOSSLESS_RELEASE_KEY: state},
            status="success",
            last_pub_id=0,
        )
        self._health = health or {"healthy": True}
        self._build_service = _FakeBuildService()
        self._publish_service = _FakePublishService()
        self.released: list[tuple[int, int | None]] = []

    def get_publish_record(self, publish_id: int):
        return self.record

    def _mutate_and_update_ext(self, publish_id: int, mutator):
        ext = copy.deepcopy(self.record.ext or {})
        mutator(ext)
        self.record.ext = ext
        return ext

    def _lossless_health_snapshot(self, publish_record, state):
        return self._health

    def _release_binding(self, binding_id, *, destroy_publish_id):
        self.released.append((binding_id, destroy_publish_id))


class _FakeProviderBehavior:
    def __init__(self, supports_scale: bool = True) -> None:
        self.supports_scale = supports_scale


class _FakeProviderBehaviors:
    def __init__(self, supports_scale: bool = True) -> None:
        self._behavior = _FakeProviderBehavior(supports_scale)

    def resolve(self, provider: str):
        return self._behavior


class _FakeReleaseRunner:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def first_release(self, *args, **kwargs):
        self.calls.append({"args": args, "kwargs": kwargs})
        return "released"


def _active_state(**overrides) -> dict:
    state = build_lossless_state(
        stages=DEFAULT_TRAFFIC_STAGES,
        old_binding_id=11,
        old_bot_uuid="old-uuid",
        device_count=2,
        canary_id="canary-1",
    )
    state.update(
        {
            "state": STATE_READY,
            "new_binding_id": 22,
            "new_bot_uuid": "new-uuid",
        }
    )
    state.update(overrides)
    return state


def test_normalize_stages_defaults_and_validation():
    assert normalize_stages(None) == list(DEFAULT_TRAFFIC_STAGES)
    assert normalize_stages([5, 25, 100]) == [5, 25, 100]
    with pytest.raises(ValueError):
        normalize_stages([10, 10, 100])
    with pytest.raises(ValueError):
        normalize_stages([10, 50])
    with pytest.raises(ValueError):
        normalize_stages([0, 100])
    # AC3 requires at least one intermediate (<100) stage before the full cut.
    with pytest.raises(ValueError):
        normalize_stages([100])
    # Empty still falls back to the default (which has an intermediate stage).
    assert normalize_stages([]) == list(DEFAULT_TRAFFIC_STAGES)


class _FakeResolutionPublishService:
    def __init__(self, previous_record, bindings) -> None:
        self.previous_record = previous_record
        self.bindings = bindings

    def get_publish_by_id(self, publish_id):
        return self.previous_record

    def get_device_binding_by_id(self, binding_id):
        return self.bindings.get(int(binding_id))


def test_lossless_old_target_ignores_own_failed_binding():
    """A retry after a failed online deploy must resolve the *live previous*
    version from last_pub_id, never this record's own failed new binding (P1)."""
    previous = SimpleNamespace(ext={"binding": {"online": 11}})
    facade = UpgradeResolutionMixin()
    facade._publish_service = _FakeResolutionPublishService(
        previous,
        {
            11: SimpleNamespace(device_id="old-uuid"),
            900: SimpleNamespace(device_id="failed-new-uuid"),
        },
    )
    record = SimpleNamespace(ext={"binding": {"online": 900}}, last_pub_id=5)
    assert facade._resolve_lossless_old_target(record) == ("old-uuid", 11)


def test_lossless_old_target_reuses_recorded_initial_state():
    facade = UpgradeResolutionMixin()
    facade._publish_service = _FakeResolutionPublishService(
        SimpleNamespace(ext={"binding": {"online": 11}}),
        {11: SimpleNamespace(device_id="old-uuid")},
    )
    record = SimpleNamespace(
        ext={
            LOSSLESS_RELEASE_KEY: {
                "enabled": True,
                "old_bot_uuid": "recorded-old",
                "old_binding_id": 3,
            },
            "binding": {"online": 900},
        },
        last_pub_id=5,
    )
    assert facade._resolve_lossless_old_target(record) == ("recorded-old", 3)


def test_lossless_old_target_without_previous_release_is_empty():
    facade = UpgradeResolutionMixin()
    facade._publish_service = _FakeResolutionPublishService(None, {})
    record = SimpleNamespace(ext={"binding": {"online": 900}}, last_pub_id=0)
    assert facade._resolve_lossless_old_target(record) == (None, None)


def _previous_lossless_record(*, state: str, traffic_percent: int = 0):
    lossless = build_lossless_state(
        stages=DEFAULT_TRAFFIC_STAGES,
        old_binding_id=11,
        old_bot_uuid="old-uuid",
        device_count=2,
        canary_id="previous-canary",
    )
    lossless.update(
        {
            "state": state,
            "traffic_percent": traffic_percent,
            "new_binding_id": 22,
            "new_bot_uuid": "new-uuid",
        }
    )
    # The raw online binding points at the predecessor's *new* version, which
    # is wrong after a rollback: a fix must ignore it and use routed state.
    return SimpleNamespace(
        ext={"binding": {"online": 22}, LOSSLESS_RELEASE_KEY: lossless}
    )


def test_lossless_old_target_uses_old_version_after_previous_rollback():
    """A rolled-back predecessor destroyed its new bot but kept binding 22 on
    the record; the next release must target the live old version (P1)."""
    facade = UpgradeResolutionMixin()
    facade._publish_service = _FakeResolutionPublishService(
        _previous_lossless_record(state=STATE_ROLLED_BACK),
        {
            11: SimpleNamespace(device_id="old-uuid"),
            22: SimpleNamespace(device_id="new-uuid"),
        },
    )
    record = SimpleNamespace(ext={}, last_pub_id=5)
    assert facade._resolve_lossless_old_target(record) == ("old-uuid", 11)


def test_lossless_old_target_uses_new_version_of_unfinalized_predecessor():
    """A predecessor that reached 100% but was not finalized serves from its
    new version; the next release must shift traffic from there."""
    facade = UpgradeResolutionMixin()
    facade._publish_service = _FakeResolutionPublishService(
        _previous_lossless_record(state=STATE_SWITCHED, traffic_percent=100),
        {
            11: SimpleNamespace(device_id="old-uuid"),
            22: SimpleNamespace(device_id="new-uuid"),
        },
    )
    record = SimpleNamespace(ext={}, last_pub_id=5)
    assert facade._resolve_lossless_old_target(record) == ("new-uuid", 22)


def test_lossless_old_target_rejects_destroyed_routed_binding():
    """Even the state-selected binding is refused when BaaS reports the bot as
    gone, so we fail closed instead of routing to a destroyed instance."""
    facade = UpgradeResolutionMixin()
    facade._publish_service = _FakeResolutionPublishService(
        _previous_lossless_record(state=STATE_ROLLED_BACK),
        {11: SimpleNamespace(device_id="old-uuid")},
    )
    facade._baas_service = SimpleNamespace(
        get_bot=lambda **kwargs: {"status": "RELEASED"}
    )
    record = SimpleNamespace(ext={}, last_pub_id=5)
    assert facade._resolve_lossless_old_target(record) == (None, None)


@pytest.mark.parametrize("percent", [1, 10, 50, 99])
def test_lossless_old_target_fails_closed_on_partial_switch(percent):
    """A predecessor mid cut-over (0 < traffic < 100) has no single live
    version; the next release must not resolve its new side as the old one."""
    facade = UpgradeResolutionMixin()
    facade._publish_service = _FakeResolutionPublishService(
        _previous_lossless_record(state=STATE_SWITCHING, traffic_percent=percent),
        {
            11: SimpleNamespace(device_id="old-uuid"),
            22: SimpleNamespace(device_id="new-uuid"),
        },
    )
    record = SimpleNamespace(ext={}, last_pub_id=5)
    with pytest.raises(PublishFlowServiceError):
        facade._resolve_lossless_old_target(record)


def test_lossless_old_target_rechecks_recorded_old_bot_liveness():
    """The recorded old_* target is re-checked for liveness, not trusted
    blindly: a destroyed recorded bot fails closed."""
    facade = UpgradeResolutionMixin()
    facade._publish_service = _FakeResolutionPublishService(
        SimpleNamespace(ext={"binding": {"online": 11}}),
        {11: SimpleNamespace(device_id="recorded-old")},
    )
    facade._baas_service = SimpleNamespace(
        get_bot=lambda **kwargs: {"status": "RELEASED"}
    )
    record = SimpleNamespace(
        ext={
            LOSSLESS_RELEASE_KEY: {
                "enabled": True,
                "old_bot_uuid": "recorded-old",
                "old_binding_id": 3,
            },
            "binding": {"online": 900},
        },
        last_pub_id=5,
    )
    assert facade._resolve_lossless_old_target(record) == (None, None)


def test_lossless_opt_in_is_required():
    facade = _FakeFacade(state={})
    assert facade._should_use_lossless_release(facade.record) is False
    facade = _FakeFacade(state=_active_state())
    assert facade._should_use_lossless_release(facade.record) is False  # no last_pub_id


def test_select_routed_binding_follows_lifecycle():
    ext = {LOSSLESS_RELEASE_KEY: _active_state(traffic_percent=0)}
    assert select_routed_binding(ext, traffic_key="u1") == 11

    ext = {
        LOSSLESS_RELEASE_KEY: _active_state(state=STATE_SWITCHED, traffic_percent=100)
    }
    assert select_routed_binding(ext, traffic_key="u1") == 22

    ext = {
        LOSSLESS_RELEASE_KEY: _active_state(state=STATE_ROLLED_BACK, traffic_percent=0)
    }
    assert select_routed_binding(ext, traffic_key="u1") == 11

    ext = {
        LOSSLESS_RELEASE_KEY: _active_state(state=STATE_RETIRED, traffic_percent=100)
    }
    assert select_routed_binding(ext, traffic_key="u1") == 22


def test_select_routed_binding_is_sticky_percentage():
    ext = {LOSSLESS_RELEASE_KEY: _active_state(traffic_percent=30)}
    first = select_routed_binding(ext, traffic_key="staff-1")
    for _ in range(10):
        assert select_routed_binding(ext, traffic_key="staff-1") == first
    # Administrative reads with no caller identity keep the primary binding.
    assert select_routed_binding(ext) == 22
    # No canary marker → no override at all.
    assert select_routed_binding({}) is None


def test_session_affinity_keeps_one_session_on_one_version():
    state = _active_state(state=STATE_SWITCHING, traffic_percent=30)
    ext = {LOSSLESS_RELEASE_KEY: state}
    old_key = next(
        key
        for key in (f"session-{i}" for i in range(500))
        if traffic_bucket(key, state["canary_id"]) >= 30
    )
    new_key = next(
        key
        for key in (f"session-{i}" for i in range(500))
        if traffic_bucket(key, state["canary_id"]) < 30
    )
    assert select_routed_binding(ext, traffic_key=old_key) == 11
    assert select_routed_binding(ext, traffic_key=new_key) == 22
    assert pin_session_affinity(state, old_key) is True
    assert pin_session_affinity(state, new_key) is True

    # A later stage must not re-bucket a session that already connected.
    state["traffic_percent"] = 90
    assert select_routed_binding(ext, traffic_key=old_key) == 11
    assert select_routed_binding(ext, traffic_key=new_key) == 22
    assert state["session_affinity"][old_key] == TRAFFIC_SIDE_OLD
    assert state["session_affinity"][new_key] == TRAFFIC_SIDE_NEW


def test_session_affinity_only_applies_while_switching():
    state = _active_state(state=STATE_SWITCHING, traffic_percent=50)
    key = "session-1"
    assert pin_session_affinity(state, key) is True

    # A full cut-over is a global answer: pinned old sessions still drain to new.
    state["state"] = STATE_SWITCHED
    state["traffic_percent"] = 100
    assert select_routed_binding({LOSSLESS_RELEASE_KEY: state}, traffic_key=key) == 22

    # Ready / switched never pin: the whole population is on one side anyway.
    ready = _active_state(state=STATE_READY, traffic_percent=30)
    assert pin_session_affinity(ready, key) is False
    assert ready.get("session_affinity") == {}


class _CasPublishRepo:
    """Minimal publish repo with the CAS surface the affinity pin needs."""

    def __init__(self, record) -> None:
        self.record = record
        self.writes = 0

    def get_by_id(self, publish_id: int):
        return self.record if publish_id == self.record.id else None

    def get_latest_success_by_source_bot_id(self, bot_id: str, env: str):
        return self.record

    def compare_and_set_ext(self, *, publish_id: int, expected_ext, ext):
        if publish_id != self.record.id or self.record.ext != expected_ext:
            return None
        self.record.ext = ext
        self.writes += 1
        return self.record


def test_persist_session_affinity_writes_once_and_is_idempotent():
    state = _active_state(state=STATE_SWITCHING, traffic_percent=50)
    record = SimpleNamespace(id=42, ext={LOSSLESS_RELEASE_KEY: state})
    repo = _CasPublishRepo(record)

    assert persist_session_affinity(repo, 42, "session-1") is True
    assert repo.writes == 1
    assert record.ext[LOSSLESS_RELEASE_KEY]["session_affinity"]["session-1"] == (
        side_for_percent(state, "session-1")
    )
    assert persist_session_affinity(repo, 42, "session-1") is False
    assert repo.writes == 1


def test_advance_requires_health_gate():
    facade = _FakeFacade(
        state=_active_state(),
        health={"healthy": False, "reason": "not ready"},
    )
    with pytest.raises(PublishFlowServiceError):
        facade.advance_lossless_release(1, operator="op")
    # Refused before any write.
    assert facade.record.ext[LOSSLESS_RELEASE_KEY]["traffic_percent"] == 0


def test_advance_walks_stages_to_full_cutover():
    facade = _FakeFacade(state=_active_state())
    first = facade.advance_lossless_release(1, operator="op")
    assert first["traffic_percent"] == 10
    second = facade.advance_lossless_release(1, operator="op")
    assert second["traffic_percent"] == 50
    third = facade.advance_lossless_release(1, operator="op")
    assert third["traffic_percent"] == 100
    assert facade.record.ext[LOSSLESS_RELEASE_KEY]["state"] == STATE_SWITCHED


def test_rollback_switches_traffic_first_and_cleans_new_version():
    facade = _FakeFacade(state=_active_state(traffic_percent=50))
    result = facade.rollback_lossless_release(1, operator="op")
    state = facade.record.ext[LOSSLESS_RELEASE_KEY]
    assert state["state"] == STATE_ROLLED_BACK
    assert state["traffic_percent"] == 0
    assert facade._build_service.retired == ["new-uuid"]
    assert result["cleanup_error"] is None


def test_rollback_during_releasing_cleans_partially_created_bot():
    """A rollback while the new version is still deploying must discover the
    partially-created bot from ext.binding.online and retire it (P2)."""
    facade = _FakeFacade(
        state=_active_state(
            state="releasing",
            traffic_percent=0,
            new_binding_id=None,
            new_bot_uuid=None,
        )
    )
    facade.record.ext["binding"] = {"online": 77}
    result = facade.rollback_lossless_release(1, operator="op")
    state = facade.record.ext[LOSSLESS_RELEASE_KEY]
    assert state["state"] == STATE_ROLLED_BACK
    assert state["new_binding_id"] == 77
    assert state["new_bot_uuid"] == "new-uuid"
    assert facade._build_service.retired == ["new-uuid"]
    assert facade.released == [(77, 901)]
    assert result["cleanup_error"] is None


def test_finalize_requires_full_traffic_then_retires_old_version():
    facade = _FakeFacade(state=_active_state(traffic_percent=50))
    with pytest.raises(PublishFlowServiceError):
        facade.finalize_lossless_release(1, operator="op")

    facade = _FakeFacade(state=_active_state(state=STATE_SWITCHED, traffic_percent=100))
    result = facade.finalize_lossless_release(1, operator="op")
    assert facade._build_service.retired == ["old-uuid"]
    assert facade.released == [(11, 901)]
    assert result["state"] == STATE_RETIRED


def test_mark_lossless_ready_records_new_binding_at_zero_traffic():
    facade = _FakeFacade(state=_active_state())
    ext = {
        LOSSLESS_RELEASE_KEY: _active_state(
            state="releasing", new_binding_id=None, new_bot_uuid=None
        ),
        "binding": {"online": 77},
    }
    facade.mark_lossless_ready(ext, 1)
    state = ext[LOSSLESS_RELEASE_KEY]
    assert state["state"] == STATE_READY
    assert state["new_binding_id"] == 77
    assert state["new_bot_uuid"] == "new-uuid"
    assert state["traffic_percent"] == 0


def test_mark_lossless_ready_without_previous_binding_is_not_applicable():
    facade = _FakeFacade(state=_active_state())
    ext = {
        LOSSLESS_RELEASE_KEY: _active_state(
            state="releasing", old_binding_id=None, new_binding_id=None
        ),
        "binding": {"online": 77},
    }
    facade.mark_lossless_ready(ext, 1)
    assert ext[LOSSLESS_RELEASE_KEY]["state"] == "not_applicable"


def test_mark_lossless_ready_after_rollback_cleans_new_version():
    """The deploy tail can land after a rollback; record + retire the new side
    instead of leaving it orphaned and never resurrecting the canary (P2)."""
    rolled_back = _active_state(
        state=STATE_ROLLED_BACK,
        traffic_percent=0,
        new_binding_id=None,
        new_bot_uuid=None,
        rolled_back_by="op",
    )
    facade = _FakeFacade(state=rolled_back)
    ext = {LOSSLESS_RELEASE_KEY: rolled_back, "binding": {"online": 77}}
    facade.mark_lossless_ready(ext, 1)
    assert rolled_back["state"] == STATE_ROLLED_BACK
    assert rolled_back["traffic_percent"] == 0
    assert rolled_back["new_binding_id"] == 77
    assert rolled_back["new_bot_uuid"] == "new-uuid"
    assert facade._build_service.retired == ["new-uuid"]
    assert facade.released == [(77, 901)]


def test_execute_lossless_release_creates_new_version_with_device_count():
    facade = _FakeFacade(state=_active_state())
    facade._provider_behaviors = _FakeProviderBehaviors()
    facade._resolve_lossless_device_count = lambda record: 3
    facade._release_runner = _FakeReleaseRunner()
    facade.device_provider = lambda bot: "baas"
    record = SimpleNamespace(
        id=1,
        ext={
            LOSSLESS_RELEASE_KEY: {
                "enabled": True,
                "stages": [10, 50, 100],
            }
        },
        source_bot_id="bot",
        source_bot_pk=1,
        version=2,
        last_pub_id=1,
    )
    facade.record = record

    result = asyncio.run(
        facade._execute_lossless_release(
            publish_record=record,
            operator="op",
            migration_path="/tmp/artifact",
            bot={"bot_id": "bot"},
            old_bot_uuid="old-uuid",
            old_binding_id=11,
        )
    )
    assert result == "released"
    state = record.ext[LOSSLESS_RELEASE_KEY]
    assert state["state"] == "releasing"
    assert state["old_binding_id"] == 11
    assert state["device_count"] == 3
    assert facade._release_runner.calls[0]["kwargs"]["device_count"] == 3


def test_execute_lossless_release_reclaims_failed_attempt_bot():
    """A retry after a failed deploy retires the previous attempt's partially
    created new bot before creating another, so it is not orphaned (P2)."""
    facade = _FakeFacade(state=_active_state())
    facade._provider_behaviors = _FakeProviderBehaviors()
    facade._resolve_lossless_device_count = lambda record: 1
    facade._release_runner = _FakeReleaseRunner()
    facade.device_provider = lambda bot: "baas"
    record = SimpleNamespace(
        id=1,
        ext={
            LOSSLESS_RELEASE_KEY: {"enabled": True, "stages": [10, 50, 100]},
            "binding": {"online": 77},
        },
        source_bot_id="bot",
        source_bot_pk=1,
        version=2,
        last_pub_id=1,
    )

    asyncio.run(
        facade._execute_lossless_release(
            publish_record=record,
            operator="op",
            migration_path="/tmp/artifact",
            bot={"bot_id": "bot"},
            old_bot_uuid="old-uuid",
            old_binding_id=11,
        )
    )
    assert facade._build_service.retired == ["new-uuid"]
    assert facade.released == [(77, 901)]


def test_execute_lossless_release_rejects_non_scaling_provider():
    facade = _FakeFacade(state=_active_state())
    facade._provider_behaviors = _FakeProviderBehaviors(supports_scale=False)
    facade.device_provider = lambda bot: "teclaw"
    record = SimpleNamespace(id=1, ext={}, source_bot_id="bot", source_bot_pk=1)
    with pytest.raises(PublishFlowServiceError):
        asyncio.run(
            facade._execute_lossless_release(
                publish_record=record,
                operator="op",
                migration_path="/tmp/artifact",
                bot={"bot_id": "bot"},
                old_bot_uuid="old-uuid",
                old_binding_id=11,
            )
        )


class _FakePublishRepo:
    def __init__(self, record) -> None:
        self.record = record

    def get_latest_success_by_source_bot_id(self, bot_id: str, env: str):
        return self.record


def test_device_connection_resolver_uses_canary_state():
    record = SimpleNamespace(
        id=42,
        ext={
            "binding": {"online": 22},
            LOSSLESS_RELEASE_KEY: _active_state(traffic_percent=50),
        },
    )
    service = object.__new__(DeviceInstanceService)
    service._publish_repo = _FakePublishRepo(record)

    # Each caller is stable, and administrative reads keep the primary binding.
    first = service._resolve_binding_id_by_bot_id("bot-1", traffic_key="u1")
    assert first in (11, 22)
    assert service._resolve_binding_id_by_bot_id("bot-1", traffic_key="u1") == first
    assert service._resolve_binding_id_by_bot_id("bot-1") == 22


def test_device_connection_resolver_pins_session_affinity():
    state = _active_state(state=STATE_SWITCHING, traffic_percent=50)
    record = SimpleNamespace(
        id=42,
        ext={"binding": {"online": 22}, LOSSLESS_RELEASE_KEY: state},
    )
    repo = _CasPublishRepo(record)
    service = object.__new__(DeviceInstanceService)
    service._publish_repo = repo

    first = service._resolve_binding_id_by_bot_id("bot-1", traffic_key="session-1")
    assert record.ext[LOSSLESS_RELEASE_KEY]["session_affinity"]["session-1"] in (
        TRAFFIC_SIDE_OLD,
        TRAFFIC_SIDE_NEW,
    )
    # The next stage must keep this session on the version it first connected to.
    record.ext[LOSSLESS_RELEASE_KEY]["traffic_percent"] = 90
    assert service._resolve_binding_id_by_bot_id("bot-1", traffic_key="session-1") == first


def test_stage_resolution_routes_online_through_lossless_state():
    from agentclaw.community.core.devices.models import DeviceBindingStatus
    from agentclaw.community.core.engine_runtime.stage import (
        resolve_stage_bind_id,
    )

    state = _active_state(state=STATE_SWITCHING, traffic_percent=0)
    record = SimpleNamespace(
        id=7,
        status=PublishStatus.SUCCESS.value,
        ext={"binding": {"online": 22}, LOSSLESS_RELEASE_KEY: state},
    )

    class _PubRepo:
        def list_by_source_bot(self, source_bot_pk, env):
            return [record]

        def get_by_id(self, publish_id):
            return record if publish_id == record.id else None

        def compare_and_set_ext(self, *, publish_id, expected_ext, ext):
            if publish_id != record.id or record.ext != expected_ext:
                return None
            record.ext = ext
            return record

    class _BindingRepo:
        def get_by_id(self, binding_id):
            return SimpleNamespace(status=DeviceBindingStatus.ACTIVE)

    assert (
        resolve_stage_bind_id(
            _PubRepo(),
            _BindingRepo(),
            bot_pk=100,
            bot_id="bot-1",
            stage="online",
            env="test",
            traffic_key="session-1",
        )
        == 11
    )


def test_get_lossless_release_reports_state_and_health():
    facade = _FakeFacade(state=_active_state())
    result = facade.get_lossless_release(1)
    assert result["publish_id"] == 1
    assert result["state"] == STATE_READY
    assert result["health"] == {"healthy": True}


def test_advance_accepts_explicit_target_and_rejects_backwards():
    facade = _FakeFacade(state=_active_state(traffic_percent=10))
    result = facade.advance_lossless_release(1, operator="op", target_percent=80)
    assert result["traffic_percent"] == 80
    with pytest.raises(PublishFlowServiceError):
        facade.advance_lossless_release(1, operator="op", target_percent=50)


def test_advance_rejects_skipping_first_canary_stage():
    """An explicit target cannot jump 0% -> 100% and bypass every observation
    stage; the first shift must land on the first configured stage."""
    facade = _FakeFacade(state=_active_state(traffic_percent=0))
    with pytest.raises(PublishFlowServiceError):
        facade.advance_lossless_release(1, operator="op", target_percent=100)
    assert facade.record.ext[LOSSLESS_RELEASE_KEY]["traffic_percent"] == 0


def test_advance_does_not_resurrect_canary_after_concurrent_rollback():
    """If a rollback wins between the read and the ext write, the stale advance
    must abort instead of flipping the record back to switching."""
    facade = _FakeFacade(state=_active_state(traffic_percent=10))
    original = facade._mutate_and_update_ext

    def _rollback_then_mutate(publish_id, mutator):
        # Simulate the rollback landing after advance() loaded its snapshot but
        # before its write reaches mutate_publish_ext.
        facade.record.ext[LOSSLESS_RELEASE_KEY]["state"] = STATE_ROLLED_BACK
        facade.record.ext[LOSSLESS_RELEASE_KEY]["traffic_percent"] = 0
        return original(publish_id, mutator)

    facade._mutate_and_update_ext = _rollback_then_mutate
    with pytest.raises(PublishFlowServiceError):
        facade.advance_lossless_release(1, operator="op")
    state = facade.record.ext[LOSSLESS_RELEASE_KEY]
    assert state["state"] == STATE_ROLLED_BACK
    assert state["traffic_percent"] == 0


def test_finalize_is_idempotent_after_retirement():
    facade = _FakeFacade(state=_active_state(state=STATE_RETIRED, traffic_percent=100))
    result = facade.finalize_lossless_release(1, operator="op")
    assert result["state"] == STATE_RETIRED
    assert facade._build_service.retired == []


def test_rollback_rejects_after_retirement():
    facade = _FakeFacade(state=_active_state(state=STATE_RETIRED, traffic_percent=100))
    with pytest.raises(PublishFlowServiceError):
        facade.rollback_lossless_release(1, operator="op")


class _SuccessorPublishService(_FakePublishService):
    def __init__(self, successor) -> None:
        super().__init__()
        self.successor = successor

    def get_successor_publish(self, publish_id):
        return self.successor


def test_control_refused_when_record_is_upgraded():
    """A superseded predecessor must not be advanced/rolled back/finalized: its
    live side may be the successor's old target."""
    facade = _FakeFacade(
        state=_active_state(state=STATE_SWITCHED, traffic_percent=100)
    )
    facade.record.status = PublishStatus.UPGRADED
    with pytest.raises(PublishFlowServiceError):
        facade.advance_lossless_release(1, operator="op")
    with pytest.raises(PublishFlowServiceError):
        facade.rollback_lossless_release(1, operator="op")
    with pytest.raises(PublishFlowServiceError):
        facade.finalize_lossless_release(1, operator="op")
    state = facade.record.ext[LOSSLESS_RELEASE_KEY]
    assert state["state"] == STATE_SWITCHED
    assert facade._build_service.retired == []


def test_control_refused_when_successor_draft_exists():
    facade = _FakeFacade(state=_active_state(traffic_percent=10))
    facade._publish_service = _SuccessorPublishService(SimpleNamespace(id=2))
    with pytest.raises(PublishFlowServiceError):
        facade.rollback_lossless_release(1, operator="op")
    assert facade._build_service.retired == []


def test_finalize_does_not_destroy_old_side_after_concurrent_rollback():
    """The terminal CAS must win before the old side is destroyed, so a
    concurrent rollback cannot also destroy the other side."""
    facade = _FakeFacade(
        state=_active_state(state=STATE_SWITCHED, traffic_percent=100)
    )
    original = facade._mutate_and_update_ext

    def _rollback_then_mutate(publish_id, mutator):
        facade.record.ext[LOSSLESS_RELEASE_KEY]["state"] = STATE_ROLLED_BACK
        facade.record.ext[LOSSLESS_RELEASE_KEY]["traffic_percent"] = 0
        return original(publish_id, mutator)

    facade._mutate_and_update_ext = _rollback_then_mutate
    with pytest.raises(PublishFlowServiceError):
        facade.finalize_lossless_release(1, operator="op")
    assert facade.record.ext[LOSSLESS_RELEASE_KEY]["state"] == STATE_ROLLED_BACK
    assert facade._build_service.retired == []


def test_rollback_does_not_overwrite_concurrent_retirement():
    facade = _FakeFacade(state=_active_state(traffic_percent=50))
    original = facade._mutate_and_update_ext

    def _retire_then_mutate(publish_id, mutator):
        facade.record.ext[LOSSLESS_RELEASE_KEY]["state"] = STATE_RETIRED
        facade.record.ext[LOSSLESS_RELEASE_KEY]["traffic_percent"] = 100
        return original(publish_id, mutator)

    facade._mutate_and_update_ext = _retire_then_mutate
    with pytest.raises(PublishFlowServiceError):
        facade.rollback_lossless_release(1, operator="op")
    assert facade.record.ext[LOSSLESS_RELEASE_KEY]["state"] == STATE_RETIRED
    assert facade._build_service.retired == []


class _HealthFacade(LosslessReleaseMixin):
    def __init__(self, detail: dict) -> None:
        self._baas_service = SimpleNamespace(get_bot=lambda *a, **kw: detail)
        self._bot_service = SimpleNamespace(
            get_bot_by_address=lambda **kw: {"active_engine": "openclaw"}
        )

    def _get_owner_id(self, publish_record):
        return "owner"


def test_health_snapshot_maps_baas_fields():
    record = SimpleNamespace(source_bot_id="bot", source_bot_pk=1)
    healthy = _HealthFacade(
        {
            "devices": [
                {"status": "RUNNING", "health": "true"},
                {"status": "RUNNING", "health": "true"},
            ]
        }
    )
    result = healthy._lossless_health_snapshot(
        record, {"new_bot_uuid": "u1", "device_count": 2}
    )
    assert result["healthy"] is True
    assert result["health_statuses"] == ["ACTIVE", "ACTIVE"]

    abnormal = _HealthFacade(
        {
            "devices": [
                {"status": "RUNNING", "health": "true"},
                {"status": "RUNNING", "health": "false"},
            ]
        }
    )
    result = abnormal._lossless_health_snapshot(
        record, {"new_bot_uuid": "u1", "device_count": 2}
    )
    assert result["healthy"] is False

    pending = _HealthFacade({"devices": [{"status": "UPDATING", "health": "true"}]})
    result = pending._lossless_health_snapshot(
        record, {"new_bot_uuid": "u1", "device_count": 1}
    )
    assert result["healthy"] is False


class _PhaseFacade(ReleasePhaseMixin):
    _employee_publication_provider = None
    _bot_service = SimpleNamespace(get_bot_by_address=lambda **kw: {"bot_id": "bot"})

    def __init__(self) -> None:
        self.called: dict | None = None
        self.updated: dict | None = None
        self.old_target = ("old-uuid", 11)

    def _get_owner_id(self, publish_record):
        return "owner"

    def _should_use_lossless_release(self, publish_record):
        return True

    def _resolve_lossless_old_target(self, publish_record):
        return self.old_target

    async def _execute_lossless_release(self, **kwargs):
        self.called = kwargs
        return "ok"

    def _get_latest_ext(self, publish_id):
        return {}

    def _clear_retry_flag(self, ext):
        return None

    def _update_publish_status(self, **kwargs):
        self.updated = kwargs


def test_release_phase_dispatches_lossless_before_inplace_upgrade():
    facade = _PhaseFacade()
    record = SimpleNamespace(
        id=1,
        source_bot_id="bot",
        source_bot_pk=1,
        ext={"migration_path": "/tmp/artifact"},
    )
    result = asyncio.run(facade.execute_release_phase(record, "op"))
    assert result == "ok"
    assert facade.called is not None
    assert facade.called["old_bot_uuid"] == "old-uuid"
    assert facade.called["old_binding_id"] == 11


def test_release_phase_refuses_lossless_without_live_previous_version():
    facade = _PhaseFacade()
    facade.old_target = (None, None)
    record = SimpleNamespace(
        id=1,
        source_bot_id="bot",
        source_bot_pk=1,
        ext={"migration_path": "/tmp/artifact"},
    )
    result = asyncio.run(facade.execute_release_phase(record, "op"))
    assert result.status == PublishStatus.FAILED
    assert "lossless release requires a resolvable previous live version" in (
        result.message
    )
    assert facade.called is None
