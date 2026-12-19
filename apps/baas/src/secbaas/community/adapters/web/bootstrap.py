from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol, runtime_checkable

from fastapi import FastAPI

from secbaas.community.api.web import RouteRegistrar
from secbaas.community.logger import get_logger

logger = get_logger("bootstrap")


@runtime_checkable
class RouteRegistrarContainer(Protocol):
    """Application container contract for mounted route registrars."""

    def route_registrars(self) -> Iterable[RouteRegistrar]: ...


async def initialize_web_routes(
    container: RouteRegistrarContainer,
    app: FastAPI,
) -> None:
    """Mount every configured route without exposing container plumbing."""
    logger.info("Registering web routes")
    registrars = list(container.route_registrars())
    for registrar in registrars:
        await registrar.register_route(app)
        logger.info("%s registered", type(registrar).__name__)
