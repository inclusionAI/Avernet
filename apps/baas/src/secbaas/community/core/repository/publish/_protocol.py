"""Publish repository protocol."""

from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from ._record import PublishRecord


@runtime_checkable
class PublishRepository(Protocol):
    """Protocol for publish repository."""

    def insert_publish(
        self,
        *,
        tenant: str,
        env: str,
        domain: str,
        bot_id: int,
        publish_type: str,
        status: str,
        creator: str,
        modifier: str,
        name: str | None = None,
        description: str | None = None,
        publisher: str | None = None,
        replica_desired: int | None = None,
        batch_capacity: int | None = None,
        batch_number: int | None = None,
        cooldown_seconds: int | None = None,
        config_version: str | None = None,
        last_publish_id: int | None = None,
        changelog: str | None = None,
        extra_config: dict[str, Any] | None = None,
    ) -> int: ...

    def get_by_id(
        self, publish_id: int, tenant: str, env: str
    ) -> PublishRecord | None: ...

    def now(self) -> datetime:
        """Return the DB server datetime (``func.now()``).

        Implemented by the shared ORM base; declared here because timeout
        comparisons against ``gmt_modified`` must use DB time, not the
        process clock.
        """
        ...

    def update_status(
        self,
        *,
        publish_id: int,
        tenant: str,
        env: str,
        status: str,
        modifier: str | None = None,
        expected_status: str | None = None,
    ) -> bool:
        """Set a publish's status.

        ``expected_status`` turns the write into compare-and-set: the update is
        applied only when the stored status still equals it, and the return value
        reports whether this caller won. Pass it whenever two concurrent callers
        could race to the same transition.
        """
        ...

    def update_publish(
        self,
        *,
        publish_id: int,
        tenant: str,
        env: str,
        extra_config: dict[str, Any] | None = None,
        modifier: str | None = None,
    ) -> int: ...

    def list_by_bot_id(
        self, bot_id: int, tenant: str, env: str
    ) -> list[PublishRecord]: ...

    def get_active_by_bot_id(
        self, bot_id: int, tenant: str, env: str
    ) -> PublishRecord | None: ...

    def list_active_by_bot_ids(
        self, bot_ids: list[int], tenant: str, env: str
    ) -> list[PublishRecord]:
        """List ALL non-terminal publishes whose bot_id is in ``bot_ids``.

        Same contract as ``get_active_by_bot_id`` extended across a
        generation id list: filters ``tenant``, ``env``, ``is_deleted=0``
        and the exact non-terminal status literal (NOT IN
        SUCCESS/FAILED/REJECTED/REVOKED, kept in lockstep with
        ``get_active_by_bot_id``), ordered id descending. An empty
        ``bot_ids`` returns an empty list without querying.
        """
        ...

    def list_non_terminal(
        self,
        *,
        env: str,
        after_id: int = 0,
        limit: int = 200,
    ) -> list[PublishRecord]:
        """List non-terminal publishes across ALL tenants, ascending by id.

        Same non-terminal status filter as ``get_active_by_bot_id``, without
        a bot scope. Exists for the waiting-publish sweeper: a publish queued
        behind another one is found by its ``extra_config.wait_for_publish_id``
        marker, which is not indexed, so the sweep pages the (naturally small)
        set of in-flight publishes and filters in Python. ``after_id`` is the
        keyset cursor.
        """
        ...

    def soft_delete(
        self, *, publish_id: int, tenant: str, env: str, modifier: str
    ) -> None: ...
