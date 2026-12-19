"""Composition of platform operator routes."""

from fastapi import APIRouter

from agentclaw.community.adapters.http.ops.default_skill_allowlist_router import (
    router as default_skill_allowlist,
)
from agentclaw.community.adapters.http.skills_pool import router as skills_pool


router = APIRouter()
router.include_router(skills_pool)
router.include_router(default_skill_allowlist)
