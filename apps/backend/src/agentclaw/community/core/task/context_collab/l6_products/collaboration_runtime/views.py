"""DSL transport projections behind the unified Product rollout domain objects."""

from dataclasses import dataclass


@dataclass(frozen=True)
class CollaborationStageDetails:
    stage_rollout_id: int
    sessions: list[dict]
    schema: str = "context-collab/stage-details@2"
    execution_engine: str = "collaboration_dsl_v1"
