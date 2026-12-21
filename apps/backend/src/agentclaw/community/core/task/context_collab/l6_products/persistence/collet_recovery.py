"""Durable Event-ledger adapter for long-running Stage recovery."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from sqlalchemy import exists

from ...errors import ContextCollabValidationError as Invalid
from ...g1_secure_govern.actor_context import current_actor_context
from ...g2_keep_reliable_live.harness.contracts import (
    HARNESS_ACTOR,
    RecoveryAssessment,
    RecoveryFollowup,
    RecoveryIntervention,
    RecoveryProbe,
    RecoveryScanBatch,
    RecoveryTarget,
)
from ...g2_keep_reliable_live.harness.recovery import (
    HealthVerdict,
    INCONCLUSIVE_RECHECK_DELAY,
    INTERVENTION_FOLLOWUP_DELAY,
    RECOVERY_SCAN_AGE,
    SessionCheckpoint,
    recovery_scan_due,
)
from ...l4_context_primitives.product_status import StatusEnum as S
from ..product_profile_service.snapshot_codec import canonical, load
from .product_relational_models import (
    ColletRolloutRow,
    ColletRow,
    EventRow,
    StageRolloutRow,
)
from .product_relational_repository import SqlProductBusinessRepository
from .runtime_event_writer import append_stage_event, product_stopped
from .runtime_provider_routes import read_provider_routes

_BEIJING = timezone(timedelta(hours=8))
_PROBE_LEASE = timedelta(minutes=4)
_FOLLOWUP_LEASE = timedelta(minutes=4)
_HEALTH_COOLDOWN = timedelta(minutes=15)
_MAX_BLOCK_REASON = 500
_SCHEMA = "product-harness-recovery@1"
_PREFIX = "product_runtime.harness.recovery."
_PROBE_CLAIMED = _PREFIX + "health_probe_claimed"
_HEALTH_CHECKED = _PREFIX + "health_checked"
_INTERVENTION = _PREFIX + "intervention"
_INTERVENTION_RESULT = _PREFIX + "intervention_result"
_FOLLOWUP_CLAIMED = _PREFIX + "followup_claimed"
_FOLLOWUP_CHECKED = _PREFIX + "followup_checked"
_RECOVERED = _PREFIX + "recovered"
_BLOCKED = _PREFIX + "blocked"

_STATE_ENTRY_KINDS = (
    "product_runtime.stage.dispatched",
    "product_runtime.stage.resumed",
)
_STAGE_PROGRESS_KIND = "product_runtime.stage.progress"

_ANOMALOUS = {
    HealthVerdict.STALLED_RECOVERABLE.value,
    HealthVerdict.STALLED_NEEDS_REPLAN.value,
    HealthVerdict.SESSION_FINISHED_STAGE_RUNNING.value,
}


def _instant(event: EventRow) -> datetime:
    value = event.gmt_create
    if value.tzinfo is None:
        value = value.replace(tzinfo=_BEIJING)
    return value.astimezone(timezone.utc)


def _event_id(kind: str, *parts: object) -> str:
    encoded = canonical({"kind": kind, "parts": [str(part) for part in parts]})
    return "product-recovery-v1:" + sha256(encoded.encode()).hexdigest()


def _checkpoint(value: dict) -> SessionCheckpoint:
    return SessionCheckpoint(
        run_id=value.get("run_id"),
        runtime_state=value.get("runtime_state"),
        last_event_seq=value.get("last_event_seq"),
        message_digest=str(value.get("message_digest") or ""),
        work_message_count=int(value.get("work_message_count") or 0),
    )


def _logical_key(stage: StageRolloutRow) -> str:
    return (stage.node_key or stage.name).strip()[:512]


def _events(repo, session, axes, root, kinds: tuple[str, ...] | None = None):
    query = repo._query(session, EventRow, axes).filter_by(
        collab_context_id=root.collab_context_id
    )
    if kinds:
        query = query.filter(EventRow.event_kind.in_(kinds))
    return query


def _payload(event: EventRow) -> dict:
    value = load(event.payload)
    if type(value) is not dict:
        raise Invalid("invalid harness recovery audit")
    return value


def _latest_for(
    repo, session, axes, root, kind: str, key: str, value: object
) -> EventRow | None:
    for event in (
        _events(repo, session, axes, root, (kind,)).order_by(EventRow.id.desc()).all()
    ):
        if _payload(event).get(key) == value:
            return event
    return None


def has_active_recovery_incident(session, repo, axes, root) -> bool:
    """Suppress legacy nudges while the smarter incident owns recovery."""

    interventions = _events(repo, session, axes, root, (_INTERVENTION,)).all()
    if not interventions:
        return False
    closed = {
        _payload(event).get("incident_id")
        for event in _events(repo, session, axes, root, (_RECOVERED, _BLOCKED)).all()
    }
    return any(
        _payload(event).get("incident_id") not in closed for event in interventions
    )


class SqlColletRecoveryRepository:
    def __init__(self, repository: SqlProductBusinessRepository) -> None:
        self._repository = repository

    @staticmethod
    def _check_actor() -> None:
        if current_actor_context() != HARNESS_ACTOR:
            raise Invalid("harness recovery storage requires its trusted entrypoint")

    def _root(self, session, axes, collet_id: int, *, lock: bool = False):
        query = self._repository._query(session, ColletRow, axes).filter_by(
            id=collet_id
        )
        return (query.with_for_update() if lock else query).one_or_none()

    def _target(
        self,
        session,
        axes,
        root,
        now: datetime,
        *,
        stage_key: str | None = None,
        require_due: bool = True,
    ) -> RecoveryTarget | None:
        repo = self._repository
        if (
            root.current_rollout_id is None
            or root.status != S.RUNNING.value
            or product_stopped(session, axes, root)
        ):
            return None
        rollout = (
            repo._query(session, ColletRolloutRow, axes)
            .filter_by(id=root.current_rollout_id, collet_id=root.id)
            .one_or_none()
        )
        if rollout is None or rollout.status != S.RUNNING.value:
            return None
        stages = (
            repo._query(session, StageRolloutRow, axes)
            .filter_by(collet_rollout_id=rollout.id, status=S.RUNNING.value)
            .order_by(StageRolloutRow.id.desc())
            .all()
        )
        if stage_key is not None:
            stages = [stage for stage in stages if _logical_key(stage) == stage_key]
        if not stages:
            return None
        stage = stages[0]
        state = (
            repo._query(session, EventRow, axes)
            .filter_by(
                collab_context_id=root.collab_context_id,
                collet_rollout_id=rollout.id,
                collet_stage_rollout_id=stage.id,
            )
            .filter(EventRow.event_kind.in_(_STATE_ENTRY_KINDS))
            .order_by(EventRow.id.desc())
            .first()
        )
        if state is None:
            raise Invalid("recovery requires a Stage state-entry audit")
        entered = _instant(state)
        if require_due and not recovery_scan_due(now, entered):
            return None
        route = read_provider_routes(session, axes, root, [stage]).get(stage.id)
        if route is None:
            raise Invalid("recovery target has no trustworthy delivery route")
        return RecoveryTarget(
            collet_id=root.id,
            rollout_id=rollout.id,
            stage_id=stage.id,
            stage_key=_logical_key(stage),
            stage_name=stage.name,
            state_entry_id=state.event_id,
            state_entered_at=entered,
            route=route,
        )

    def _append(
        self,
        session,
        axes,
        root,
        kind: str,
        event_id: str,
        payload: dict,
        now: datetime,
        *,
        rollout_id: int | None = None,
        stage_id: int | None = None,
        parent_event: str | None = None,
    ) -> None:
        session.add(
            EventRow(
                **axes,
                collab_context_id=root.collab_context_id,
                event_id=event_id,
                event_kind=kind,
                collet_rollout_id=rollout_id,
                collet_stage_rollout_id=stage_id,
                actor_ref=canonical(HARNESS_ACTOR.actor.to_dict()),
                visibility="private",
                payload=canonical({"schema": _SCHEMA, **payload}),
                parent_event=parent_event,
                occurred_at=now,
                gmt_create=now,
                gmt_modified=now,
            )
        )

    def _recent_health(self, session, axes, root, target, now) -> bool:
        event = _latest_for(
            self._repository,
            session,
            axes,
            root,
            _HEALTH_CHECKED,
            "stage_key",
            target.stage_key,
        )
        if event is None:
            return False
        data = _payload(event)
        cooldown = (
            INCONCLUSIVE_RECHECK_DELAY
            if data.get("verdict") == HealthVerdict.INCONCLUSIVE.value
            else _HEALTH_COOLDOWN
        )
        return now - _instant(event) < cooldown

    def scan_recovery(
        self, after_id: int, limit: int, now: datetime
    ) -> RecoveryScanBatch:
        self._check_actor()
        repo = self._repository
        axes = repo._axes()
        targets = []
        with repo._transaction() as session:
            stage = StageRolloutRow.__table__.alias("recovery_stage")
            newer_stage = StageRolloutRow.__table__.alias("recovery_newer_stage")
            state_entry = EventRow.__table__.alias("recovery_state_entry")
            newer_state_entry = EventRow.__table__.alias("recovery_newer_state_entry")
            scope = (
                ColletRolloutRow.avernet_tenant == axes["avernet_tenant"],
                ColletRolloutRow.env == axes["env"],
                stage.c.avernet_tenant == axes["avernet_tenant"],
                stage.c.env == axes["env"],
                state_entry.c.avernet_tenant == axes["avernet_tenant"],
                state_entry.c.env == axes["env"],
            )
            roots = (
                repo._query(session, ColletRow, axes)
                .join(
                    ColletRolloutRow,
                    (ColletRolloutRow.id == ColletRow.current_rollout_id)
                    & (ColletRolloutRow.collet_id == ColletRow.id),
                )
                .join(stage, stage.c.collet_rollout_id == ColletRolloutRow.id)
                .join(
                    state_entry,
                    (state_entry.c.collab_context_id == ColletRow.collab_context_id)
                    & (state_entry.c.collet_rollout_id == ColletRolloutRow.id)
                    & (state_entry.c.collet_stage_rollout_id == stage.c.id)
                    & (state_entry.c.event_kind.in_(_STATE_ENTRY_KINDS)),
                )
                .filter(
                    ColletRow.product_profile_id.isnot(None),
                    ColletRow.execution_engine.is_(None),
                    ColletRow.current_rollout_id.isnot(None),
                    ColletRow.status == S.RUNNING.value,
                    ColletRolloutRow.status == S.RUNNING.value,
                    stage.c.status == S.RUNNING.value,
                    ColletRow.id > after_id,
                    state_entry.c.gmt_create < now - RECOVERY_SCAN_AGE,
                    *scope,
                    ~exists().where(
                        newer_stage.c.avernet_tenant == axes["avernet_tenant"],
                        newer_stage.c.env == axes["env"],
                        newer_stage.c.collet_rollout_id == ColletRolloutRow.id,
                        newer_stage.c.status == S.RUNNING.value,
                        newer_stage.c.id > stage.c.id,
                    ),
                    ~exists().where(
                        newer_state_entry.c.avernet_tenant == axes["avernet_tenant"],
                        newer_state_entry.c.env == axes["env"],
                        newer_state_entry.c.collab_context_id
                        == ColletRow.collab_context_id,
                        newer_state_entry.c.collet_rollout_id == ColletRolloutRow.id,
                        newer_state_entry.c.collet_stage_rollout_id == stage.c.id,
                        newer_state_entry.c.event_kind.in_(_STATE_ENTRY_KINDS),
                        newer_state_entry.c.id > state_entry.c.id,
                    ),
                )
                .order_by(ColletRow.id)
                .limit(limit)
                .all()
            )
            for root in roots:
                target = self._target(session, axes, root, now)
                if target is None or has_active_recovery_incident(
                    session, repo, axes, root
                ):
                    continue
                if self._recent_health(session, axes, root, target, now):
                    continue
                targets.append(target)
            next_after_id = roots[-1].id if len(roots) == limit else 0
        return RecoveryScanBatch(tuple(targets), next_after_id)

    def claim_probe(
        self, target: RecoveryTarget, now: datetime
    ) -> RecoveryProbe | None:
        self._check_actor()
        repo = self._repository
        axes = repo._axes()
        with repo._transaction(write=True) as session:
            root = self._root(session, axes, target.collet_id, lock=True)
            if root is None:
                return None
            current = self._target(session, axes, root, now)
            if current != target or has_active_recovery_incident(
                session, repo, axes, root
            ):
                return None
            if self._recent_health(session, axes, root, target, now):
                return None
            latest = _latest_for(
                repo, session, axes, root, _PROBE_CLAIMED, "stage_key", target.stage_key
            )
            if latest is not None:
                data = _payload(latest)
                completed = _latest_for(
                    repo,
                    session,
                    axes,
                    root,
                    _HEALTH_CHECKED,
                    "claim_id",
                    latest.event_id,
                )
                lease_until = datetime.fromisoformat(data["lease_until"])
                if completed is None and lease_until > now:
                    return None
            claim_id = _event_id("probe", target.collet_id, target.state_entry_id, now)
            self._append(
                session,
                axes,
                root,
                _PROBE_CLAIMED,
                claim_id,
                {
                    "claim_id": claim_id,
                    "stage_key": target.stage_key,
                    "state_entry_id": target.state_entry_id,
                    "lease_until": (now + _PROBE_LEASE).isoformat(),
                },
                now,
                rollout_id=target.rollout_id,
                stage_id=target.stage_id,
            )
            session.flush()
            return RecoveryProbe(claim_id, target)

    def _new_intervention(
        self,
        session,
        axes,
        root,
        target: RecoveryTarget,
        incident_id: str,
        attempt: int,
        baseline: SessionCheckpoint,
        now: datetime,
    ) -> RecoveryIntervention:
        intervention_id = _event_id("intervention", incident_id, attempt)
        action_id = _event_id("action", incident_id, attempt)
        due_at = now + INTERVENTION_FOLLOWUP_DELAY
        intervention = RecoveryIntervention(
            incident_id,
            intervention_id,
            action_id,
            attempt,
            target,
            baseline,
            due_at,
        )
        self._append(
            session,
            axes,
            root,
            _INTERVENTION,
            intervention_id,
            {
                "incident_id": incident_id,
                "intervention_id": intervention_id,
                "action_id": action_id,
                "attempt": attempt,
                "stage_key": target.stage_key,
                "stage_name": target.stage_name,
                "baseline": asdict(baseline),
                "followup_due_at": due_at.isoformat(),
            },
            now,
            rollout_id=target.rollout_id,
            stage_id=target.stage_id,
        )
        return intervention

    def finish_probe(
        self,
        probe: RecoveryProbe,
        assessment: RecoveryAssessment,
        checkpoint: SessionCheckpoint,
        now: datetime,
    ) -> RecoveryIntervention | None:
        self._check_actor()
        try:
            HealthVerdict(assessment.verdict)
        except ValueError as exc:
            raise Invalid("invalid recovery health verdict") from exc
        repo = self._repository
        axes = repo._axes()
        with repo._transaction(write=True) as session:
            root = self._root(session, axes, probe.target.collet_id, lock=True)
            if root is None:
                return None
            latest = _latest_for(
                repo,
                session,
                axes,
                root,
                _PROBE_CLAIMED,
                "stage_key",
                probe.target.stage_key,
            )
            if latest is None or latest.event_id != probe.claim_id:
                return None
            if _latest_for(
                repo, session, axes, root, _HEALTH_CHECKED, "claim_id", probe.claim_id
            ):
                return None
            current = self._target(session, axes, root, now)
            stale = current != probe.target
            checked_id = _event_id("health", probe.claim_id)
            self._append(
                session,
                axes,
                root,
                _HEALTH_CHECKED,
                checked_id,
                {
                    "claim_id": probe.claim_id,
                    "stage_key": probe.target.stage_key,
                    "verdict": assessment.verdict,
                    "reason": assessment.reason[:_MAX_BLOCK_REASON],
                    "checkpoint": asdict(checkpoint),
                    "stale": stale,
                },
                now,
                rollout_id=probe.target.rollout_id,
                stage_id=probe.target.stage_id,
                parent_event=probe.claim_id,
            )
            if stale or assessment.verdict not in _ANOMALOUS:
                return None
            incident_id = _event_id(
                "incident",
                probe.target.collet_id,
                probe.target.stage_key,
                probe.target.state_entry_id,
            )
            return self._new_intervention(
                session,
                axes,
                root,
                probe.target,
                incident_id,
                1,
                checkpoint,
                now,
            )

    def _latest_followup_state(self, session, axes, root, intervention_id: str):
        return _latest_for(
            self._repository,
            session,
            axes,
            root,
            _FOLLOWUP_CHECKED,
            "intervention_id",
            intervention_id,
        )

    def _has_stage_progress_after(self, session, axes, root, event: EventRow) -> bool:
        return (
            self._repository._query(session, EventRow, axes)
            .filter(
                EventRow.collab_context_id == root.collab_context_id,
                EventRow.event_kind == _STAGE_PROGRESS_KIND,
                EventRow.id > event.id,
            )
            .first()
            is not None
        )

    def claim_due_followups(self, now: datetime, limit: int) -> list[RecoveryFollowup]:
        self._check_actor()
        repo = self._repository
        axes = repo._axes()
        claimed: list[RecoveryFollowup] = []
        with repo._transaction(write=True) as session:
            interventions = (
                repo._query(session, EventRow, axes)
                .filter(EventRow.event_kind == _INTERVENTION)
                .order_by(EventRow.id.desc())
                .limit(min(1000, max(limit * 20, limit)))
                .all()
            )
            newest_by_incident: dict[str, EventRow] = {}
            for event in interventions:
                incident_id = str(_payload(event).get("incident_id") or "")
                newest_by_incident.setdefault(incident_id, event)
            for incident_id, event in newest_by_incident.items():
                if len(claimed) >= limit:
                    break
                data = _payload(event)
                root = (
                    repo._query(session, ColletRow, axes)
                    .filter_by(collab_context_id=event.collab_context_id)
                    .with_for_update()
                    .one_or_none()
                )
                if root is None:
                    continue
                if _latest_for(
                    repo, session, axes, root, _RECOVERED, "incident_id", incident_id
                ) or _latest_for(
                    repo, session, axes, root, _BLOCKED, "incident_id", incident_id
                ):
                    continue
                followup_state = self._latest_followup_state(
                    session, axes, root, event.event_id
                )
                if followup_state is None:
                    result = _latest_for(
                        repo,
                        session,
                        axes,
                        root,
                        _INTERVENTION_RESULT,
                        "intervention_id",
                        event.event_id,
                    )
                    schedule = _payload(result) if result is not None else data
                    due_at = datetime.fromisoformat(schedule["followup_due_at"])
                else:
                    followup_data = _payload(followup_state)
                    if followup_data.get("outcome") != "recheck":
                        continue
                    due_at = datetime.fromisoformat(followup_data["next_due_at"])
                if due_at > now:
                    continue
                latest_claim = _latest_for(
                    repo,
                    session,
                    axes,
                    root,
                    _FOLLOWUP_CLAIMED,
                    "intervention_id",
                    event.event_id,
                )
                if latest_claim is not None:
                    claim_data = _payload(latest_claim)
                    completed = _latest_for(
                        repo,
                        session,
                        axes,
                        root,
                        _FOLLOWUP_CHECKED,
                        "claim_id",
                        latest_claim.event_id,
                    )
                    if (
                        completed is None
                        and datetime.fromisoformat(claim_data["lease_until"]) > now
                    ):
                        continue
                claim_id = _event_id("followup-claim", event.event_id, now)
                target = self._target(
                    session,
                    axes,
                    root,
                    now,
                    stage_key=str(data["stage_key"]),
                    require_due=False,
                )
                stage_progressed = target is None or self._has_stage_progress_after(
                    session, axes, root, event
                )
                self._append(
                    session,
                    axes,
                    root,
                    _FOLLOWUP_CLAIMED,
                    claim_id,
                    {
                        "claim_id": claim_id,
                        "incident_id": incident_id,
                        "intervention_id": event.event_id,
                        "attempt": int(data["attempt"]),
                        "lease_until": (now + _FOLLOWUP_LEASE).isoformat(),
                    },
                    now,
                    rollout_id=target.rollout_id if target else event.collet_rollout_id,
                    stage_id=target.stage_id
                    if target
                    else event.collet_stage_rollout_id,
                    parent_event=event.event_id,
                )
                claimed.append(
                    RecoveryFollowup(
                        root.id,
                        incident_id,
                        event.event_id,
                        int(data["attempt"]),
                        claim_id,
                        _checkpoint(data["baseline"]),
                        target,
                        stage_progressed,
                    )
                )
            session.flush()
        return claimed

    def finish_followup(
        self,
        followup: RecoveryFollowup,
        assessment: RecoveryAssessment,
        checkpoint: SessionCheckpoint,
        decision: str,
        now: datetime,
    ) -> RecoveryIntervention | None:
        self._check_actor()
        if decision not in {"recovered", "retry", "recheck", "block"}:
            raise Invalid("invalid recovery followup decision")
        repo = self._repository
        axes = repo._axes()
        with repo._transaction(write=True) as session:
            root = self._root(session, axes, followup.collet_id, lock=True)
            if root is None:
                return None
            latest_claim = _latest_for(
                repo,
                session,
                axes,
                root,
                _FOLLOWUP_CLAIMED,
                "intervention_id",
                followup.intervention_id,
            )
            if latest_claim is None or latest_claim.event_id != followup.claim_id:
                return None
            if _latest_for(
                repo,
                session,
                axes,
                root,
                _FOLLOWUP_CHECKED,
                "claim_id",
                followup.claim_id,
            ):
                return None
            stage_key = (
                followup.target.stage_key
                if followup.target is not None
                else str(
                    _payload(
                        _latest_for(
                            repo,
                            session,
                            axes,
                            root,
                            _INTERVENTION,
                            "intervention_id",
                            followup.intervention_id,
                        )
                    )["stage_key"]
                )
            )
            current = self._target(
                session,
                axes,
                root,
                now,
                stage_key=stage_key,
                require_due=False,
            )
            if current is None:
                decision = "recovered"
                assessment = RecoveryAssessment(
                    HealthVerdict.HEALTHY_PROGRESSING.value, "stage_progressed"
                )
            checked_id = _event_id("followup-checked", followup.claim_id)
            payload = {
                "claim_id": followup.claim_id,
                "incident_id": followup.incident_id,
                "intervention_id": followup.intervention_id,
                "attempt": followup.attempt,
                "outcome": decision,
                "verdict": assessment.verdict,
                "reason": assessment.reason[:_MAX_BLOCK_REASON],
                "checkpoint": asdict(checkpoint),
            }
            if decision == "recheck":
                payload["next_due_at"] = (now + INCONCLUSIVE_RECHECK_DELAY).isoformat()
            self._append(
                session,
                axes,
                root,
                _FOLLOWUP_CHECKED,
                checked_id,
                payload,
                now,
                rollout_id=current.rollout_id if current else None,
                stage_id=current.stage_id if current else None,
                parent_event=followup.claim_id,
            )
            if decision == "recheck":
                return None
            if decision == "recovered":
                self._append(
                    session,
                    axes,
                    root,
                    _RECOVERED,
                    _event_id("recovered", followup.incident_id),
                    {
                        "incident_id": followup.incident_id,
                        "attempt": followup.attempt,
                        "reason": assessment.reason[:_MAX_BLOCK_REASON],
                    },
                    now,
                    rollout_id=current.rollout_id if current else None,
                    stage_id=current.stage_id if current else None,
                    parent_event=checked_id,
                )
                return None
            if current is None:
                return None
            if decision == "retry":
                return self._new_intervention(
                    session,
                    axes,
                    root,
                    current,
                    followup.incident_id,
                    followup.attempt + 1,
                    checkpoint,
                    now,
                )
            if followup.attempt != 3:
                raise Invalid("only a third completed followup may block")
            rollout = (
                repo._query(session, ColletRolloutRow, axes)
                .filter_by(id=current.rollout_id, collet_id=root.id)
                .with_for_update()
                .one()
            )
            stage = (
                repo._query(session, StageRolloutRow, axes)
                .filter_by(id=current.stage_id, collet_rollout_id=rollout.id)
                .with_for_update()
                .one()
            )
            if (
                root.current_rollout_id != rollout.id
                or root.status != S.RUNNING.value
                or rollout.status != S.RUNNING.value
                or stage.status != S.RUNNING.value
            ):
                raise Invalid("recovery block target changed under lock")
            reason = (
                "automatic recovery failed after three interventions and three "
                "five-minute follow-ups: " + assessment.reason
            )[:_MAX_BLOCK_REASON]
            stage.status = S.RUN_BLOCKED.value
            stage.error_msg = reason
            rollout.status = S.RUN_BLOCKED.value
            root.status = S.RUN_BLOCKED.value
            root.context_version = int(root.context_version) + 1
            append_stage_event(
                session,
                axes,
                root,
                rollout,
                stage,
                "harness_blocked",
                {
                    "revision": int(root.context_version),
                    "status": S.RUN_BLOCKED.value,
                    "reason": reason,
                    "incident_id": followup.incident_id,
                    "attempt": followup.attempt,
                },
            )
            self._append(
                session,
                axes,
                root,
                _BLOCKED,
                _event_id("blocked", followup.incident_id),
                {
                    "incident_id": followup.incident_id,
                    "attempt": followup.attempt,
                    "reason": reason,
                },
                now,
                rollout_id=rollout.id,
                stage_id=stage.id,
                parent_event=checked_id,
            )
            return None

    def finish_intervention(
        self,
        intervention: RecoveryIntervention,
        outcome: str,
        detail: str,
        now: datetime,
    ) -> None:
        self._check_actor()
        if outcome not in {"sent", "unknown"}:
            raise Invalid("invalid recovery intervention outcome")
        repo = self._repository
        axes = repo._axes()
        with repo._transaction(write=True) as session:
            root = self._root(session, axes, intervention.target.collet_id, lock=True)
            if root is None:
                raise Invalid("recovery intervention has no Collet")
            if _latest_for(
                repo,
                session,
                axes,
                root,
                _INTERVENTION_RESULT,
                "intervention_id",
                intervention.intervention_id,
            ):
                return
            source = _latest_for(
                repo,
                session,
                axes,
                root,
                _INTERVENTION,
                "intervention_id",
                intervention.intervention_id,
            )
            if source is None:
                raise Invalid("recovery intervention has no reservation")
            self._append(
                session,
                axes,
                root,
                _INTERVENTION_RESULT,
                _event_id("intervention-result", intervention.intervention_id),
                {
                    "incident_id": intervention.incident_id,
                    "intervention_id": intervention.intervention_id,
                    "attempt": intervention.attempt,
                    "outcome": outcome,
                    "detail": detail[:128],
                    "followup_due_at": (now + INTERVENTION_FOLLOWUP_DELAY).isoformat(),
                },
                now,
                rollout_id=intervention.target.rollout_id,
                stage_id=intervention.target.stage_id,
                parent_event=intervention.intervention_id,
            )
