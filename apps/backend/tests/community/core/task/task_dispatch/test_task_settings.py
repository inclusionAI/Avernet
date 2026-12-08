"""Task feature switch contract tests."""

from __future__ import annotations

from agentclaw.community.core.task.task_dispatch.task_settings import (
    DEFAULT_RELAY_GROUP_VIEWER_USER_IDS,
    HARNESS_POLLER,
    HARNESS_POLLER_KEY,
    RELAY_GROUP_VIEWER_USER_IDS,
    RELAY_GROUP_VIEWER_USER_IDS_KEY,
    TASK_INTAKE_ROLLOUT_PERCENT,
    TASK_INTAKE_ROLLOUT_PERCENT_KEY,
    TaskSettingsService,
)


class _FakeStore:
    """最小系统配置 KV fake:签名对齐 SystemConfigService.set_config(operator=)。"""

    def __init__(self, value=None, exc=None) -> None:
        self._value = value
        self._exc = exc
        self.set_calls: list[dict] = []

    def get_config(self, *, category, config_key, env):
        if self._exc is not None:
            raise self._exc
        return self._value

    def set_config(
        self,
        *,
        category,
        config_key,
        config_value,
        env,
        description=None,
        operator=None,
    ) -> int:
        self.set_calls.append(
            {
                "category": category,
                "config_key": config_key,
                "config_value": config_value,
                "env": env,
                "description": description,
                "operator": operator,
            }
        )
        self._value = config_value
        return 1


def test_harness_poller_defaults_on_and_writable():
    """harness_poller 开关默认开启,且经 TaskSettingsService.set_enabled 写穿后 is_enabled 立即反映。

    锁定:tasks/settings 接口可直接开启/关闭 harness 旁路巡检,默认 True(常驻兜底)。
    """
    store = _FakeStore()
    svc = TaskSettingsService(config=store)

    # 默认开启(store 无值 → 返回 default=True)
    assert svc.get_enabled(setting_type=HARNESS_POLLER, env="pre") is True
    assert svc.is_enabled(HARNESS_POLLER) is True

    # 写穿:harness_poller_enabled KV 落库,is_enabled 立即 True(无需等 KV 读)
    assert svc.set_enabled(setting_type=HARNESS_POLLER, enabled=True, env="pre", operator="146836") is True
    assert len(store.set_calls) == 1
    call = store.set_calls[0]
    assert call["config_key"] == HARNESS_POLLER_KEY
    assert call["config_value"] is True
    assert call["operator"] == "146836"
    assert svc.is_enabled(HARNESS_POLLER) is True

    # 关闭回写:set_enabled 返回新状态(False),is_enabled 立即反映
    assert svc.set_enabled(setting_type=HARNESS_POLLER, enabled=False, env="pre", operator="146836") is False
    assert svc.is_enabled(HARNESS_POLLER) is False


def test_harness_poller_unsupported_type_rejected():
    """未知 setting_type 抛 ValueError(防止误传开关名静默 fail-open)。"""
    svc = TaskSettingsService(config=None)
    raised = False
    try:
        svc.get_enabled(setting_type="not_a_real_setting", env="pre")
    except ValueError:
        raised = True
    assert raised is True


def test_claim_join_filter_setting_is_retired():
    """The retired claim-join filter must not surface through task settings again."""
    from agentclaw.community.adapters.http.task.schemas import TaskSettingType

    assert "claim_join_filter" not in TaskSettingType.__args__
    svc = TaskSettingsService(config=None)
    try:
        svc.get_enabled(setting_type="claim_join_filter", env="pre")
    except ValueError:
        pass
    else:
        raise AssertionError("claim_join_filter must not be a supported task setting")


def test_relay_group_viewer_user_ids_default_when_missing():
    svc_no_store = TaskSettingsService(config=None)
    store_no_value = _FakeStore()
    svc_no_value = TaskSettingsService(config=store_no_value)
    read_failed = TaskSettingsService(config=_FakeStore(exc=RuntimeError("store down")))

    expected = DEFAULT_RELAY_GROUP_VIEWER_USER_IDS
    assert svc_no_store.get_value(
        setting_type=RELAY_GROUP_VIEWER_USER_IDS, env="pre"
    ) == expected
    assert svc_no_value.get_value(
        setting_type=RELAY_GROUP_VIEWER_USER_IDS, env="pre"
    ) == expected
    assert read_failed.get_value(
        setting_type=RELAY_GROUP_VIEWER_USER_IDS, env="pre"
    ) == expected


def test_relay_group_viewer_user_ids_normalizes_configured_value():
    store = _FakeStore(value="10001, 10002,,10001")
    svc = TaskSettingsService(config=store)

    value = svc.get_value(setting_type=RELAY_GROUP_VIEWER_USER_IDS, env="pre")

    assert value == "10001,10002"
    assert svc.set_value(
        setting_type=RELAY_GROUP_VIEWER_USER_IDS,
        value='["10003","10004"]',
        env="pre",
        operator="146836",
    ) == "10003,10004"
    assert store.set_calls[-1] == {
        "category": "task",
        "config_key": RELAY_GROUP_VIEWER_USER_IDS_KEY,
        "config_value": "10003,10004",
        "env": "pre",
        "description": "任务配置:relay_group_viewer_user_ids",
        "operator": "146836",
    }



def test_task_intake_rollout_percent_defaults_to_full_open():
    svc_no_store = TaskSettingsService(config=None)
    store_no_value = _FakeStore()
    svc_no_value = TaskSettingsService(config=store_no_value)
    read_failed = TaskSettingsService(config=_FakeStore(exc=RuntimeError("store down")))

    expected = "100"
    assert (
        svc_no_store.get_value(setting_type=TASK_INTAKE_ROLLOUT_PERCENT, env="pre")
        == expected
    )
    assert (
        svc_no_value.get_value(setting_type=TASK_INTAKE_ROLLOUT_PERCENT, env="pre")
        == expected
    )
    assert (
        read_failed.get_value(setting_type=TASK_INTAKE_ROLLOUT_PERCENT, env="pre")
        == expected
    )


def test_task_intake_rollout_percent_normalizes_boundary_values():
    store = _FakeStore(value="50")
    svc = TaskSettingsService(config=store)

    assert svc.get_value(setting_type=TASK_INTAKE_ROLLOUT_PERCENT, env="pre") == "50"
    assert svc.set_value(
        setting_type=TASK_INTAKE_ROLLOUT_PERCENT,
        value="0",
        env="pre",
        operator="146836",
    ) == "0"
    assert svc.set_value(
        setting_type=TASK_INTAKE_ROLLOUT_PERCENT,
        value="100",
        env="pre",
        operator="146836",
    ) == "100"
    assert store.set_calls[-1]["config_key"] == TASK_INTAKE_ROLLOUT_PERCENT_KEY


def test_task_intake_rollout_percent_rejects_invalid_values():
    svc = TaskSettingsService(config=_FakeStore())
    for invalid in ("", "  ", "-1", "101", "abc", "10.0"):
        try:
            svc.set_value(
                setting_type=TASK_INTAKE_ROLLOUT_PERCENT,
                value=invalid,
                env="pre",
                operator="146836",
            )
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid percent accepted: {invalid!r}")


def test_relay_group_viewer_user_ids_rejects_incorrect_access_and_blank_value():
    svc = TaskSettingsService(config=_FakeStore())
    try:
        svc.get_enabled(setting_type=RELAY_GROUP_VIEWER_USER_IDS, env="pre")
    except ValueError:
        pass
    else:
        raise AssertionError("value settings must not use get_enabled")
    try:
        svc.set_value(
            setting_type=RELAY_GROUP_VIEWER_USER_IDS, value=" , ", env="pre"
        )
    except ValueError:
        pass
    else:
        raise AssertionError("blank viewer list must be rejected")
