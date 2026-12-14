"""Read-side queries for ProductProfileService."""

from __future__ import annotations

import asyncio

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    current_actor_context,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_values import (
    positive_id,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_projection import (
    control_metadata,
)
from agentclaw.community.core.task.context_collab.l5_methods.runtime_logging import (
    runtime_logged,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.views import (
    CollaborationStageDetails,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    RolloutList,
    StageRolloutDetails,
)


class ProductProfileQueryMixin:
    """Read-only product rollout, stage, and clarification queries."""

    @runtime_logged
    async def query_collet_rollout(
        self, collet_id: int, all_rollout: bool = True
    ) -> list[ColletRollout]:
        if type(all_rollout) is not bool:
            raise Invalid("all_rollout must be a boolean")
        if self._platform_auto is not None and await self._platform_auto.is_pending(
            collet_id
        ):
            return RolloutList(
                [],
                1,
                None,
                False,
                execution_engine="collaboration_dsl_v1",
            )
        if self._collaboration is not None and await self._collaboration.handles(
            "collet", collet_id
        ):
            return await self._collaboration.query(collet_id, all_rollout)
        context = current_actor_context()
        positive_id(collet_id)
        if type(all_rollout) is not bool:
            raise Invalid("all_rollout must be a boolean")
        if all_rollout:
            snapshot = await asyncio.to_thread(self._repository.get_collet, collet_id)
            self._authorization.check("read", context, snapshot.owner)
            return RolloutList(
                snapshot.rollouts,
                snapshot.revision,
                snapshot.current_rollout_id,
                snapshot.stopped,
                multi_rollout_control=control_metadata(snapshot),
            )

        current = await asyncio.to_thread(
            self._repository.get_current_collet,
            collet_id,
        )
        self._authorization.check("read", context, current.owner)
        return RolloutList(
            [current.rollout],
            current.revision,
            current.current_rollout_id,
            current.stopped,
            multi_rollout_control=current.multi_rollout_control,
        )

    async def query_stage_rollout_details(
        self, stage_rollout_id: int, *, limit: int = 50
    ) -> StageRolloutDetails | CollaborationStageDetails:
        if self._collaboration is not None and await self._collaboration.handles(
            "stage", stage_rollout_id
        ):
            return await self._collaboration.stage_details(stage_rollout_id, limit)
        context = current_actor_context()
        positive_id(stage_rollout_id)
        if type(limit) is not int or not 1 <= limit <= 200:
            raise Invalid("message limit must be an integer in 1..200")
        snapshot = await asyncio.to_thread(
            self._repository.locate, stage_rollout_id, "stage"
        )
        self._authorization.check("read_session", context, snapshot.owner)
        stage = next(
            s
            for r in snapshot.rollouts
            for s in r.stages
            if s.stage_rollout_id == stage_rollout_id
        )
        record = next(r for r in snapshot.records if r.stage_id == stage_rollout_id)
        if not stage.session_id:
            return StageRolloutDetails(stage_rollout_id, "", [], False, limit)
        if record.route is None or record.route.session_id != stage.session_id:
            raise Invalid("stage has no trustworthy persisted session route")
        messages = await self._messages.read(record.route, limit)
        if type(messages) is not list or len(messages) > limit:
            raise Invalid("message provider violated the bounded list contract")
        return StageRolloutDetails(
            stage_rollout_id, stage.session_id, messages, True, limit
        )

    @runtime_logged
    async def query_open_clarification(self, stage_rollout_id: int):
        positive_id(stage_rollout_id)
        if self._collaboration is not None and await self._collaboration.handles(
            "stage", stage_rollout_id
        ):
            return None
        context = current_actor_context()
        snapshot = await asyncio.to_thread(
            self._repository.locate, stage_rollout_id, "stage"
        )
        self._authorization.check("read", context, snapshot.owner)
        return await asyncio.to_thread(
            self._repository.get_open_clarification, stage_rollout_id
        )

    @runtime_logged
    async def query_clarifications(self, stage_rollout_ids: tuple[int, ...]):
        if not stage_rollout_ids:
            return ()
        if any(
            type(stage_id) is not int or stage_id <= 0 for stage_id in stage_rollout_ids
        ):
            raise Invalid("stage_rollout_ids must contain positive integers")
        unique_ids = tuple(dict.fromkeys(stage_rollout_ids))
        if self._collaboration is not None:
            handled = [
                await self._collaboration.handles("stage", stage_id)
                for stage_id in unique_ids
            ]
            if any(handled):
                return ()
        context = current_actor_context()
        snapshot = await asyncio.to_thread(
            self._repository.locate, unique_ids[0], "stage"
        )
        available = {
            stage.stage_rollout_id
            for rollout in snapshot.rollouts
            for stage in rollout.stages
        }
        if any(stage_id not in available for stage_id in unique_ids):
            raise Invalid("stage_rollout_ids must belong to one Product Collet")
        self._authorization.check("read", context, snapshot.owner)
        return await asyncio.to_thread(self._repository.list_clarifications, unique_ids)
