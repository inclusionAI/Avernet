from __future__ import annotations

from typing import cast

from fastapi import APIRouter

from secbaas.community.spi.a2a import (
    A2aGatewayPlugin,
    A2aRunDispatcher,
    A2aTaskManager,
)


def build_a2a_router(
    *,
    plugin: A2aGatewayPlugin,
    run_dispatcher: A2aRunDispatcher,
    task_engine: A2aTaskManager,
    public_base_url: str,
) -> APIRouter:
    """Delegate route ownership to the selected A2A transport plugin."""
    return cast(
        APIRouter,
        plugin.build_router(
            run_dispatcher=run_dispatcher,
            task_engine=task_engine,
            public_base_url=public_base_url,
        ),
    )
