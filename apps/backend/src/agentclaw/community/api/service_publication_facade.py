"""Service API seam for the public service-Bot publication facade."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ServicePublicationFacadeProtocol(Protocol):
    """Resolve, authorize and orchestrate service-Bot publication operations.

    Engine strategies may add namespaced response extensions to restart
    acknowledgements and lifecycle cards without changing product status.
    Missing engine-owned extensions preserve the original response shape.
    """

    def list_publications(
        self, bot_id: str, *, actor_id: str, owner_id: str
    ) -> dict[str, Any]: ...

    def convert_to_service(
        self, bot_id: str, *, actor_id: str, owner_id: str
    ) -> dict[str, Any]: ...

    def upgrade_publication(
        self,
        bot_id: str,
        publication_id: int,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]: ...

    def retry_failed_devices(
        self, bot_id: str, publication_id: int, *, actor_id: str,
        owner_id: str, max_manual_retries: int = 3,
    ) -> dict[str, Any]:
        """Authorize the exact publication and reuse its failed-device retry workflow."""
        ...

    def get_publish_progress(
        self,
        bot_id: str,
        publication_id: int,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]:
        """Read-only BaaS batched publish progress for one publication."""
        ...

    def can_rollback(
        self,
        bot_id: str,
        publication_id: int,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]:
        """Check whether a SUCCESS or FAILED publication can roll back.

        ADMIN-gated. Returns ``{can_rollback, target_publish_id?, target_version?, reason?}``.
        ``can_rollback`` is true only when domain ``PublishRollbackMixin.can_rollback``'s
        conditions all hold: the publication is SUCCESS, or FAILED with
        ``source_status`` = ONLINE_PUB (covers online-gray failure and post-publish
        restart failure; verify failures stay on retry/reset_to_draft); a predecessor
        exists (``last_pub_id > 0``); no ``rollback_restored_from`` marker; the version
        chain has not been extended by a newer record; the target record exists; the
        paired target status matches (current SUCCESS → predecessor UPGRADED; current
        FAILED → predecessor SUCCESS for the online-gray failure where supersede
        did not trigger, or predecessor UPGRADED for the post-publish restart
        failure where supersede fired); and the target carries a build artifact.
        Other states return the domain reason and never surface the rollback
        action.
        """
        ...

    async def rollback_publish(
        self,
        bot_id: str,
        publication_id: int,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]:
        """Roll back a SUCCESS or FAILED (online-gray / post-publish restart failure)
        publication to the previous formal version.

        ADMIN-gated. Atomically flips current→DRAFT (recording ``ext.rollback``)
        and restores the previous version — displaced predecessor
        UPGRADED→SUCCESS (marking ``rollback_restored_from``: 成功/重启失败回滚)
        or asymmetric no-op (previous kept SUCCESS: 灰度失败回滚) — then re-deploys
        the target version's artifact to the live in-place sandbox and enqueues
        progress poll to drive ONLINE_PUB→SUCCESS. Returns the rollback result
        (rolled_back/target publish ids + deploy status). A refused rollback raises
        ``ServicePublicationRollbackConflictError`` carrying the same controlled
        reason the can_rollback read reports.
        """
        ...

    def get_service_config(
        self, bot_id: str, *, actor_id: str, owner_id: str
    ) -> dict[str, Any]: ...

    def update_service_config(
        self,
        bot_id: str,
        *,
        actor_id: str,
        owner_id: str,
        should_approval: bool,
    ) -> dict[str, Any]: ...

    async def advance(
        self,
        bot_id: str,
        stage: str,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]: ...

    def restart(
        self,
        bot_id: str,
        stage: str,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]: ...

    async def cancel_staging(
        self,
        bot_id: str,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]: ...

    async def offline(
        self,
        bot_id: str,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]: ...

    async def retry(
        self,
        bot_id: str,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]: ...

    async def scale_service_bot(
        self,
        bot_id: str,
        count: int,
        *,
        actor_id: str,
        entity_id: str,
    ) -> dict[str, Any]:
        """Scale a live online service Bot after fail-closed allowlist/CPU checks."""
        ...

    def reset_failed_to_draft(
        self, bot_id: str, version: int, *, actor_id: str, entity_id: str
    ) -> dict[str, Any]:
        """Reset the exact entity/version from failed to draft with optimistic locking."""
        ...

    def delete_initial_draft(
        self,
        bot_id: str,
        *,
        actor_id: str,
        owner_id: str,
    ) -> bool: ...

    def acquire_lock(self, bot_id: str, *, actor_id: str, owner_id: str) -> Any: ...

    def release_lock(self, bot_id: str, *, actor_id: str, owner_id: str) -> bool: ...

    def steal_lock(self, bot_id: str, *, actor_id: str, owner_id: str) -> Any: ...

    def get_lock(self, bot_id: str, *, actor_id: str, owner_id: str) -> Any: ...

    def list_containers(
        self, bot_id: str, *, actor_id: str, owner_id: str,
        allow_unpublished: bool = False,
    ) -> dict[str, Any]: ...

    def restart_container(
        self,
        bot_id: str,
        instance_id: str,
        *,
        actor_id: str,
        owner_id: str,
    ) -> dict[str, Any]: ...
