"""Task feature switches and execution configuration items."""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Protocol, runtime_checkable

from injector import inject

from agentclaw.community.log import get_logger
from agentclaw.community.utils.env_utils import get_current_env

logger = get_logger()

CATEGORY = "task"
SEARCH_SKILL = "search_skill"
SKILL_REPORT = "skill_report_enabled"
RELAY_EXECUTION = "relay_execution"
SEARCH_SKILL_KEY = "search_skill_enabled"
SKILL_REPORT_KEY = "skill_report_enabled"
RELAY_EXECUTION_KEY = "relay_execution_enabled"
RELAY_GROUP_VIEWER_USER_IDS = "relay_group_viewer_user_ids"
RELAY_GROUP_VIEWER_USER_IDS_KEY = "relay_group_viewer_user_ids"
DEFAULT_RELAY_GROUP_VIEWER_USER_IDS = "146836"
TASK_INTAKE_ROLLOUT_PERCENT = "task_intake_rollout_percent"
TASK_INTAKE_ROLLOUT_PERCENT_KEY = "task_intake_rollout_percent"
DEFAULT_TASK_INTAKE_ROLLOUT_PERCENT = "100"
# TaskHarness 旁路巡检开关(默认关闭);through tasks/settings API (harness_poller).
HARNESS_POLLER = "harness_poller"
HARNESS_POLLER_KEY = "harness_poller_enabled"
_SETTING_KEYS = {
    SEARCH_SKILL: SEARCH_SKILL_KEY,
    SKILL_REPORT: SKILL_REPORT_KEY,
    RELAY_EXECUTION: RELAY_EXECUTION_KEY,
    HARNESS_POLLER: HARNESS_POLLER_KEY,
    RELAY_GROUP_VIEWER_USER_IDS: RELAY_GROUP_VIEWER_USER_IDS_KEY,
    TASK_INTAKE_ROLLOUT_PERCENT: TASK_INTAKE_ROLLOUT_PERCENT_KEY,
}
_VALUE_SETTINGS = {RELAY_GROUP_VIEWER_USER_IDS, TASK_INTAKE_ROLLOUT_PERCENT}
_CACHE_TTL_S = 15.0
_TRUE_LITERALS = ("true", "1", "yes", "on")


@runtime_checkable
class _SystemConfigStore(Protocol):
    def get_config(self, *, category: str, config_key: str, env: str) -> Any: ...

    def set_config(
        self,
        *,
        category: str,
        config_key: str,
        config_value: Any,
        env: str,
        description: str | None = None,
        operator: str | None = None,
    ) -> int: ...


@runtime_checkable
class TaskSettingsServiceProtocol(Protocol):
    """Task switch and configuration service."""

    def is_enabled(self, setting_type: str) -> bool: ...

    def get_enabled(self, *, setting_type: str, env: str) -> bool: ...

    def set_enabled(
        self,
        *,
        setting_type: str,
        enabled: bool,
        env: str,
        operator: str | None = None,
    ) -> bool: ...

    def get_value(self, *, setting_type: str, env: str) -> str: ...

    def set_value(
        self,
        *,
        setting_type: str,
        value: str,
        env: str,
        operator: str | None = None,
    ) -> str: ...


class TaskSettingsService(TaskSettingsServiceProtocol):
    """Runtime task settings service with explicit per-setting defaults."""

    @inject
    def __init__(
        self,
        config: _SystemConfigStore | None = None,
        defaults: dict[str, bool | str] | None = None,
    ) -> None:
        self._config = config
        # skill_report 默认 True(走 skill HTTP 上报链路);关闭后任务统一改走
        # poller 拉取链路(predict：bot POST /callback/report),与 poller 互斥(不并存)。
        self._defaults: dict[str, bool | str] = {
            SEARCH_SKILL: False,
            SKILL_REPORT: True,
            RELAY_EXECUTION: False,
            # TaskHarness 旁路巡检默认开启:常驻兜底(SLA 超时复位/FAILED 重派/PENDING 派发超时重搜推);
            # 事件驱动为主推进,此为旁路兜底。可经 tasks/settings harness_poller 跨副本热改关闭。
            HARNESS_POLLER: True,
            RELAY_GROUP_VIEWER_USER_IDS: DEFAULT_RELAY_GROUP_VIEWER_USER_IDS,
            TASK_INTAKE_ROLLOUT_PERCENT: DEFAULT_TASK_INTAKE_ROLLOUT_PERCENT,
            **(defaults or {}),
        }
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[bool, float]] = {}

    @staticmethod
    def _key(setting_type: str) -> str:
        try:
            return _SETTING_KEYS[setting_type]
        except KeyError:
            raise ValueError(f"unsupported task setting type: {setting_type}") from None

    def _default(self, setting_type: str) -> bool | str:
        if setting_type not in _SETTING_KEYS:
            raise ValueError(f"unsupported task setting type: {setting_type}")
        return self._defaults.get(setting_type, False)

    @staticmethod
    def _normalize_percent(value: Any) -> str:
        if isinstance(value, bool):
            raise ValueError(
                "task setting value must be an integer: "
                "task_intake_rollout_percent"
            )
        raw = str(value).strip()
        try:
            percent = int(raw, 10)
        except ValueError as exc:
            raise ValueError(
                "task setting value must be an integer: "
                "task_intake_rollout_percent"
            ) from exc
        if not 0 <= percent <= 100:
            raise ValueError(
                "task setting value must be between 0 and 100: "
                "task_intake_rollout_percent"
            )
        return str(percent)

    @staticmethod
    def _normalize_user_ids(value: Any) -> str:
        raw = value
        if isinstance(raw, str) and raw.lstrip().startswith("["):
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = raw
            else:
                raw = parsed
        if isinstance(raw, list):
            candidates = [str(item).strip() for item in raw]
        else:
            candidates = [
                item
                for item in re.split(r"[,\s]+", str(raw or "").strip())
            ]
        normalized: list[str] = []
        seen: set[str] = set()
        for candidate in candidates:
            if candidate and candidate not in seen:
                seen.add(candidate)
                normalized.append(candidate)
        return ",".join(normalized)

    @staticmethod
    def _coerce_bool(value: Any, default: bool = False) -> bool:
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in _TRUE_LITERALS

    def _read(self, *, setting_type: str, env: str) -> Any:
        default = self._default(setting_type)
        if self._config is None:
            return default
        try:
            value = self._config.get_config(
                category=CATEGORY,
                config_key=self._key(setting_type),
                env=env,
            )
        except Exception as exc:  # noqa: BLE001 - switch reads fail open
            logger.debug(
                "[task][settings] read failed type=%s env=%s → default=%s: %s",
                setting_type,
                env,
                default,
                exc,
            )
            return default
        return value

    def is_enabled(self, setting_type: str) -> bool:
        self._key(setting_type)
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(setting_type)
            if cached is not None and now - cached[1] <= _CACHE_TTL_S:
                return cached[0]
        env = get_current_env()
        raw = self._read(setting_type=setting_type, env=env)
        value = self._coerce_bool(raw, bool(self._default(setting_type)))
        with self._lock:
            self._cache[setting_type] = (value, now)
        logger.info(
            "[task][settings] read type=%s env=%s enabled=%s source=%s",
            setting_type,
            env,
            value,
            "system_config" if self._config is not None else "default",
        )
        return value

    def get_enabled(self, *, setting_type: str, env: str) -> bool:
        if setting_type in _VALUE_SETTINGS:
            raise ValueError(f"setting type requires value access: {setting_type}")
        raw = self._read(setting_type=setting_type, env=env)
        return self._coerce_bool(raw, bool(self._default(setting_type)))

    def _normalize_value(self, *, setting_type: str, raw: Any) -> str:
        if setting_type == TASK_INTAKE_ROLLOUT_PERCENT:
            return self._normalize_percent(raw)
        return self._normalize_user_ids(raw)

    def get_value(self, *, setting_type: str, env: str) -> str:
        if setting_type not in _VALUE_SETTINGS:
            raise ValueError(f"setting type is not a value setting: {setting_type}")
        raw = self._read(setting_type=setting_type, env=env)
        if raw is None:
            return str(self._default(setting_type))
        return self._normalize_value(setting_type=setting_type, raw=raw)

    def set_value(
        self,
        *,
        setting_type: str,
        value: str,
        env: str,
        operator: str | None = None,
    ) -> str:
        if setting_type not in _VALUE_SETTINGS:
            raise ValueError(f"setting type is not a value setting: {setting_type}")
        normalized = self._normalize_value(setting_type=setting_type, raw=value)
        if not normalized:
            raise ValueError(f"task setting value is empty: {setting_type}")
        if self._config is None:
            logger.warning(
                "[task][settings] store unavailable, ignore set type=%s",
                setting_type,
            )
            return str(self._default(setting_type))
        self._config.set_config(
            category=CATEGORY,
            config_key=self._key(setting_type),
            config_value=normalized,
            env=env,
            description=f"任务配置:{setting_type}",
            operator=operator,
        )
        logger.info(
            "[task][settings] set type=%s value=%s env=%s operator=%s",
            setting_type, normalized, env, operator,
        )
        return normalized

    def set_enabled(
        self,
        *,
        setting_type: str,
        enabled: bool,
        env: str,
        operator: str | None = None,
    ) -> bool:
        key = self._key(setting_type)
        if self._config is None:
            logger.warning("[task][settings] store unavailable, ignore set type=%s", setting_type)
            return self._default(setting_type)
        self._config.set_config(
            category=CATEGORY,
            config_key=key,
            config_value=bool(enabled),
            env=env,
            description=f"任务开关:{setting_type}",
            operator=operator,
        )
        with self._lock:
            self._cache[setting_type] = (bool(enabled), time.monotonic())
        logger.info(
            "[task][settings] set type=%s enabled=%s env=%s operator=%s",
            setting_type,
            enabled,
            env,
            operator,
        )
        return bool(enabled)
