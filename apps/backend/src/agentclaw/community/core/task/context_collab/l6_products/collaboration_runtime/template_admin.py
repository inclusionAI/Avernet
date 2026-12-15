"""Permission-free maintenance surface for the underlying DSL storage rows."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from abc import abstractmethod
from typing import Literal, Protocol, runtime_checkable

from ...l4_context_primitives.product_values import positive_id, text
from ...g1_secure_govern.actor_context import ActorContext
from ...l2_agent_network.network_refs import PrincipalRef
from ..persistence.runtime_relational_codec import audit_identity
from ...errors import ContextCollabValidationError as Invalid


@dataclass(frozen=True)
class CollaborationTemplatePatch:
    name: str | None = None
    description: str | None = None
    status: Literal["DRAFT", "ONLINE", "OFFLINE"] | None = None
    dsl: str | None = None
    parameter_schema: dict | None = None
    required_capabilities: tuple[str, ...] | None = None


@dataclass(frozen=True)
class CollaborationTemplateUpdateResult:
    template_record_id: int
    revision: int
    definition_digest: str


@runtime_checkable
class CollaborationTemplateAdminProtocol(Protocol):
    """Maintenance contract for ac_context_collab_collaboration_template.

    The route deliberately performs no caller/tenant ownership authorization,
    as requested for the internal maintenance API. It still validates records
    and keeps an SQL revision guard.
    """

    @abstractmethod
    async def update_record(
        self,
        template_record_id: int,
        expected_revision: int,
        changes: CollaborationTemplatePatch,
    ) -> CollaborationTemplateUpdateResult:
        """Update mutable storage fields and return the new revision/digest."""
        ...


class CollaborationTemplateAdmin(CollaborationTemplateAdminProtocol):
    def __init__(self, repository) -> None:
        self._repository = repository

    async def update_record(
        self,
        template_record_id: int,
        expected_revision: int,
        changes: CollaborationTemplatePatch,
    ) -> CollaborationTemplateUpdateResult:
        positive_id(template_record_id)
        if type(expected_revision) is not int or expected_revision < 1:
            raise Invalid("invalid expected template revision")
        if type(changes) is not CollaborationTemplatePatch:
            raise Invalid("invalid template changes")
        if all(
            value is None
            for value in (
                changes.name,
                changes.description,
                changes.status,
                changes.dsl,
                changes.parameter_schema,
                changes.required_capabilities,
            )
        ):
            raise Invalid("template update requires a field")
        if changes.name is not None:
            text(changes.name, maximum=256)
        if changes.description is not None:
            text(changes.description, maximum=2048)
        identity, revision, value = await asyncio.to_thread(
            self._repository.update_record,
            template_record_id,
            expected_revision,
            changes,
            audit_identity(
                ActorContext(
                    PrincipalRef("system", "collaboration-template-api"), "internal_api"
                )
            ),
        )
        return CollaborationTemplateUpdateResult(identity, revision, value)
