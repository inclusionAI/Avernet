"""A2A gateway transport adapter — plugin boundary only."""

from ._router import build_a2a_router
from .route_registrar import A2aGatewayRouteRegistrar

__all__ = [
    "A2aGatewayRouteRegistrar",
    "build_a2a_router",
]
