"""Versioned DSL projections carried by the existing product result envelopes."""

from dataclasses import dataclass
import json


@dataclass(frozen=True)
class CollaborationRollout:
    data: str

    def to_dict(self):
        return json.loads(self.data)


@dataclass(frozen=True)
class CollaborationStageDetails:
    stage_rollout_id: int
    sessions: list[dict]
    schema: str = "context-collab/stage-details@2"
    execution_engine: str = "collaboration_dsl_v1"
