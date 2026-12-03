"""Scoped sidecar reservations in the existing Event ledger; no new tables."""

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from ...errors import ContextCollabValidationError as Invalid
from ...g1_secure_govern.actor_context import current_actor_context
from ...harness.contracts import (
    COLLET_MAX_AGE,
    HARNESS_ACTOR,
    WORK_MESSAGES_GRACE,
    HarnessAction,
    HarnessActionKind,
    due_action,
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
from .runtime_event_writer import product_stopped
from .runtime_provider_routes import read_provider_routes

_BEIJING = timezone(timedelta(hours=8))
_ACTIVITY_KINDS = ("product_runtime.interaction.received", "product_runtime.receipt")


def event_instant(event) -> datetime:
    """Only Event GMT is a declared wall clock; rollout TIMESTAMPs are not."""
    value = event.gmt_create
    if value.tzinfo is None:
        value = value.replace(tzinfo=_BEIJING)
    return value.astimezone(timezone.utc)


def latest_human_event(events):
    """Received messages count even if planning fails; legacy receipts still count.

    Do not count a new-format message twice when its later receipt arrives, and
    never count system interventions, worker reports or session observations.
    """
    human = []
    for event in events:
        actor = load(event.actor_ref) if event.actor_ref else {}
        if type(actor) is not dict or actor.get("principal_type") != "human":
            continue
        payload = load(event.payload)
        if type(payload) is not dict:
            raise Invalid("invalid interaction audit")
        if (
            event.event_kind == _ACTIVITY_KINDS[0]
            or payload.get("operation") == "interactive"
        ):
            human.append((event, actor, payload))
    received = {
        (canonical(actor), payload["request_id"])
        for event, actor, payload in human
        if event.event_kind == _ACTIVITY_KINDS[0]
    }
    unique = [
        event
        for event, actor, payload in human
        if event.event_kind == _ACTIVITY_KINDS[0]
        or (canonical(actor), payload.get("request_id")) not in received
    ]
    return max(unique, key=lambda event: (event_instant(event), event.id), default=None)


class SqlColletHarnessRepository:
    def __init__(self, repository: SqlProductBusinessRepository) -> None:
        self._repository = repository

    @staticmethod
    def _check_actor():
        if current_actor_context() != HARNESS_ACTOR:
            raise Invalid("harness storage requires its trusted system entrypoint")

    def scan(self, after_id: int, limit: int, now: datetime) -> list[int]:
        self._check_actor()
        repo = self._repository
        with repo._transaction() as session:
            axes = repo._axes()
            recent_creation = self._recent_creation(
                session, axes, ColletRow.collab_context_id, now
            ).exists()
            return [
                row.id
                for row in repo._query(session, ColletRow, axes)
                .filter(
                    ColletRow.product_profile_id.isnot(None),
                    ColletRow.current_rollout_id.isnot(None),
                    ColletRow.status.in_((S.CREATE.value, S.RUNNING.value)),
                    ColletRow.id > after_id,
                    recent_creation,
                )
                .order_by(ColletRow.id)
                .limit(limit)
                .all()
            ]

    def _recent_creation(self, session, axes, context_id, now):
        """Use original Collet audit, never successor creation or DB-local GMT."""
        if now.tzinfo is None:
            raise Invalid("harness clock requires a timezone-aware instant")
        return self._repository._query(session, EventRow, axes).filter(
            EventRow.collab_context_id == context_id,
            EventRow.event_kind == "product_runtime.collet.created",
            EventRow.gmt_create >= now - COLLET_MAX_AGE,
            EventRow.gmt_create <= now,
        )

    def _root(self, session, axes, collet_id, *, lock=False):
        repo = self._repository
        query = repo._query(session, ColletRow, axes).filter_by(id=collet_id)
        root = (query.with_for_update() if lock else query).one_or_none()
        if root is None:
            return None
        return repo._root(session, root.id, axes)

    def _candidate(
        self, session, axes, root, now, *, history_check=False
    ) -> HarnessAction | None:
        if (
            self._recent_creation(session, axes, root.collab_context_id, now).first()
            is None
        ):
            return None
        repo = self._repository
        if root.status not in (S.CREATE.value, S.RUNNING.value) or product_stopped(
            session, axes, root
        ):
            return None
        rollout = (
            repo._query(session, ColletRolloutRow, axes)
            .filter_by(id=root.current_rollout_id, collet_id=root.id)
            .one_or_none()
        )
        if rollout is None or rollout.status != root.status:
            raise Invalid("harness rollout parent or aggregate status mismatch")
        stages = (
            repo._query(session, StageRolloutRow, axes)
            .filter_by(collet_rollout_id=rollout.id)
            .order_by(StageRolloutRow.id)
            .all()
        )
        if not stages:
            raise Invalid("harness rollout has no stages")
        if rollout.status == S.CREATE.value:
            if any(stage.status != S.CREATE.value for stage in stages):
                return None
            stage = stages[-1]
            state_kinds = (
                "product_runtime.collet.created",
                "product_runtime.stage.successor_created",
            )
        else:
            # YAML preallocates future CREATE rows. They are not the active Stage.
            running = [stage for stage in stages if stage.status == S.RUNNING.value]
            if not running or any(
                stage.status == S.REVIEWING.value for stage in stages
            ):
                return None
            stage = running[-1]
            state_kinds = ("product_runtime.stage.dispatched",)
        state_query = repo._query(session, EventRow, axes).filter(
            EventRow.collab_context_id == root.collab_context_id,
            EventRow.collet_rollout_id == rollout.id,
            EventRow.event_kind.in_(state_kinds),
        )
        if rollout.status == S.RUNNING.value:
            state_query = state_query.filter(
                EventRow.collet_stage_rollout_id == stage.id
            )
        state = state_query.order_by(EventRow.id.desc()).first()
        if state is None:
            raise Invalid("harness requires an authoritative state-entry audit")
        activity = latest_human_event(
            repo._query(session, EventRow, axes)
            .filter(
                EventRow.collab_context_id == root.collab_context_id,
                EventRow.event_kind.in_(_ACTIVITY_KINDS),
            )
            .all()
        )
        since = (
            max(event_instant(state), event_instant(activity))
            if activity
            else event_instant(state)
        )
        if history_check:
            if (
                rollout.status != S.RUNNING.value
                or now - event_instant(state) <= WORK_MESSAGES_GRACE
            ):
                return None
            kind = HarnessActionKind.MISSING_WORK_INTERVENTION
        else:
            kind = due_action(S(rollout.status), now - since)
        if kind is None:
            return None
        identity = {
            **axes,
            "collet": root.id,
            "rollout": rollout.id,
            "stage": stage.id,
            "state_entry": state.event_id,
            "human_activity": activity.event_id if activity else "none",
            "action": kind.value,
        }
        action_id = (
            "product-harness-v1:" + sha256(canonical(identity).encode()).hexdigest()
        )
        route = None
        if kind in (
            HarnessActionKind.ASK_PROGRESS,
            HarnessActionKind.MISSING_WORK_INTERVENTION,
        ):
            route = read_provider_routes(session, axes, root, [stage]).get(stage.id)
            if route is None:
                raise Invalid("running Stage has no trustworthy delivery route")
        return HarnessAction(
            action_id, root.id, rollout.id, stage.id, kind, stage.name, route
        )

    def _event(self, session, axes, root, event_id):
        return (
            self._repository._query(session, EventRow, axes)
            .filter_by(collab_context_id=root.collab_context_id, event_id=event_id)
            .one_or_none()
        )

    @staticmethod
    def _append(session, axes, root, action, suffix, payload):
        now = datetime.now(timezone.utc)
        session.add(
            EventRow(
                **axes,
                collab_context_id=root.collab_context_id,
                event_id=action.action_id + (":result" if suffix == "result" else ""),
                event_kind=f"product_runtime.harness.{suffix}",
                collet_rollout_id=action.rollout_id,
                collet_stage_rollout_id=action.stage_id,
                actor_ref=canonical(HARNESS_ACTOR.actor.to_dict()),
                visibility="private",
                payload=canonical({"schema": "product-harness@1", **payload}),
                parent_event=action.action_id if suffix == "result" else None,
                occurred_at=now,
                gmt_create=now,
                gmt_modified=now,
            )
        )

    def history_candidate(self, collet_id: int, now: datetime) -> HarnessAction | None:
        self._check_actor()
        repo = self._repository
        axes = repo._axes()
        with repo._transaction() as session:
            root = self._root(session, axes, collet_id)
            if root is None:
                return None
            action = self._candidate(session, axes, root, now, history_check=True)
            if action is None or self._event(session, axes, root, action.action_id):
                return None
            return action

    def claim(
        self,
        collet_id: int,
        now: datetime,
        *,
        expected: HarnessAction | None = None,
    ) -> HarnessAction | None:
        self._check_actor()
        repo = self._repository
        axes = repo._axes()
        with repo._transaction(write=True) as session:
            root = self._root(session, axes, collet_id, lock=True)
            if root is None:
                return None
            action = self._candidate(
                session,
                axes,
                root,
                now,
                history_check=expected is not None
                and expected.kind is HarnessActionKind.MISSING_WORK_INTERVENTION,
            )
            if expected is not None and action != expected:
                return None
            if action is None or self._event(session, axes, root, action.action_id):
                return None
            self._append(
                session, axes, root, action, "claimed", {"action": asdict(action)}
            )
            session.flush()
            return action

    def is_current(self, action: HarnessAction, now: datetime) -> bool:
        self._check_actor()
        repo = self._repository
        axes = repo._axes()
        with repo._transaction() as session:
            root = self._root(session, axes, action.collet_id)
            if root is None:
                return False
            candidate = self._candidate(
                session,
                axes,
                root,
                now,
                history_check=action.kind
                is HarnessActionKind.MISSING_WORK_INTERVENTION,
            )
            claim = self._event(session, axes, root, action.action_id)
            if candidate != action or claim is None:
                return False
            return (
                self._event(session, axes, root, action.action_id + ":result") is None
            )

    def finish(self, action: HarnessAction, outcome: str, detail: str) -> None:
        self._check_actor()
        if outcome not in {"sent", "unknown", "skipped"}:
            raise Invalid("invalid harness outcome")
        repo = self._repository
        axes = repo._axes()
        with repo._transaction(write=True) as session:
            root = self._root(session, axes, action.collet_id, lock=True)
            if root is None:
                raise Invalid("harness outcome has no Collet")
            claim = self._event(session, axes, root, action.action_id)
            expected = {"schema": "product-harness@1", "action": asdict(action)}
            if claim is None or load(claim.payload) != expected:
                raise Invalid("harness outcome has no matching reservation")
            if (
                self._event(session, axes, root, action.action_id + ":result")
                is not None
            ):
                raise Invalid("harness outcome is already recorded")
            self._append(
                session,
                axes,
                root,
                action,
                "result",
                {"outcome": outcome, "detail": detail},
            )
