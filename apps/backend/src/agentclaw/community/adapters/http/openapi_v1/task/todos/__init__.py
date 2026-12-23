"""Public Todo workbench HTTP contract."""

from fastapi import APIRouter

from .router import router as _todo_router
from .user_action_event_router import router as _todo_user_action_router

router = APIRouter()
router.include_router(_todo_user_action_router)
router.include_router(_todo_router)

__all__ = ["router"]
