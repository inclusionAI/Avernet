"""Bot-scoped public channel management."""

from fastapi import APIRouter
from .router import router as plugin_router
from .bcn_router import router as bcn_router

router = APIRouter()
# Literal BCN path must precede the numeric /{channel_id} route.
router.include_router(bcn_router)
router.include_router(plugin_router)

__all__ = ["router"]
