"""Idempotent owner-authorization relationship repair for local Bots.

Local Bot creation is complete once the Passport is ISSUED and the Bot exists
in BaaS, the local database and BCN. Writing the owner's USER_AUTH relationship
is a follow-up side effect: a transient authorization-relationship service
failure must not turn a successful creation into a 502 the user has to retry
(and re-authorize).

This module owns the bounded, idempotent repair path:

* ``attempt`` performs one repair attempt and persists the outcome on the Bot's
  ``ext`` bag so the state survives a process restart.
* ``repair_pending`` drives the bounded retry loop used by the HTTP layer's
  after-response background task.
* Every attempt first queries the existing relationship, so retries never
  create duplicate USER_AUTH rows.

The repair path never calls ``create_after_authorization``; Bot creation
idempotency stays entirely in the desktop service.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from agentclaw.community.core.bot_inventory.protocols import (
    DesktopBotInventoryPort,
)
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.auth_relationship import (
    AuthRelationshipPlugin,
)

logger = get_logger()

MAX_REPAIR_ATTEMPTS = 3

STATE_KEY = "owner_relationship_repair"
STATE_READY = "READY"
STATE_PENDING = "PENDING"
STATE_DEGRADED = "DEGRADED"

DEGRADED_REASON = (
    "Owner authorization relationship could not be written after "
    f"{MAX_REPAIR_ATTEMPTS} attempts"
)


@dataclass(frozen=True)
class OwnerRelationshipRepairOutcome:
    """Result of one repair attempt or a bounded repair loop."""

    pending: bool = False
    degraded: bool = False
    degraded_reason: str | None = None
    attempts: int = 0


class OwnerRelationshipRepairer:
    """Write the owner USER_AUTH relationship with bounded, idempotent retries."""

    def __init__(
        self,
        *,
        desktop_service: DesktopBotInventoryPort,
        auth_relationship_plugin: AuthRelationshipPlugin,
        retry_delays: Sequence[float] = (1.0, 2.0),
        sleep=time.sleep,
    ) -> None:
        self._desktop = desktop_service
        self._auth_relationship = auth_relationship_plugin
        self._retry_delays = tuple(retry_delays)
        self._sleep = sleep
        self._locks: dict[tuple[str, str], threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def attempt(
        self,
        *,
        owner_id: str,
        bot_id: str,
        agent_code: str,
    ) -> OwnerRelationshipRepairOutcome:
        """Run exactly one idempotent repair attempt and persist the outcome."""
        with self._lock_for(owner_id=owner_id, bot_id=bot_id):
            state = self._read_state(owner_id=owner_id, bot_id=bot_id)
            status = str(state.get("status") or "").upper()
            attempts = self._attempts(state)
            if status == STATE_READY:
                return OwnerRelationshipRepairOutcome(attempts=attempts)
            if status == STATE_DEGRADED or attempts >= MAX_REPAIR_ATTEMPTS:
                if status != STATE_DEGRADED:
                    self._save_state(
                        owner_id=owner_id,
                        bot_id=bot_id,
                        status=STATE_DEGRADED,
                        attempts=attempts,
                        agent_code=agent_code,
                        last_error=str(state.get("last_error") or ""),
                    )
                return OwnerRelationshipRepairOutcome(
                    degraded=True,
                    degraded_reason=DEGRADED_REASON,
                    attempts=attempts,
                )

            try:
                self._ensure_relationship(owner_id=owner_id, agent_code=agent_code)
            except Exception as exc:  # noqa: BLE001 - normalize plugin failures
                attempts += 1
                degraded = attempts >= MAX_REPAIR_ATTEMPTS
                self._save_state(
                    owner_id=owner_id,
                    bot_id=bot_id,
                    status=STATE_DEGRADED if degraded else STATE_PENDING,
                    attempts=attempts,
                    agent_code=agent_code,
                    last_error=_short_error(exc),
                )
                logger.warning(
                    "[OwnerRelationshipRepair] write failed bot_id=%s attempt=%s "
                    "degraded=%s error=%s",
                    bot_id,
                    attempts,
                    degraded,
                    exc,
                )
                return OwnerRelationshipRepairOutcome(
                    pending=not degraded,
                    degraded=degraded,
                    degraded_reason=DEGRADED_REASON if degraded else None,
                    attempts=attempts,
                )

            attempts += 1
            self._save_state(
                owner_id=owner_id,
                bot_id=bot_id,
                status=STATE_READY,
                attempts=attempts,
                agent_code=agent_code,
                last_error="",
            )
            return OwnerRelationshipRepairOutcome(attempts=attempts)

    def repair_pending(self, *, owner_id: str, bot_id: str) -> OwnerRelationshipRepairOutcome:
        """Retry a persisted pending repair until it settles or is exhausted."""
        state = self._read_state(owner_id=owner_id, bot_id=bot_id)
        agent_code = str(state.get("agent_code") or "")
        if not agent_code:
            return OwnerRelationshipRepairOutcome(
                attempts=self._attempts(state)
            )

        outcome = self.attempt(
            owner_id=owner_id,
            bot_id=bot_id,
            agent_code=agent_code,
        )
        for delay in self._retry_delays:
            if not outcome.pending:
                break
            if delay > 0:
                self._sleep(delay)
            outcome = self.attempt(
                owner_id=owner_id,
                bot_id=bot_id,
                agent_code=agent_code,
            )
        return outcome

    def _ensure_relationship(self, *, owner_id: str, agent_code: str) -> None:
        """Create the owner relationship only when it is not already present."""
        if self._relationship_exists(owner_id=owner_id, agent_code=agent_code):
            return
        created = self._auth_relationship.create_relationship(
            work_no=owner_id,
            agent_code=agent_code,
            description="Bot owner default authorization",
            operator_work_no=owner_id,
            operator_name=owner_id,
        )
        if created is None:
            raise RuntimeError("authorization relationship write returned no record")

    def _relationship_exists(self, *, owner_id: str, agent_code: str) -> bool:
        try:
            relationships = self._auth_relationship.query_relationships(
                agent_code=agent_code,
                work_no=owner_id,
            )
        except Exception as exc:  # noqa: BLE001 - query is a best-effort de-dup
            logger.warning(
                "[OwnerRelationshipRepair] relationship query failed agent_code=%s: %s",
                agent_code,
                exc,
            )
            return False
        if not isinstance(relationships, list):
            return False
        for relationship in relationships:
            if not isinstance(relationship, Mapping):
                continue
            work_no = relationship.get("work_no", relationship.get("workNo"))
            code = relationship.get("agent_code", relationship.get("agentCode"))
            if str(work_no) == owner_id and str(code) == agent_code:
                return True
        return False

    def _read_state(self, *, owner_id: str, bot_id: str) -> Mapping[str, Any]:
        try:
            state = self._desktop.read_owner_relationship_repair_state(
                bot_id=bot_id,
                user_id=owner_id,
            )
        except Exception as exc:  # noqa: BLE001 - state is best-effort diagnostics
            logger.warning(
                "[OwnerRelationshipRepair] state read failed bot_id=%s: %s",
                bot_id,
                exc,
            )
            return {}
        return state if isinstance(state, Mapping) else {}

    def _save_state(
        self,
        *,
        owner_id: str,
        bot_id: str,
        status: str,
        attempts: int,
        agent_code: str,
        last_error: str,
    ) -> None:
        state = {
            "status": status,
            "attempts": attempts,
            "agent_code": agent_code,
            "last_error": last_error,
            "updated_at": int(time.time()),
        }
        try:
            self._desktop.write_owner_relationship_repair_state(
                bot_id=bot_id,
                user_id=owner_id,
                state=state,
            )
        except Exception as exc:  # noqa: BLE001 - never fail the creation ACK
            logger.warning(
                "[OwnerRelationshipRepair] state write failed bot_id=%s status=%s: %s",
                bot_id,
                status,
                exc,
            )

    def _lock_for(self, *, owner_id: str, bot_id: str) -> threading.Lock:
        key = (owner_id, bot_id)
        with self._locks_guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._locks[key] = lock
            return lock

    @staticmethod
    def _attempts(state: Mapping[str, Any]) -> int:
        raw = state.get("attempts")
        if isinstance(raw, bool):
            return 0
        if isinstance(raw, int) and raw >= 0:
            return raw
        return 0


def _short_error(exc: Exception) -> str:
    text = f"{type(exc).__name__}: {exc}".strip()
    return text[:200]
