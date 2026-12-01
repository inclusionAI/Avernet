"""Static support definitions shared by the TaskService facade."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import uuid
from datetime import datetime, timedelta
from typing import Any

from agentclaw.community.core.task.domain.identity import (
    parse_scoped_bot_identity,
    resolve_scoped_entry_bot_identity as resolve_entry_bot_identity,
)
from agentclaw.community.core.task.domain.models import Status, TaskInfo
from agentclaw.community.core.repository.protocols.task import (
    TaskGraphRepositoryProtocol,
    TaskInfoRepositoryProtocol,
)
from agentclaw.community.core.task.domain.requests import TaskInfoRequest
from agentclaw.community.core.task.task_harness.harness import TaskHarness

logger = logging.getLogger("task.service")

_STARTUP_REGISTRATION_LEASE_SECONDS = 300
_REGISTRATION_HEARTBEAT_INTERVAL_SECONDS = 60
_TERMINAL_REGISTRATION_STATUSES = {
    Status.DONE,
    Status.SUCCESS,
    Status.FAILED,
    Status.HUNG,
    Status.CANCELLED,
}


def _registration_owner_id() -> str:
    return f"task-harness:{os.getpid()}:{uuid.uuid4().hex}"


class HarnessLeaseCoordinator:
    """Keep a durable task registration lease while this worker remains healthy."""

    def __init__(
        self,
        *,
        harness: TaskHarness,
        task_info_repo: TaskInfoRepositoryProtocol,
        lease_repo: TaskGraphRepositoryProtocol,
        owner_id: str,
        task_ids: list[str] | None = None,
    ) -> None:
        self._harness = harness
        self._task_info_repo = task_info_repo
        self._lease_repo = lease_repo
        self._owner_id = owner_id
        self._task_ids = list(task_ids or [])
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._run,
                daemon=True,
                name="task-harness-registration-lease",
            )
        self._thread.start()

    def register(self, task_id: str) -> bool:
        """Register the task only if this worker owns its durable lease."""
        with self._lock:
            if task_id in self._task_ids:
                return True
        try:
            acquired = self._lease_repo.acquire_lease(
                task_id,
                instance_id=self._owner_id,
                lease_seconds=_STARTUP_REGISTRATION_LEASE_SECONDS,
            )
        except Exception:  # noqa: BLE001 - registration is bound to lease ownership
            logger.exception(
                "[task][task-service] harness registration lease acquire failed "
                "task_id=%s owner=%s",
                task_id,
                self._owner_id,
            )
            return False
        if not acquired:
            logger.info(
                "[task][task-service] harness registration lease already held "
                "task_id=%s owner=%s lease_seconds=%d",
                task_id,
                self._owner_id,
                _STARTUP_REGISTRATION_LEASE_SECONDS,
            )
            return False
        with self._lock:
            if task_id in self._task_ids:
                return True
            self._task_ids.append(task_id)
        self._harness.register(task_id)
        self.start()
        return True

    def unregister(self, task_id: str) -> None:
        self._release(task_id)

    def heartbeat_once(self) -> None:
        for task_id in list(self._task_ids):
            try:
                record = self._task_info_repo.get(task_id)
                if record is None:
                    self._release(task_id)
                    continue
                if record.status in _TERMINAL_REGISTRATION_STATUSES:
                    self._release(task_id)
                    continue
                renewed = self._lease_repo.heartbeat(
                    task_id,
                    instance_id=self._owner_id,
                    lease_seconds=_STARTUP_REGISTRATION_LEASE_SECONDS,
                )
            except Exception:  # noqa: BLE001 - lost ownership must stop polling
                logger.exception(
                    "[task][task-service] harness registration lease heartbeat failed "
                    "task_id=%s owner=%s",
                    task_id,
                    self._owner_id,
                )
                renewed = False
            if not renewed:
                logger.warning(
                    "[task][task-service] harness registration lease lost "
                    "task_id=%s owner=%s",
                    task_id,
                    self._owner_id,
                )
                self._release(task_id)

    def stop(self) -> None:
        self._stop_event.set()

    def _release(self, task_id: str) -> None:
        with self._lock:
            if task_id not in self._task_ids:
                return
            self._task_ids.remove(task_id)
        self._harness.unregister(task_id)
        try:
            self._lease_repo.release_lease(task_id, instance_id=self._owner_id)
        except Exception:  # noqa: BLE001 - an expired lease makes release optional
            logger.exception(
                "[task][task-service] harness registration lease release failed "
                "task_id=%s owner=%s",
                task_id,
                self._owner_id,
            )

    def _run(self) -> None:
        while not self._stop_event.wait(
            _REGISTRATION_HEARTBEAT_INTERVAL_SECONDS
        ):
            self.heartbeat_once()
            if not self._task_ids:
                return


def recover_harness_registration(
    *,
    harness: TaskHarness,
    lease_repo: TaskGraphRepositoryProtocol | None,
    task_info_repo: TaskInfoRepositoryProtocol | None,
) -> HarnessLeaseCoordinator | None:
    """Register durable RUNNING Relay tasks so process restart resumes patrol.

    This is registration recovery only: it does not redrive or reset state.
    After a restart, the normal harness rules (including the Relay 6-hour
    stale cutoff) apply once the task is registered.
    """
    if task_info_repo is None:
        return None
    if lease_repo is None:
        logger.warning("[task][task-service] harness registration lease disabled")
        return None
    try:
        records = task_info_repo.list_running_relay(
            created_since=datetime.now() - timedelta(days=30)
        )
    except Exception:  # noqa: BLE001 - startup must keep the app alive
        logger.exception(
            "[task][task-service] harness startup registration recovery query failed"
        )
        return None

    owner_id = _registration_owner_id()
    coordinator = HarnessLeaseCoordinator(
        harness=harness,
        task_info_repo=task_info_repo,
        lease_repo=lease_repo,
        owner_id=owner_id,
    )
    registered = 0
    skipped = 0
    for record in records:
        if coordinator.register(record.task_id):
            registered += 1
        else:
            skipped += 1
    logger.info(
        "[task][task-service] harness startup recovered registration count=%d "
        "lease_skipped=%d owner=%s lease_seconds=%d",
        registered, skipped, owner_id, _STARTUP_REGISTRATION_LEASE_SECONDS,
    )
    return coordinator


def normalize_owner_bot_id(request: TaskInfoRequest) -> TaskInfoRequest:
    """Canonicalize ``owner_bot_id`` while preserving the task initiator.

    New rows use ``owner_bot_id=bot_id:bot_owner_id`` and keep
    ``owner_user_id`` as the task initiator. Legacy bare ids uniformly treat
    the stored ``owner_user_id`` as the Bot owner-compatible value; no Bot
    reverse lookup is performed.
    """
    from dataclasses import replace

    entry_bot_id, entry_owner_id = resolve_entry_bot_identity(
        request.owner_bot_id, request.owner_user_id
    )
    owner_user_id = str(request.owner_user_id or "").strip() or entry_owner_id
    if not entry_bot_id and not entry_owner_id:
        return request
    canonical_owner_bot_id = (
        f"{entry_bot_id}:{entry_owner_id}" if entry_owner_id else entry_bot_id
    )
    if (
        canonical_owner_bot_id == request.owner_bot_id
        and owner_user_id == request.owner_user_id
    ):
        return request
    if request.owner_user_id and entry_owner_id and request.owner_user_id != entry_owner_id:
        logger.info(
            "[task][execute] initiator differs from entry Bot owner: owner_bot_id=%s "
            "owner_user_id=%s; preserving both identities",
            canonical_owner_bot_id,
            request.owner_user_id,
        )
    return replace(
        request,
        owner_bot_id=canonical_owner_bot_id,
        owner_user_id=owner_user_id,
    )


def parse_status_filter(status: str | None) -> list[Status] | None:
    """Parse comma-separated runtime statuses for repository filtering."""
    if not status or not status.strip():
        return None
    parts = [token.strip().upper() for token in status.split(",") if token.strip()]
    if not parts:
        return None
    return [Status(part) for part in parts]


def build_submit_trajectory_event_kwargs(
    task_info: TaskInfo, submitted_at_ms: int,
) -> dict[str, Any]:
    """Build REQ-6 SUBMIT fields for the generic trajectory emitter."""
    try:
        payload = json.dumps(
            task_info.task_spec.to_dict(), sort_keys=True, ensure_ascii=False
        )
        task_spec_digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    except Exception:  # noqa: BLE001 trajectory assembly must not block submit
        task_spec_digest = None
    try:
        raw_task_type = task_info.execution_config.get("task_type")
        task_type = getattr(raw_task_type, "value", raw_task_type)
    except Exception:  # noqa: BLE001 trajectory assembly must not block submit
        task_type = None
    return {
        "action_result": "success",
        "action_input": task_spec_digest,
        "ext_info": {
            "source": task_info.source_type,
            "task_type": task_type,
            "owner_user_id": task_info.owner_user_id,
            "owner_bot_id": task_info.owner_bot_id,
            "submitted_at": submitted_at_ms,
        },
        "status_from": None,
        "status_to": Status.PENDING,
        "attempt": 0,
        "now_ms": submitted_at_ms,
    }


def resolve_coop_collab_mode(has_yaml: bool, group_kind: str | None) -> str:
    """Resolve the BCS collaboration mode from task execution metadata."""
    if has_yaml:
        return "state_machine"
    if group_kind in ("chat", "manager_worker"):
        return group_kind
    if group_kind is None:
        return "manager_worker"
    if group_kind == "state_machine":
        raise ValueError("group_kind=state_machine 需要 yaml 定义")
    raise ValueError(f"未知 group_kind: {group_kind!r}")


def split_owner_bot_id(owner_bot_id: str, owner_user_id: str) -> tuple[str, str]:
    """Normalize legacy ``bot_id:owner_id`` composite storage without writing it back.

    Extracted verbatim from :class:`TaskService` (was the ``_split_owner_bot_id``
    ``@staticmethod``) to free headroom under the 1000-line CI limit on
    ``task_service.py`` — pure function, no ``self`` reference, behavior
    identical. ``TaskService`` and its only internal call sites now call this
    module-level function directly.
    """
    scoped_parts = parse_scoped_bot_identity(str(owner_bot_id or ""))
    if scoped_parts is not None:
        return scoped_parts
    return str(owner_bot_id or "").partition(":")[0], owner_user_id


# Content routing is internal to execute. There is no public template endpoint.
STATIC_PLAN_TEMPLATES: tuple[tuple[str, tuple[str, ...]], ...] = (
    # 商家经营目标 → 经营方案模板。关键词保持为业务语义词，避免仅凭“活动/投诉”等单一
    # 专业词误触发整条经营方案链路；匹配仍由 execute 统一做首个命中优先。
    (
        "merchant-operations-goal-to-plan",
        (
            "门店经营",
            "商家经营",
            "经营目标",
            "经营方案",
            "经营计划",
            "店庆",
            "周年庆",
            "门店营业额",
            "到店复购",
            "到店转化",
            "套餐复购",
        ),
    ),
    # 串行接力版置顶承接 OKR 内容;老 okr-implementation 保留于 plans/(by-id/历史测试可达),
    # 同关键字在后被遮蔽/内容不再触发。切回老模板只需删掉 relay 条目。
    ("okr-implementation-relay", ("okr", "转化率", "双十一", "大促")),
    ("okr-implementation", ("okr", "转化率", "双十一", "大促")),
)
