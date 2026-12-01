"""Template lifecycle contract used by the Space-member Bot team facade."""

from __future__ import annotations

from abc import abstractmethod
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from agentclaw.community.core.task.todos.template_management_models import (
        TodoTemplateDetail,
        TodoTemplatePage,
        TodoTemplateRecord,
        TodoTemplateStatus,
        TodoTemplateVersionRecord,
    )
    from agentclaw.community.core.task.todos.template_models import TodoTemplateDefinition


@runtime_checkable
class TodoBotTeamTemplateLifecycleProtocol(Protocol):
    """Expose template storage operations authorized for Space members."""

    @abstractmethod
    def create_template_as_member(
        self,
        *,
        space_id: int,
        actor_id: str,
        definition: TodoTemplateDefinition,
        env: str | None = None,
    ) -> TodoTemplateDetail: ...

    @abstractmethod
    def list_templates(
        self,
        *,
        space_id: int,
        actor_id: str,
        status: TodoTemplateStatus | str | None,
        page: int,
        page_size: int,
        env: str | None = None,
        published_only: bool = False,
    ) -> TodoTemplatePage: ...

    @abstractmethod
    def get_template(
        self,
        *,
        template_id: str,
        actor_id: str,
        env: str | None = None,
    ) -> TodoTemplateDetail: ...

    @abstractmethod
    def create_draft_as_member(
        self,
        *,
        template_id: str,
        actor_id: str,
        env: str | None = None,
    ) -> TodoTemplateVersionRecord: ...

    @abstractmethod
    def update_draft_as_member(
        self,
        *,
        template_id: str,
        template_version_id: str,
        actor_id: str,
        definition: TodoTemplateDefinition,
        env: str | None = None,
    ) -> TodoTemplateVersionRecord: ...

    @abstractmethod
    def publish_product_version_as_member(
        self,
        *,
        template_id: str,
        template_version_id: str,
        product_profile_id: int,
        actor_id: str,
        env: str | None = None,
    ) -> TodoTemplateVersionRecord: ...

    @abstractmethod
    def archive_template_as_member(
        self,
        *,
        template_id: str,
        actor_id: str,
        env: str | None = None,
    ) -> TodoTemplateRecord: ...
