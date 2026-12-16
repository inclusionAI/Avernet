from __future__ import annotations

from typing import Protocol, runtime_checkable

from fastapi import FastAPI


@runtime_checkable
class RouteRegistrar(Protocol):
    """Mount a set of routes onto a FastAPI application."""

    async def register_route(self, app: FastAPI) -> None: ...
