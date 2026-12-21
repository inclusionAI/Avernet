"""Recycling journal and transactional completion over existing tables only."""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
from typing import Callable

from agentclaw.community.core.bot_dormant.datetime_utils import parse_dt, utc_now_naive

from agentclaw.community.core.bot_management.engines.restart_contract import (
    BLOCKING,
    RecycleSuperseded,
    RecycleTargetChanged,
    journal,
)
from agentclaw.community.core.bot_dormant.sqlite_models import DormantCheckAudit
from agentclaw.community.core.bot_dormant.notify_log import (
    flush_notify_log_idempotent, recycle_notification,
)
from agentclaw.community.core.bot_management.owner_handoff.guard import (
    assert_bot_mutable,
)
from agentclaw.community.core.bot_management.services.bot_service import (
    BotNotFoundError,
)
from agentclaw.community.core.devices.repository.models import EntityDeviceBinding
from agentclaw.community.core.repository.protocols.bot.recycle import (
    BotRecycleRepositoryProtocol,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env


REACTIVATING_CLAIM_LEASE_SECONDS = 15 * 60


def _ext(row):
    return json.loads(row.ext) if row.ext else {}


class RecycleRepository(BotRecycleRepositoryProtocol):
    """All writes lock the same Bot row, scope by tenant/env/owner and merge ext.

    A database error propagates; it must never be downgraded to backup success.
    The provider is called outside transactions. Completion/audit commit together.
    """

    def __init__(
        self, db: DatabasePlugin, app: str, *, validate_activation: Callable[[dict], None],
        action_link_pattern: str = "",
    ):
        self.db, self.app = db, app
        # The owning domain supplies policy; execute it on the locked snapshot.
        self.validate_activation = validate_activation
        self.action_link_pattern = action_link_pattern

    def _row(self, session, bot_id, owner_id, *, lock=False):
        q = session.query(BotModel).filter(
            BotModel.bot_id == bot_id,
            BotModel.owner_id == owner_id,
            BotModel.env == get_current_env(),
            BotModel.is_delete == 0,
            BotModel.avernet_tenant == get_current_avernet_tenant(),
        )
        row = (q.with_for_update() if lock else q).one_or_none()
        if row is None:
            raise BotNotFoundError("Bot not found")
        if lock:
            assert_bot_mutable({"ext": row.ext})
        return row

    def read(self, bot_id, owner_id):
        with self.db.orm_session() as session:
            return self._row(session, bot_id, owner_id).to_dict()

    def _check(self, row, payload):
        record = journal(row.to_dict())
        if (
            row.id != payload["bot_pk"]
            or record.get("operation_id") != payload["operation_id"]
            or record.get("app") != self.app
        ):
            raise RecycleSuperseded("Recycle operation changed")
        return record

    def _matches(self, session, row, target, engine):
        if row.binding_id != target["binding_id"] or row.active_engine != engine:
            return False
        if row.binding_id is None:
            return True
        binding = (
            session.query(EntityDeviceBinding)
            .filter(
                EntityDeviceBinding.id == row.binding_id,
                EntityDeviceBinding.env == row.env,
            )
            .with_for_update()
            .one_or_none()
        )
        if binding is None:
            return False
        props = json.loads(binding.device_props or "{}")
        return (
            binding.device_id == target["device_id"]
            and binding.device_provider == target["provider"]
            and binding.entity_id == row.entity_id
            and props.get("sandbox_id") == target.get("sandbox_id")
            and (props.get("bot_uuid") or binding.device_id) == target.get("bot_uuid")
        )

    def ensure(self, payload, task_id):
        with self.db.transactional_orm_session() as session:
            row = self._row(session, payload["bot_id"], payload["owner_id"], lock=True)
            ext = _ext(row)
            old = ext.get("recycle") or {}
            if old.get("operation_id") == payload["operation_id"]:
                return deepcopy(old)
            if old.get("phase") in BLOCKING or int(old.get("task_id") or 0) >= task_id:
                raise RecycleSuperseded("Another recycle owns this Bot")
            restart = ext.get("coding_restart") or {}
            valid = (
                row.id == payload["bot_pk"]
                and row.status == "ACTIVE"
                and restart.get("phase")
                not in {"QUEUED", "BACKING_UP", "RESTARTING", "WAITING_READY"}
                and self._matches(session, row, payload["target"], payload["engine"])
            )
            record = {
                **deepcopy(payload),
                "task_id": task_id,
                "phase": "QUEUED" if valid else "FAILED",
                "error_code": None if valid else "TARGET_CHANGED",
                "message": None if valid else "Bot 状态或目标已变化，未执行回收",
            }
            ext["recycle"] = record
            row.ext = json.dumps(ext, ensure_ascii=False)
            return deepcopy(record)

    def update(self, payload, phases, *, expected=None, **changes):
        with self.db.transactional_orm_session() as session:
            row = self._row(session, payload["bot_id"], payload["owner_id"], lock=True)
            record = self._check(row, payload)
            if record.get("phase") not in phases or any(
                record.get(k) != v for k, v in (expected or {}).items()
            ):
                raise RecycleSuperseded("Recycle phase changed")
            # Once release intent is persisted, target checks protect every later
            # write. A replacement must never inherit this operation's outcome.
            if changes.get("phase") == "RELEASING" and (
                row.status != "ACTIVE"
                or not self._matches(session, row, record["target"], record["engine"])
            ):
                raise RecycleTargetChanged("Recycle target changed before release")
            # Concurrent/redelivered backup workers cannot reset the budget or
            # policy, or forget physical targets already confirmed by a peer.
            if "backup_started_at" in record:
                changes.pop("backup_started_at", None)
            if "fail_block" in record:
                changes.pop("fail_block", None)
            if "fastdisk_targets" in changes:
                changes["fastdisk_targets"] = sorted(
                    set(record.get("fastdisk_targets", []))
                    | set(changes["fastdisk_targets"])
                )
            if (
                "physical_targets" in changes
                and "physical_targets" in record
                and changes["physical_targets"] != record["physical_targets"]
            ):
                raise RecycleTargetChanged("Physical recycle targets changed")
            record.update(deepcopy(changes))
            ext = _ext(row)
            ext["recycle"] = record
            row.ext = json.dumps(ext, ensure_ascii=False)
            return deepcopy(record)

    def finish(self, payload, finalizer):
        with self.db.transactional_orm_session() as session:
            row = self._row(session, payload["bot_id"], payload["owner_id"], lock=True)
            record = self._check(row, payload)
            if record["phase"] == "SUCCEEDED":
                return
            if (
                record["phase"] != "RELEASING"
                or record.get("finalizer") != finalizer
                or not record.get("freeze_done")
                or not record.get("release_confirmed")
                or row.status != "ACTIVE"
                or not self._matches(session, row, record["target"], record["engine"])
            ):
                raise RecycleTargetChanged("Recycle completion no longer owns target")
            source = record.get("source", "openapi")
            is_manual = source == "manual_ops"
            is_dormant_scan = source == "dormant_bot_service"
            emit_recycle_notify = is_manual or is_dormant_scan
            now = utc_now_naive()
            if row.binding_id is not None:
                binding = (
                    session.query(EntityDeviceBinding)
                    .filter(
                        EntityDeviceBinding.id == row.binding_id,
                        EntityDeviceBinding.env == row.env,
                    )
                    .one()
                )
                binding.status = "RELEASED"
                binding.release_reason = (
                    "dormant_recycle" if emit_recycle_notify else "openapi recycle"
                )
                binding.released_by = row.owner_id
                binding.released_at = datetime.now()
            # This transaction is the sole async recycle audit writer. A retry
            # sees SUCCEEDED under the row lock and never writes a second audit.
            session.add(
                DormantCheckAudit(
                    run_id=payload["operation_id"],
                    bot_id=row.bot_id,
                    owner_id=row.owner_id,
                    check_result="inactive" if emit_recycle_notify else "manual",
                    days_inactive=(
                        record.get("days_inactive") if is_dormant_scan else None
                    ),
                    action_taken="recycled",
                    source=source,
                    dry_run=0,
                    gmt_create=now,
                )
            )
            if record.get("passport_warning"):
                freeze_err = record.get("passport_freeze_error") or "passport freeze failed"
                session.add(
                    DormantCheckAudit(
                        run_id=payload["operation_id"],
                        bot_id=row.bot_id,
                        owner_id=row.owner_id,
                        check_result="error",
                        days_inactive=None,
                        action_taken="recycled",
                        source=source,
                        error_msg=f"PASSPORT_FREEZE_FAILED: {freeze_err}"[:512],
                        dry_run=0,
                        gmt_create=now,
                    )
                )
            if emit_recycle_notify:
                # Keep notification insertion in this completion transaction.
                # For manual_ops, existing dry-run/cancelled daily rows suppress
                # a new notification. For dormant_bot_service real scans, a
                # same-day dry_run=1 row is upgraded in-place to dry_run=0.
                session.flush()
                enqueued = flush_notify_log_idempotent(
                    session,
                    recycle_notification(
                        bot_id=row.bot_id,
                        owner_id=row.owner_id,
                        bot_name=row.bot_name,
                        action_link_pattern=self.action_link_pattern,
                        now=now,
                    ),
                    upgrade_dry_run=is_dormant_scan,
                )
                record["notification_enqueued"] = enqueued
                if not enqueued:
                    record["notification_suppressed_reason"] = "daily_duplicate"
            row.status, row.binding_id, row.device_id = "RECYCLED", None, None
            record.update(phase="SUCCEEDED", finished_at=datetime.now().isoformat())
            ext = _ext(row)
            ext["recycle"] = record
            if record.get("passport_warning"):
                ext["dormant_passport_freeze"] = {
                    "status": "failed",
                    "at": now.isoformat(),
                    "source": source,
                    "error": record.get("passport_freeze_error") or "PASSPORT_FREEZE_FAILED",
                }
            row.ext = json.dumps(ext, ensure_ascii=False)

    def clear_passport_freeze_marker(self, bot_id: str, owner_id: str) -> None:
        """Clear any prior dormant_passport_freeze failure marker after unfreeze."""
        with self.db.transactional_orm_session() as session:
            row = self._row(session, bot_id, owner_id, lock=True)
            ext = _ext(row)
            if "dormant_passport_freeze" in ext:
                ext.pop("dormant_passport_freeze", None)
                row.ext = json.dumps(ext, ensure_ascii=False)

    def claim_activation(self, bot_id, owner_id):
        """Atomically claim RECYCLED, or reclaim stale pre-start REACTIVATING.

        Returns ``(status, claimed, claim_id)``. ``claim_id`` is a unique holder
        token when ``claimed`` is True, and ``None`` otherwise. Once a claim
        crosses ``begin_activation_start`` (``phase == "STARTED"``) or acquires
        a ``binding_id``, it is never reclaimed concurrently.
        """
        with self.db.transactional_orm_session() as session:
            row = self._row(session, bot_id, owner_id, lock=True)
            self.validate_activation(row.to_dict())
            now = utc_now_naive()
            if row.status == "ACTIVE":
                return "ACTIVE", False, None
            if row.status == "REACTIVATING":
                if row.binding_id is not None:
                    return "REACTIVATING", False, None
                ext = _ext(row)
                state = ext.get("dormant_reactivation") or {}
                if state.get("phase") == "STARTED":
                    return "REACTIVATING", False, None
                claimed_at = parse_dt(state.get("claimed_at"))
                if (
                    claimed_at is None
                    or (now - claimed_at).total_seconds()
                    < REACTIVATING_CLAIM_LEASE_SECONDS
                ):
                    return "REACTIVATING", False, None
                claim_id = uuid.uuid4().hex
                ext["dormant_reactivation"] = {
                    "claimed_at": now.isoformat(),
                    "claim_id": claim_id,
                    "phase": "CLAIMED",
                }
                row.ext = json.dumps(ext, ensure_ascii=False)
                return "REACTIVATING", True, claim_id
            row.status = "REACTIVATING"
            ext = _ext(row)
            claim_id = uuid.uuid4().hex
            ext["dormant_reactivation"] = {
                "claimed_at": now.isoformat(),
                "claim_id": claim_id,
                "phase": "CLAIMED",
            }
            row.ext = json.dumps(ext, ensure_ascii=False)
            return "REACTIVATING", True, claim_id

    @staticmethod
    def _claim_is_live_pre_start(row, claim_id: str, now) -> bool:
        if row.status != "REACTIVATING" or row.binding_id is not None:
            return False
        state = _ext(row).get("dormant_reactivation") or {}
        if state.get("claim_id") != claim_id or state.get("phase") == "STARTED":
            return False
        claimed_at = parse_dt(state.get("claimed_at"))
        if claimed_at is None:
            return False
        return (now - claimed_at).total_seconds() < REACTIVATING_CLAIM_LEASE_SECONDS

    def verify_activation_claim(self, bot_id, owner_id, claim_id):
        """Return True iff ``claim_id`` still holds a live pre-start lease."""
        with self.db.transactional_orm_session() as session:
            row = self._row(session, bot_id, owner_id, lock=True)
            return self._claim_is_live_pre_start(row, claim_id, utc_now_naive())

    def begin_activation_start(self, bot_id, owner_id, claim_id):
        """Irreversible fence before calling ``start_bot()``.

        Under the Bot row lock, verifies ``claim_id`` still owns an unexpired
        pre-start ``REACTIVATING`` claim and marks ``phase = "STARTED"`` so no
        subsequent reclaim can dispatch a concurrent allocation.
        """
        with self.db.transactional_orm_session() as session:
            row = self._row(session, bot_id, owner_id, lock=True)
            now = utc_now_naive()
            if not self._claim_is_live_pre_start(row, claim_id, now):
                return False
            ext = _ext(row)
            state = dict(ext.get("dormant_reactivation") or {})
            state["phase"] = "STARTED"
            state["started_at"] = now.isoformat()
            ext["dormant_reactivation"] = state
            row.ext = json.dumps(ext, ensure_ascii=False)
            return True

    @contextmanager
    def activation_rollback(self, bot_id, owner_id, claim_id):
        """Keep a new activation from interleaving with a Passport rollback.

        Only the current pre-allocation REACTIVATING claim holder (matching
        ``claim_id``) may roll back. Late failures from an expired worker or
        after allocation cannot freeze a new/serving binding or steal a newer
        claim.
        """
        with self.db.transactional_orm_session() as session:
            row = self._row(session, bot_id, owner_id, lock=True)
            ext = _ext(row)
            current_claim_id = (ext.get("dormant_reactivation") or {}).get("claim_id")
            allowed = (
                row.status == "REACTIVATING"
                and row.binding_id is None
                and current_claim_id == claim_id
            )
            if allowed:
                self.validate_activation(row.to_dict())
            yield allowed
            if allowed:
                row.status = "RECYCLED"
                ext = _ext(row)
                if "dormant_reactivation" in ext:
                    ext.pop("dormant_reactivation", None)
                    row.ext = json.dumps(ext, ensure_ascii=False)
