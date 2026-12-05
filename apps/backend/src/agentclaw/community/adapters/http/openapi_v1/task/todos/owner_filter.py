"""Owner-filter query contract shared by the Todo list route and its tests."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Query

from agentclaw.community.core.task.todos.models import MAX_ACTOR_ID_LENGTH


class OwnerFilterQuery:
    """Normalize the legacy single owner id and the multi-select comma form."""

    def __init__(
        self,
        owner_id: Annotated[
            str | None,
            Query(
                max_length=MAX_ACTOR_ID_LENGTH,
                description="Only return Todos whose human owner is this user.",
            ),
        ] = None,
        owner_ids: Annotated[
            str | None,
            Query(
                max_length=MAX_ACTOR_ID_LENGTH * 10,
                description=(
                    "Comma-separated human owner user ids; combines with owner_id."
                ),
            ),
        ] = None,
    ) -> None:
        raw_values: list[str] = []
        if owner_id:
            raw_values.append(owner_id)
        if owner_ids:
            raw_values.extend(owner_ids.split(","))
        self.owner_ids = tuple(
            dict.fromkeys(
                value.strip() for value in raw_values if value and value.strip()
            )
        )


OwnerFilterDep = Annotated[OwnerFilterQuery, Depends()]
