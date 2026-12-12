from fastapi import APIRouter
from .router import router as discovery_router
from .create import router as creation_router
from .config_manifest_export import router as export_router

router = APIRouter()
router.include_router(discovery_router)
router.include_router(creation_router)
router.include_router(export_router)

__all__ = ["router"]