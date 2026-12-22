from __future__ import annotations

from fastapi import APIRouter

from secbaas.community.adapters.web.routers.a2a import build_a2a_router


class _FakeA2aGatewayPlugin:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def build_router(
        self,
        *,
        run_dispatcher: object,
        task_engine: object,
        public_base_url: str,
    ) -> APIRouter:
        self.calls.append(
            {
                "run_dispatcher": run_dispatcher,
                "task_manager": task_engine,
                "public_base_url": public_base_url,
            }
        )
        return APIRouter(prefix="/a2a")


def test_build_a2a_router_delegates_to_selected_plugin() -> None:
    plugin = _FakeA2aGatewayPlugin()
    run_dispatcher = object()
    task_engine = object()

    router = build_a2a_router(
        plugin=plugin,
        run_dispatcher=run_dispatcher,
        task_engine=task_engine,
        public_base_url="http://localhost:8888",
    )

    assert router.prefix == "/a2a"
    assert plugin.calls == [
        {
            "run_dispatcher": run_dispatcher,
            "task_manager": task_engine,
            "public_base_url": "http://localhost:8888",
        }
    ]
