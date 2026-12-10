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
    build_lossless_state,
    normalize_stages,
    select_routed_binding,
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


def test_finalize_is_idempotent_after_retirement():
    facade = _FakeFacade(state=_active_state(state=STATE_RETIRED, traffic_percent=100))
    result = facade.finalize_lossless_release(1, operator="op")
    assert result["state"] == STATE_RETIRED
    assert facade._build_service.retired == []


def test_rollback_rejects_after_retirement():
    facade = _FakeFacade(state=_active_state(state=STATE_RETIRED, traffic_percent=100))
    with pytest.raises(PublishFlowServiceError):
        facade.rollback_lossless_release(1, operator="op")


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

    def _get_owner_id(self, publish_record):
        return "owner"

    def _should_use_lossless_release(self, publish_record):
        return True

    def _resolve_online_reuse_target(self, publish_record):
        return ("old-uuid", 11)

    async def _execute_lossless_release(self, **kwargs):
        self.called = kwargs
        return "ok"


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
