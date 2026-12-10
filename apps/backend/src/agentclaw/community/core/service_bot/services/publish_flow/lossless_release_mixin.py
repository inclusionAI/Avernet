"""Lossless (co-existing) service-bot release orchestration.

Normal online upgrades reuse the live ``bot_uuid`` and restart it in place, so
the service has a no-capacity window.  The lossless path instead creates a new
``bot_uuid`` for the new version while the previous bot keeps serving, then
shifts traffic in configured percentage stages before retiring the previous
bot.  The traffic decision lives in the publish record's
``ext["lossless_release"]`` blob and is consumed by the device connection
resolver (see :mod:`...lossless_release_routing`).

This mixin is intentionally conservative about existing behaviour:

* it is only entered when the upgrade draft explicitly asked for ``lossless``;
* it refuses providers that cannot scale (for example teclaw) with an explicit
  error rather than pretending a canary exists;
* the percentage stages are data, not hard-coded control flow, and the terminal
  stage is always 100%.
"""

from __future__ import annotations

import uuid

from agentclaw.community.core.service_bot.repository.models import (
    BotPublishRecord,
    PublishStatus,
)
from agentclaw.community.core.service_bot.services.lossless_release_routing import (
    LOSSLESS_RELEASE_KEY,
    STATE_NOT_APPLICABLE,
    STATE_READY,
    STATE_RELEASING,
    STATE_RETIRED,
    STATE_ROLLED_BACK,
    STATE_SWITCHED,
    STATE_SWITCHING,
    build_lossless_state,
    normalize_stages,
    public_state,
    utc_now_iso,
)
from agentclaw.community.core.service_bot.services.publish_flow.errors import (
    PublishFlowServiceError,
)
from agentclaw.community.core.service_bot.types import PublishStage
from agentclaw.community.log import get_logger

logger = get_logger()

_CANARY_CONTROL_STATES = (STATE_READY, STATE_SWITCHING, STATE_SWITCHED)


class LosslessReleaseMixin:
    """Start/advance/rollback/finalize a co-existing version release."""

    # ── entry from the normal release phase ────────────────────────────────

    def _should_use_lossless_release(self, publish_record: BotPublishRecord) -> bool:
        ext = publish_record.ext or {}
        state = ext.get(LOSSLESS_RELEASE_KEY)
        if not isinstance(state, dict) or not state.get("enabled"):
            return False
        # A lossless canary needs a previous live version to shift traffic from.
        return bool(publish_record.last_pub_id and publish_record.last_pub_id > 0)

    async def _execute_lossless_release(
        self,
        *,
        publish_record: BotPublishRecord,
        operator: str,
        migration_path: str,
        bot: dict,
        old_bot_uuid: str,
        old_binding_id: int,
    ):
        """Create the new version as a *new* bot and keep the old one serving."""
        publish_id = publish_record.id
        provider = self.device_provider(bot)
        if not self._provider_behaviors.resolve(provider).supports_scale:
            raise PublishFlowServiceError(
                "lossless release requires a provider that supports multiple "
                f"instances; provider={provider}"
            )

        # A retry after a failed deploy may leave the previous attempt's new bot
        # recorded in ``ext.binding.online`` (or the state's ``new_binding_id``).
        # Reclaim it before creating another so the failed attempt is not
        # orphaned (P2 review finding).
        self._reclaim_failed_attempt(
            publish_record,
            old_bot_uuid=old_bot_uuid,
            old_binding_id=old_binding_id,
            operator=operator,
        )

        target_count = self._resolve_lossless_device_count(publish_record)
        stages = normalize_stages(
            (publish_record.ext or {}).get(LOSSLESS_RELEASE_KEY, {}).get("stages")
        )
        seeded = build_lossless_state(
            stages=stages,
            old_binding_id=old_binding_id,
            old_bot_uuid=old_bot_uuid,
            device_count=target_count,
            canary_id=uuid.uuid4().hex,
        )
        seeded["state"] = STATE_RELEASING
        seeded["new_publish_id"] = publish_id

        def _seed(latest_ext: dict) -> None:
            latest_ext[LOSSLESS_RELEASE_KEY] = dict(seeded)

        self._mutate_and_update_ext(publish_id, _seed)
        logger.info(
            "[LosslessReleaseMixin] starting lossless release: publish_id=%s, "
            "old_bot_uuid=%s, old_binding_id=%s, device_count=%s, stages=%s",
            publish_id,
            old_bot_uuid,
            old_binding_id,
            target_count,
            stages,
        )

        # Reuse the existing first-release runner: it creates a fresh bot_uuid,
        # records the binding and advances the ONLINE stage in one crash-safe
        # operation.  The difference from a real first release is only that the
        # old bot is deliberately left alive.
        result = await self._release_runner.first_release(
            _online_spec(),
            publish_record,
            operator,
            migration_path,
            bot,
            device_count=target_count,
        )
        return result

    def _resolve_lossless_device_count(self, publish_record: BotPublishRecord) -> int:
        try:
            count = self._resolve_scale_target_count(publish_record)
        except PublishFlowServiceError:
            logger.info(
                "[LosslessReleaseMixin] no device_count configured for bot_id=%s; "
                "using 1",
                publish_record.source_bot_id,
            )
            count = 1
        return max(1, int(count))

    def _reclaim_failed_attempt(
        self,
        publish_record: BotPublishRecord,
        *,
        old_bot_uuid: str,
        old_binding_id: int,
        operator: str,
    ) -> None:
        """Best-effort reclaim of a new bot left by a failed prior attempt.

        A failed lossless deploy keeps ``ext.binding.online`` pointing at the
        partially created new bot (or the state's ``new_binding_id``). Without
        this, the retry creates another bot and overwrites that binding, leaving
        the first bot with no record referencing it.
        """
        ext = publish_record.ext or {}
        state = ext.get(LOSSLESS_RELEASE_KEY)
        leftover_binding_id: int | None = None
        if isinstance(state, dict) and state.get("new_binding_id"):
            leftover_binding_id = int(state["new_binding_id"])
        if leftover_binding_id is None:
            own_online = (ext.get("binding") or {}).get(PublishStage.ONLINE.value)
            if own_online and int(own_online) != int(old_binding_id):
                leftover_binding_id = int(own_online)
        if leftover_binding_id is None or leftover_binding_id == int(old_binding_id):
            return
        try:
            binding = self._publish_service.get_device_binding_by_id(
                leftover_binding_id
            )
        except Exception:  # a missing binding has nothing to reclaim
            binding = None
        leftover_bot_uuid = getattr(binding, "device_id", None) if binding else None
        if not leftover_bot_uuid or leftover_bot_uuid == old_bot_uuid:
            return
        try:
            destroy_publish_id = self._build_service.retire_superseded_bot(
                leftover_bot_uuid, operator=operator
            )
            self._release_binding(
                leftover_binding_id, destroy_publish_id=destroy_publish_id
            )
            logger.info(
                "[LosslessReleaseMixin] reclaimed failed attempt new version: "
                "publish_id=%s, bot_uuid=%s, binding_id=%s",
                getattr(publish_record, "id", None),
                leftover_bot_uuid,
                leftover_binding_id,
            )
        except Exception as exc:  # cleanup must not block the retry
            logger.warning(
                "[LosslessReleaseMixin] failed attempt reclaim failed: "
                "publish_id=%s, bot_uuid=%s, error=%s",
                getattr(publish_record, "id", None),
                leftover_bot_uuid,
                exc,
            )

    def _assert_control_allowed(
        self, record: BotPublishRecord, action: str
    ) -> None:
        """Refuse canary control once a newer publish is based on this record.

        A successor resolves this record's live side as its old target, so a
        rollback here could destroy that bot and a finalize could retire the
        other side. All control operations are refused while a successor (draft
        or published) or an ``UPGRADED`` marker exists.
        """
        status = getattr(record, "status", None)
        superseded = status in (
            PublishStatus.UPGRADED,
            PublishStatus.UPGRADED.value,
        )
        if not superseded:
            lookup = getattr(self._publish_service, "get_successor_publish", None)
            if lookup is not None:
                superseded = bool(lookup(record.id))
        if superseded:
            raise PublishFlowServiceError(
                f"lossless release {record.id} already has a newer publish based "
                f"on it; refusing to {action} a superseded release: "
                f"publish_id={record.id}"
            )

    # ── sync-success hook ──────────────────────────────────────────────────

    def mark_lossless_ready(self, ext: dict, publish_id: int) -> None:
        """Called by the progress-sync success handler before the ext is written.

        Records the new binding and flips the canary to ``ready`` with 0% traffic
        so the connection resolver keeps sending every caller to the still-live
        previous version until an operator explicitly advances the rollout.
        """
        state = ext.get(LOSSLESS_RELEASE_KEY)
        if not isinstance(state, dict) or not state.get("enabled"):
            return
        # A rollback/finalize that raced the deploy tail must win: never resurrect
        # a canary after an operator has already switched back or retired a side.
        if state.get("state") in (STATE_RETIRED, STATE_NOT_APPLICABLE):
            return
        binding_id = (ext.get("binding") or {}).get(PublishStage.ONLINE.value)
        if state.get("state") == STATE_ROLLED_BACK:
            # The operator rolled back while this version was still deploying.
            # The deploy can still land after the rollback, so record the new
            # side and retire it here instead of leaving an orphan (this hook is
            # the only place that sees the new binding once the deploy succeeds).
            cleanup_error = self._record_and_retire_new_version(
                state=state,
                binding_id=binding_id,
                operator=str(state.get("rolled_back_by") or "system"),
                publish_id=publish_id,
            )
            if cleanup_error:
                logger.warning(
                    "[LosslessReleaseMixin] rolled-back new version cleanup "
                    "failed after deploy: publish_id=%s error=%s",
                    publish_id,
                    cleanup_error,
                )
            return
        if not state.get("old_binding_id") or not binding_id:
            state["state"] = STATE_NOT_APPLICABLE
            state["updated_at"] = utc_now_iso()
            return
        binding = self._publish_service.get_device_binding_by_id(int(binding_id))
        if binding is None or not getattr(binding, "device_id", None):
            logger.warning(
                "[LosslessReleaseMixin] new online binding missing; canary stays "
                "in releasing state: publish_id=%s, binding_id=%s",
                publish_id,
                binding_id,
            )
            return
        state["new_binding_id"] = int(binding_id)
        state["new_bot_uuid"] = getattr(binding, "device_id", None)
        state["state"] = STATE_READY
        state["traffic_percent"] = 0
        state["stage_index"] = -1
        state["new_publish_id"] = publish_id
        state["updated_at"] = utc_now_iso()
        logger.info(
            "[LosslessReleaseMixin] new version ready: publish_id=%s, "
            "new_binding_id=%s, new_bot_uuid=%s",
            publish_id,
            binding_id,
            state.get("new_bot_uuid"),
        )

    # ── control API ────────────────────────────────────────────────────────

    def get_lossless_release(self, publish_id: int) -> dict:
        record, state = self._load_lossless_state(publish_id)
        payload = public_state({LOSSLESS_RELEASE_KEY: state})
        if payload is None:
            raise PublishFlowServiceError(
                f"publish {publish_id} is not a lossless release"
            )
        payload["publish_id"] = publish_id
        payload["publish_status"] = record.status
        payload["health"] = self._lossless_health_snapshot(record, state)
        return payload

    def advance_lossless_release(
        self,
        publish_id: int,
        *,
        operator: str,
        target_percent: int | None = None,
    ) -> dict:
        record, state = self._load_lossless_state(publish_id)
        self._assert_control_allowed(record, "advance")
        if state.get("state") not in _CANARY_CONTROL_STATES:
            raise PublishFlowServiceError(
                f"lossless release is not switchable in state "
                f"{state.get('state')!r}: publish_id={publish_id}"
            )

        health = self._lossless_health_snapshot(record, state)
        if not health.get("healthy"):
            raise PublishFlowServiceError(
                "new version instances are not all healthy yet; refusing to "
                f"shift traffic: publish_id={publish_id}, health={health}"
            )

        stages = normalize_stages(state.get("stages"))
        current = int(state.get("traffic_percent") or 0)
        if target_percent is None:
            candidates = [value for value in stages if value > current]
            if not candidates:
                raise PublishFlowServiceError(
                    f"lossless release already at terminal traffic stage: "
                    f"publish_id={publish_id}, percent={current}"
                )
            target = candidates[0]
        else:
            target = int(target_percent)
            if target <= current or target > 100:
                raise PublishFlowServiceError(
                    f"invalid lossless target percent {target} (current {current})"
                )
            # The first shift must land on the first configured stage so a
            # caller cannot jump 0% -> 100% and bypass every observation point
            # (P3 review finding). Later explicit targets are operator choice.
            if current <= 0 and target != stages[0]:
                raise PublishFlowServiceError(
                    "the first lossless traffic shift must land on the first "
                    f"configured stage {stages[0]}% before skipping ahead: "
                    f"publish_id={publish_id}, target={target}"
                )

        def _advance(latest_ext: dict) -> None:
            latest = latest_ext.setdefault(LOSSLESS_RELEASE_KEY, {})
            # Re-check against the *latest* ext: a rollback/finalize can land
            # between our read above and this write. Without this guard the
            # stale advance would overwrite ``rolled_back`` with ``switching``
            # and resurrect a canary the operator already switched away from,
            # so rollback/finalize must win any such race.
            if latest.get("state") not in _CANARY_CONTROL_STATES:
                raise PublishFlowServiceError(
                    "lossless release changed state concurrently; refusing to "
                    f"advance: publish_id={publish_id}, "
                    f"state={latest.get('state')!r}"
                )
            latest["traffic_percent"] = target
            latest["stage_index"] = _stage_index(stages, target)
            latest["state"] = STATE_SWITCHED if target >= 100 else STATE_SWITCHING
            latest["updated_at"] = utc_now_iso()
            latest.setdefault("history", []).append(
                {
                    "percent": target,
                    "at": latest["updated_at"],
                    "operator": operator,
                }
            )

        updated = self._mutate_and_update_ext(publish_id, _advance)
        logger.info(
            "[LosslessReleaseMixin] traffic advanced: publish_id=%s, "
            "percent=%s, operator=%s",
            publish_id,
            target,
            operator,
        )
        payload = public_state(updated) or {}
        payload["publish_id"] = publish_id
        payload["health"] = health
        return payload

    def rollback_lossless_release(self, publish_id: int, *, operator: str) -> dict:
        record, state = self._load_lossless_state(publish_id)
        self._assert_control_allowed(record, "roll back")
        if state.get("state") == STATE_RETIRED:
            raise PublishFlowServiceError(
                f"lossless release already retired the previous version: "
                f"publish_id={publish_id}"
            )
        if state.get("state") not in _CANARY_CONTROL_STATES + (STATE_RELEASING,):
            raise PublishFlowServiceError(
                f"lossless release cannot roll back in state "
                f"{state.get('state')!r}: publish_id={publish_id}"
            )

        # Discover the new side before writing. During ``releasing`` the
        # ``new_*`` fields are not populated yet, but the release runner has
        # already written ``ext.binding.online`` for the partially-created bot;
        # without this lookup a rollback in that state orphans it.
        new_bot_uuid = state.get("new_bot_uuid")
        new_binding_id = state.get("new_binding_id")
        if not new_bot_uuid or not new_binding_id:
            candidate_binding_id = (record.ext or {}).get("binding", {}).get(
                PublishStage.ONLINE.value
            )
            if candidate_binding_id:
                candidate = self._publish_service.get_device_binding_by_id(
                    int(candidate_binding_id)
                )
                if candidate and getattr(candidate, "device_id", None):
                    new_bot_uuid = candidate.device_id
                    new_binding_id = int(candidate_binding_id)

        # Traffic first: the previous version is still alive by construction, so
        # this is the second-level safety switch the AC asks for.
        def _rollback(latest_ext: dict) -> None:
            latest = latest_ext.setdefault(LOSSLESS_RELEASE_KEY, {})
            # A finalize/rollback that landed between our read and this write
            # must win: never overwrite a terminal state (P2 review finding).
            if latest.get("state") not in _CANARY_CONTROL_STATES + (
                STATE_RELEASING,
            ):
                raise PublishFlowServiceError(
                    "lossless release changed state concurrently; refusing to "
                    f"roll back: publish_id={publish_id}, "
                    f"state={latest.get('state')!r}"
                )
            if new_binding_id:
                latest["new_binding_id"] = new_binding_id
            if new_bot_uuid:
                latest["new_bot_uuid"] = new_bot_uuid
            latest["traffic_percent"] = 0
            latest["state"] = STATE_ROLLED_BACK
            latest["rolled_back_at"] = utc_now_iso()
            latest["updated_at"] = latest["rolled_back_at"]
            latest["rolled_back_by"] = operator

        updated = self._mutate_and_update_ext(publish_id, _rollback)

        cleanup_error = None
        if new_bot_uuid:
            try:
                destroy_publish_id = self._build_service.retire_superseded_bot(
                    new_bot_uuid, operator=operator
                )
                if new_binding_id:
                    self._release_binding(
                        int(new_binding_id), destroy_publish_id=destroy_publish_id
                    )
            except Exception as exc:  # cleanup must not fail the rollback
                cleanup_error = str(exc)
                logger.warning(
                    "[LosslessReleaseMixin] rollback traffic switched but new "
                    "version cleanup failed: publish_id=%s error=%s",
                    publish_id,
                    exc,
                )

        payload = public_state(updated) or {}
        payload["publish_id"] = publish_id
        payload["cleanup_error"] = cleanup_error
        return payload

    def _record_and_retire_new_version(
        self,
        *,
        state: dict,
        binding_id: int | None,
        operator: str,
        publish_id: int,
    ) -> str | None:
        """Record the new version's binding/bot and best-effort retire it.

        Used when a rollback raced the deploy tail: traffic already points back
        at the old bot, so the newly-landed version must be cleaned up rather
        than left as an orphan. Returns a cleanup error message or ``None``.
        """
        if not binding_id:
            return None
        binding = self._publish_service.get_device_binding_by_id(int(binding_id))
        new_bot_uuid = getattr(binding, "device_id", None) if binding else None
        state["new_binding_id"] = int(binding_id)
        state["updated_at"] = utc_now_iso()
        if not new_bot_uuid:
            return None
        state["new_bot_uuid"] = new_bot_uuid
        try:
            destroy_publish_id = self._build_service.retire_superseded_bot(
                new_bot_uuid, operator=operator
            )
            self._release_binding(int(binding_id), destroy_publish_id=destroy_publish_id)
        except Exception as exc:  # cleanup must not fail the rollback
            logger.warning(
                "[LosslessReleaseMixin] rollback traffic switched but new "
                "version cleanup failed: publish_id=%s error=%s",
                publish_id,
                exc,
            )
            return str(exc)
        return None

    def finalize_lossless_release(self, publish_id: int, *, operator: str) -> dict:
        record, state = self._load_lossless_state(publish_id)
        if state.get("state") == STATE_RETIRED:
            # A prior finalize may have committed ``retired`` but failed the
            # best-effort old-version cleanup; retry that cleanup if needed.
            if state.get("retire_error") and not state.get("old_destroy_publish_id"):
                state = self._retire_old_side(publish_id, state, operator=operator)
                return self._finalize_payload(publish_id, state)
            return self.get_lossless_release(publish_id)
        self._assert_control_allowed(record, "finalize")
        if (
            state.get("state") != STATE_SWITCHED
            or int(state.get("traffic_percent") or 0) < 100
        ):
            raise PublishFlowServiceError(
                "lossless release can only be finalized after traffic reaches "
                f"100%: publish_id={publish_id}, percent="
                f"{state.get('traffic_percent')}"
            )

        def _retire(latest_ext: dict) -> None:
            latest = latest_ext.setdefault(LOSSLESS_RELEASE_KEY, {})
            # Re-check against the latest ext so a concurrent rollback wins
            # instead of both sides being destroyed (P2 review finding).
            if (
                latest.get("state") != STATE_SWITCHED
                or int(latest.get("traffic_percent") or 0) < 100
            ):
                raise PublishFlowServiceError(
                    "lossless release changed state concurrently; refusing to "
                    f"finalize: publish_id={publish_id}, "
                    f"state={latest.get('state')!r}, "
                    f"percent={latest.get('traffic_percent')}"
                )
            latest["state"] = STATE_RETIRED
            latest["traffic_percent"] = 100
            latest["stage_index"] = len(latest.get("stages") or []) - 1
            latest["retired_at"] = utc_now_iso()
            latest["updated_at"] = latest["retired_at"]
            latest["retired_by"] = operator
            latest.pop("old_destroy_publish_id", None)
            latest.pop("retire_error", None)

        # Commit the terminal state *before* the destructive cleanup: a
        # concurrent rollback now loses its CAS instead of destroying the other
        # side too (P2 review finding).
        self._mutate_and_update_ext(publish_id, _retire)
        updated_state = self._retire_old_side(publish_id, state, operator=operator)
        logger.info(
            "[LosslessReleaseMixin] previous version retired: publish_id=%s, "
            "old_bot_uuid=%s, operator=%s",
            publish_id,
            state.get("old_bot_uuid"),
            operator,
        )
        return self._finalize_payload(publish_id, updated_state)

    def _retire_old_side(
        self, publish_id: int, state: dict, *, operator: str
    ) -> dict:
        """Best-effort destroy of the old version after the terminal CAS.

        Cleanup failures are recorded on the state (``retire_error``) rather than
        raised: traffic already points at the new version and the old bot is no
        longer serving. A later idempotent finalize retries the cleanup.
        """
        old_bot_uuid = state.get("old_bot_uuid")
        old_binding_id = state.get("old_binding_id")
        destroy_publish_id = None
        retire_error = None
        if old_bot_uuid:
            try:
                destroy_publish_id = self._build_service.retire_superseded_bot(
                    old_bot_uuid, operator=operator
                )
                if old_binding_id:
                    self._release_binding(
                        int(old_binding_id), destroy_publish_id=destroy_publish_id
                    )
            except Exception as exc:  # cleanup is best-effort; traffic is final
                retire_error = str(exc)
                logger.warning(
                    "[LosslessReleaseMixin] finalize retired traffic but old "
                    "version cleanup failed: publish_id=%s error=%s",
                    publish_id,
                    exc,
                )

        def _record(latest_ext: dict) -> None:
            latest = latest_ext.setdefault(LOSSLESS_RELEASE_KEY, {})
            if latest.get("state") == STATE_RETIRED:
                latest["old_destroy_publish_id"] = destroy_publish_id
                if retire_error:
                    latest["retire_error"] = retire_error
                else:
                    latest.pop("retire_error", None)
                latest["updated_at"] = utc_now_iso()

        updated_ext = self._mutate_and_update_ext(publish_id, _record)
        updated_state = updated_ext.get(LOSSLESS_RELEASE_KEY)
        if isinstance(updated_state, dict):
            return dict(updated_state)
        return state

    def _finalize_payload(self, publish_id: int, state: dict) -> dict:
        payload = public_state({LOSSLESS_RELEASE_KEY: state}) or {}
        payload["publish_id"] = publish_id
        return payload

    # ── helpers ────────────────────────────────────────────────────────────

    def _load_lossless_state(self, publish_id: int) -> tuple[BotPublishRecord, dict]:
        from agentclaw.community.core.service_bot.services.bot_publish_service import (
            PublishNotFoundError,
        )

        record = self.get_publish_record(publish_id)
        if record is None:
            raise PublishNotFoundError(f"Publish order not found: {publish_id}")
        state = (record.ext or {}).get(LOSSLESS_RELEASE_KEY)
        if not isinstance(state, dict) or not state.get("enabled"):
            raise PublishFlowServiceError(
                f"publish {publish_id} is not a lossless release"
            )
        return record, dict(state)

    def _lossless_health_snapshot(
        self, publish_record: BotPublishRecord, state: dict
    ) -> dict:
        new_bot_uuid = state.get("new_bot_uuid")
        expected = int(state.get("device_count") or 1)
        if not new_bot_uuid:
            return {
                "healthy": False,
                "reason": "new version bot has not been created yet",
                "device_count": 0,
                "expected": expected,
            }
        try:
            owner_id = self._get_owner_id(publish_record)
            bot = self._bot_service.get_bot_by_address(
                bot_id=publish_record.source_bot_id,
                user_id=owner_id,
                source_bot_pk=publish_record.source_bot_pk,
            )
            detail = self._baas_service.get_bot(
                new_bot_uuid,
                health_check=True,
                engine_type=(bot or {}).get("active_engine") or "",
            )
        except Exception as exc:
            return {
                "healthy": False,
                "reason": f"health query failed: {exc}",
                "device_count": 0,
                "expected": expected,
            }

        devices = list((detail or {}).get("devices") or [])
        statuses = [
            _device_health(device.get("status"), device.get("health"))
            for device in devices
        ]
        healthy = (
            bool(devices)
            and len(devices) >= expected
            and all(status == "ACTIVE" for status in statuses)
        )
        return {
            "healthy": healthy,
            "reason": None if healthy else "not all instances are ACTIVE",
            "device_count": len(devices),
            "expected": expected,
            "health_statuses": statuses,
        }


def _device_health(status: str | None, health: str | None) -> str:
    """Mirror ``InstanceHealthStatus.from_baas_fields`` without importing the
    device service (avoids a service_bot -> devices import cycle)."""
    if status and status.upper() in ("PENDING", "UPDATING"):
        return "RESTARTING"
    if health == "true":
        return "ACTIVE"
    if health == "false":
        return "ABNORMAL"
    return "UNKNOWN"


def _stage_index(stages: list[int], target: int) -> int:
    if target in stages:
        return stages.index(target)
    return sum(1 for value in stages if value <= target) - 1


def _online_spec():
    # Imported lazily: release_stage imports this package's sibling modules and
    # a module-level import would create a cycle through publish_flow_service.
    from agentclaw.community.core.service_bot.services.publish_flow.release_stage import (
        ONLINE_SPEC,
    )

    return ONLINE_SPEC
