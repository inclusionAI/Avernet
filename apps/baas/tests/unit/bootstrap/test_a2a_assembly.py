from __future__ import annotations

import pytest

from secbaas.community.adapters.web.route_registrar import RouteRegistrar
from secbaas.community.adapters.web.routers.a2a import A2aGatewayRouteRegistrar
from secbaas.community.bootstrap import ApplicationContainer, set_container
from secbaas.community.core.service.a2a import (
    A2aRunDispatcher,
    A2aTaskEngine,
)
from secbaas.community.core.service.a2a._request_executor_router import (
    RequestExecutorRouter,
)
from secbaas.community.plugins.a2a import StubA2aGatewayPlugin
from tests.utils import load_web_port

_MINIMAL_PLUGINS = {
    "a2a": "stub",
    "auth": "stub",
    "secret": "stub",
    "cache": "stub",
    "bot_service": "stub",
    "engine_adapter": "stub",
    "file_transfer": "stub",
    "database": "sqlite",
    "eval_env": "stub",
    "sandbox": {
        "arca": "stub",
        "desktop": "stub",
        "k8s": "stub",
        "docker": "stub",
        "poolab": "stub",
    },
    "bot": {"teclaw": "stub"},
    "changeflow": "stub",
}


@pytest.fixture(autouse=True)
def _isolated_container_state():
    import secbaas.community.bootstrap as bootstrap

    original = bootstrap._container
    bootstrap._container = None
    yield
    bootstrap._container = original


def _container() -> ApplicationContainer:
    container = ApplicationContainer()
    container.config.from_dict(
        {
            "web_port": load_web_port(),
            "plugins": _MINIMAL_PLUGINS,
            "database": {
                "database_url": "sqlite:///:memory:",
                "create_schema": True,
                "seed_data": True,
            },
            "renewal_scheduler": {"engine": "legacy"},
            "bot_service": {
                "proxy_base_url": "https://proxy.example.com",
                "proxy_ws_base_url": "wss://proxy.example.com",
                "adapter_port": 20003,
                "ws_path": "/api/openclaw/ws",
                "connect_timeout": 1,
                "request_timeout": 1,
            },
            "bot_health_checker": {
                "health_check": {"timeout_seconds": 10, "max_concurrent": 10},
                "ttl": {
                    "extend_when_remaining_hours": 16,
                    "target_ttl_hours": 24,
                },
            },
        }
    )
    set_container(container)
    return container


def test_a2a_transport_plugin_is_selected_by_stub() -> None:
    container = _container()
    plugin = container.plugins().a2a_gateway_plugin()
    assert isinstance(plugin, StubA2aGatewayPlugin)


def test_a2a_core_service_providers_materialize() -> None:
    container = _container()
    services = container.services()
    route_registrars = list(container.route_registrars())

    assert isinstance(services.a2a_run_dispatcher(), A2aRunDispatcher)
    assert isinstance(services.a2a_task_engine(), A2aTaskEngine)
    assert isinstance(services.request_executor_router(), RequestExecutorRouter)
    assert len(route_registrars) == 1
    assert isinstance(route_registrars[0], A2aGatewayRouteRegistrar)
    assert isinstance(route_registrars[0], RouteRegistrar)
