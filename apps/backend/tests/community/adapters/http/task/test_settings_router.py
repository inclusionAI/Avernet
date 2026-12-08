from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector, Module, provider, singleton

from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.adapters.http.task.router import router
from agentclaw.community.core.task.task_dispatch.task_settings import (
    HARNESS_POLLER,
    RELAY_EXECUTION,
    RELAY_GROUP_VIEWER_USER_IDS,
    SEARCH_SKILL,
    SKILL_REPORT,
    TASK_INTAKE_ROLLOUT_PERCENT,
    TaskSettingsServiceProtocol,
)


class _FakeTaskSettingsService:
    """Record task-setting reads and return one configured state."""

    def __init__(self, enabled: bool, value: str = "146836") -> None:
        self.enabled = enabled
        self.value = value
        self.get_calls: list[tuple[str, str]] = []
        self.set_calls: list[tuple[str, str, str]] = []

    def is_enabled(self, setting_type: str) -> bool:
        return self.enabled

    def get_enabled(self, *, setting_type: str, env: str) -> bool:
        self.get_calls.append((setting_type, env))
        return self.enabled

    def get_value(self, *, setting_type: str, env: str) -> str:
        self.get_calls.append((setting_type, env))
        if setting_type == TASK_INTAKE_ROLLOUT_PERCENT:
            return "100"
        return self.value

    def set_enabled(
        self,
        *,
        setting_type: str,
        enabled: bool,
        env: str,
        operator: str | None = None,
    ) -> bool:
        self.set_calls.append((setting_type, str(enabled), operator or ""))
        return enabled

    def set_value(
        self,
        *,
        setting_type: str,
        value: str,
        env: str,
        operator: str | None = None,
    ) -> str:
        self.set_calls.append((setting_type, value, operator or ""))
        self.value = value
        return value


class _TaskSettingsModule(Module):
    def __init__(self, service: _FakeTaskSettingsService) -> None:
        self._service = service

    @singleton
    @provider
    def settings_service(self) -> TaskSettingsServiceProtocol:
        return self._service


def _client(service: _FakeTaskSettingsService) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id="id-1",
        staffId="owner-1",
        operatorName="owner",
    )
    attach_injector(app, Injector([_TaskSettingsModule(service)]))
    return TestClient(app)


@pytest.mark.unit
def test_get_task_settings_lists_all_supported_switches():
    service = _FakeTaskSettingsService(enabled=True)
    response = _client(service).get("/api/v1/collaboration/tasks/settings")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["code"] == 200000
    states = payload["data"]
    by_type = {state["setting_type"]: state for state in states}
    assert set(by_type) == {
        SEARCH_SKILL, SKILL_REPORT, HARNESS_POLLER, RELAY_EXECUTION,
        RELAY_GROUP_VIEWER_USER_IDS, TASK_INTAKE_ROLLOUT_PERCENT,
    }
    assert all(
        state["enabled"] is True
        for state in states
        if state["setting_type"] not in {
            RELAY_GROUP_VIEWER_USER_IDS, TASK_INTAKE_ROLLOUT_PERCENT,
        }
    )
    assert by_type[TASK_INTAKE_ROLLOUT_PERCENT]["value"] == "100"
    assert {state["env"] for state in states} == {
        env for _setting, env in service.get_calls
    }
    assert service.get_calls
    assert service.set_calls == []


@pytest.mark.unit
def test_get_intake_rollout_uses_runtime_endpoint_without_login_user():
    service = _FakeTaskSettingsService(enabled=True)
    test_client = _client(service)
    test_client.app.dependency_overrides[get_current_user] = lambda: (_ for _ in ()).throw(
        AssertionError("intake rollout endpoint must not read login user")
    )

    response = test_client.get("/api/v1/collaboration/tasks/intake-rollout")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["code"] == 200000
    assert set(payload["data"]) == {"percent", "env"}
    assert payload["data"]["percent"] == 100
    assert service.get_calls == [
        (TASK_INTAKE_ROLLOUT_PERCENT, payload["data"]["env"])
    ]
    assert service.set_calls == []


@pytest.mark.unit
def test_intake_rollout_is_read_only():
    service = _FakeTaskSettingsService(enabled=True)
    response = _client(service).post(
        "/api/v1/collaboration/tasks/intake-rollout"
    )

    assert response.status_code == 405, response.text
    assert service.get_calls == []
    assert service.set_calls == []


@pytest.mark.unit
def test_post_task_setting_sets_task_intake_rollout_percent():
    service = _FakeTaskSettingsService(enabled=True)
    response = _client(service).post(
        "/api/v1/collaboration/tasks/settings",
        json={
            "setting_type": TASK_INTAKE_ROLLOUT_PERCENT,
            "value": "50",
        },
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["data"] == {
        "setting_type": TASK_INTAKE_ROLLOUT_PERCENT,
        "value": "50",
        "env": payload["data"]["env"],
    }
    assert service.set_calls == [
        (TASK_INTAKE_ROLLOUT_PERCENT, "50", "id-1")
    ]


@pytest.mark.unit
def test_post_task_setting_sets_relay_group_viewer_ids():
    service = _FakeTaskSettingsService(enabled=True)
    response = _client(service).post(
        "/api/v1/collaboration/tasks/settings",
        json={
            "setting_type": RELAY_GROUP_VIEWER_USER_IDS,
            "value": "146836,10001",
        },
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["data"] == {
        "setting_type": RELAY_GROUP_VIEWER_USER_IDS,
        "value": "146836,10001",
        "env": payload["data"]["env"],
    }
    assert service.set_calls == [
        (RELAY_GROUP_VIEWER_USER_IDS, "146836,10001", "id-1")
    ]


@pytest.mark.unit
def test_post_task_setting_updates_switch():
    service = _FakeTaskSettingsService(enabled=False)
    response = _client(service).post(
        "/api/v1/collaboration/tasks/settings",
        json={"setting_type": RELAY_EXECUTION, "enabled": True},
    )

    assert response.status_code == 200, response.text
    response_data = response.json()["data"]
    assert response_data == {
        "setting_type": RELAY_EXECUTION,
        "enabled": True,
        "env": response_data["env"],
    }
    assert service.set_calls == [(RELAY_EXECUTION, "True", "id-1")]
