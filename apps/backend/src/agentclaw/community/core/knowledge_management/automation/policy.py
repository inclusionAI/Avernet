"""Per-library policy API: real user admission, atomic local policy and intent."""

from agentclaw.community.core.knowledge_management.automation.contracts import (
    KnowledgeAutoAuthorizationServiceProtocol,
)
from agentclaw.community.core.knowledge_management.services.service import require_id
from agentclaw.community.kernel.knowledge_management import KnowledgeManagementError


class KnowledgeAutoAuthorizationService(KnowledgeAutoAuthorizationServiceProtocol):
    def __init__(self, repository, management, spaces, identities, *, config):
        self.repository, self.management = repository, management
        self.spaces, self.identities = spaces, identities
        self.config = config

    def get_policy(self, *, space_id: int, kb_id: str, actor_id: str) -> dict:
        detail = self.management.detail(
            space_id=space_id, kb_id=kb_id, actor_id=actor_id
        )
        # Existing creation/read contract returns the original creator, not an
        # arbitrary manager. No browser-supplied creator or system marker.
        asset = self.spaces.get(space_id=space_id, kb_id=kb_id, actor_id=actor_id).state
        allowed = (
            self.config.enabled
            and detail.get("can_manage") is True
            and detail.get("status") == "active"
            and asset.created_by == self.identities.staff_no(actor_id)
        )
        value = self.repository.policy(space_id, kb_id)
        task = value.get("task_id")
        if task is not None and value["enabled"]:
            value = {
                **value,
                "execution_status": self.repository.execution_status(task),
            }
        return {
            "space_id": str(space_id),
            "kb_id": kb_id,
            **value,
            "can_change": allowed,
        }

    def set_policy(
        self,
        *,
        space_id: int,
        kb_id: str,
        actor_id: str,
        enabled: bool,
        expected_revision: int,
        operation_id: str,
    ) -> dict:
        require_id(operation_id)
        if (
            type(enabled) is not bool
            or type(expected_revision) is not int
            or expected_revision < 0
        ):
            raise KnowledgeManagementError("INVALID_KNOWLEDGE_INPUT")
        if not self.get_policy(space_id=space_id, kb_id=kb_id, actor_id=actor_id)[
            "can_change"
        ]:
            raise KnowledgeManagementError("KNOWLEDGE_MANAGE_REQUIRED")
        self.repository.set_policy(
            space_id,
            kb_id,
            enabled=enabled,
            expected_revision=expected_revision,
            operation_id=operation_id,
            actor_id=actor_id,
        )
        return self.get_policy(space_id=space_id, kb_id=kb_id, actor_id=actor_id)
