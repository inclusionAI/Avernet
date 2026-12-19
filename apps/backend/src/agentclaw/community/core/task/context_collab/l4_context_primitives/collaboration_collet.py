"""Opt-in product result branch; never inserts new statuses into legacy enums."""

from dataclasses import dataclass


@dataclass(frozen=True)
class CollaborationCollet:
    id: int
    content: str
    status: str
    product_profile_id: int | None
    schema: str = "context-collab/collet@2"
    execution_engine: str = "collaboration_dsl_v1"
