"""L6 product facts and atomic reservations for the G2 harness; no supervision loop."""

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

from ...errors import ContextCollabValidationError as Invalid
from ...g1_secure_govern.actor_context import current_actor_context
from ...g2_keep_reliable_live.harness.contracts import (
    HARNESS_ACTOR,
    ClaimResult,
    ClaimStatus,
    HarnessAction,
    HarnessActionKind,
    HarnessObservation,
)
from ...g2_keep_reliable_live.harness.policy import (
    STALE_WORK_MESSAGE_AGE,
    creation_window,
    due_action,
    intervention_id,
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


@dataclass(frozen=True)
class _Facts:
    """Authoritative execution-epoch facts reused by every candidate decision."""

    rollout: ColletRolloutRow
    stage: StageRolloutRow
    state: EventRow
    activity: EventRow | None
    state_at: datetime
    activity_at: datetime | None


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
        self.can_claim = None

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
                    ColletRow.execution_engine.is_(None),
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
        earliest, latest = creation_window(now)
        return self._repository._query(session, EventRow, axes).filter(
            EventRow.collab_context_id == context_id,
            EventRow.event_kind == "product_runtime.collet.created",
            EventRow.gmt_create >= earliest,
            EventRow.gmt_create <= latest,
        )

    def _root(self, session, axes, collet_id, *, lock=False):
        repo = self._repository
        query = repo._query(session, ColletRow, axes).filter_by(id=collet_id)
        root = (query.with_for_update() if lock else query).one_or_none()
        if root is None:
            return None
        return repo._root(session, root.id, axes)

    def _facts(self, session, axes, root, now) -> _Facts | None:
        """Resolve the authoritative execution epoch, or None when ineligible.

        This is the fact layer: it selects the active rollout/stage, the
        state-entry audit and the latest human-input event. It never looks at
        claims, so observation and reservation share exactly the same facts.
        """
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
            # A carried Stage still holds its predecessor's accepted evidence,
            # so it is not a wedged start: only uncarried names must be CREATE.
            carried = (
                self._carried_stage_names(session, axes, root, rollout)
                if any(stage.status != S.CREATE.value for stage in stages)
                else set()
            )
            if any(
                stage.status != S.CREATE.value and stage.name not in carried
                for stage in stages
            ):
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
        return _Facts(
            rollout=rollout,
            stage=stage,
            state=state,
            activity=activity,
            state_at=event_instant(state),
            activity_at=event_instant(activity) if activity is not None else None,
        )

    def _candidate(
        self,
        session,
        axes,
        root,
        now,
        *,
        history_check=False,
        has_messages=None,
        last_message_at=None,
    ) -> HarnessAction | None:
        facts = self._facts(session, axes, root, now)
        if facts is None:
            return None
        # G2 owns thresholds and identity. Reuse it here for both the initial
        # read and the locked claim check; never authorize a claim from old facts.
        kind = due_action(
            S(facts.rollout.status),
            now=now,
            state_entered_at=facts.state_at,
            last_human_at=facts.activity_at,
            history_check=history_check,
            has_messages=has_messages,
            last_message_at=last_message_at,
        )
        if kind is None:
            return None
        action_id = intervention_id(
            scope=axes,
            collet_id=root.id,
            rollout_id=facts.rollout.id,
            stage_id=facts.stage.id,
            state_entry_id=facts.state.event_id,
            human_activity_id=(
                facts.activity.event_id if facts.activity is not None else None
            ),
            kind=kind,
        )
        route = None
        if kind in (
            HarnessActionKind.ASK_PROGRESS,
            HarnessActionKind.MISSING_WORK_INTERVENTION,
        ):
            route = read_provider_routes(session, axes, root, [facts.stage]).get(
                facts.stage.id
            )
            if route is None:
                raise Invalid("running Stage has no trustworthy delivery route")
        return HarnessAction(
            action_id,
            root.id,
            facts.rollout.id,
            facts.stage.id,
            kind,
            facts.stage.name,
            route,
        )

    def _observation(self, session, axes, root, now) -> HarnessObservation | None:
        """Build the history snapshot for a RUNNING Stage past the 10-minute gate."""
        facts = self._facts(session, axes, root, now)
        if facts is None:
            return None
        kind = due_action(
            S(facts.rollout.status),
            now=now,
            state_entered_at=facts.state_at,
            last_human_at=facts.activity_at,
            history_check=True,
        )
        if kind is None:
            return None
        route = read_provider_routes(session, axes, root, [facts.stage]).get(
            facts.stage.id
        )
        if route is None:
            raise Invalid("running Stage has no trustworthy delivery route")
        human_activity_id = (
            facts.activity.event_id if facts.activity is not None else None
        )
        return HarnessObservation(
            collet_id=root.id,
            rollout_id=facts.rollout.id,
            stage_id=facts.stage.id,
            stage_name=facts.stage.name,
            state_entry_id=facts.state.event_id,
            human_activity_id=human_activity_id,
            route=route,
            probe_id=intervention_id(
                scope=axes,
                collet_id=root.id,
                rollout_id=facts.rollout.id,
                stage_id=facts.stage.id,
                state_entry_id=facts.state.event_id,
                human_activity_id=human_activity_id,
                kind=kind,
            ),
        )

    def _carried_stage_names(self, session, axes, root, rollout):
        """Read the carry names from this rollout's successor audit."""
        created = (
            self._repository._query(session, EventRow, axes)
            .filter(
                EventRow.collab_context_id == root.collab_context_id,
                EventRow.collet_rollout_id == rollout.id,
                EventRow.event_kind == "product_runtime.stage.successor_created",
            )
            .order_by(EventRow.id.desc())
            .first()
        )
        if created is None:
            raise Invalid("mixed CREATE stages have no successor audit")
        payload = load(created.payload)
        if (
            type(payload) is not dict
            or type(payload.get("carried_stages")) is not list
            or not all(type(name) is str for name in payload["carried_stages"])
        ):
            raise Invalid("successor audit has no carried stage names")
        return set(payload["carried_stages"])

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

    def history_observation(
        self, collet_id: int, now: datetime
    ) -> HarnessObservation | None:
        """Read a snapshot; a claimed action never hides later observations."""
        self._check_actor()
        repo = self._repository
        axes = repo._axes()
        with repo._transaction() as session:
            root = self._root(session, axes, collet_id)
            if root is None:
                return None
            return self._observation(session, axes, root, now)

    def claim_observed(
        self,
        collet_id: int,
        now: datetime,
        *,
        observation: HarnessObservation,
        has_messages: bool,
        last_message_at: datetime | None,
    ) -> ClaimResult:
        """Reserve one history-derived action for an unchanged observation epoch."""
        self._check_actor()
        repo = self._repository
        axes = repo._axes()
        with repo._transaction(write=True) as session:
            root = self._root(session, axes, collet_id, lock=True)
            if root is None:
                return ClaimResult(ClaimStatus.LOST_OWNERSHIP)
            current = self._observation(session, axes, root, now)
            if current is None:
                return ClaimResult(ClaimStatus.LOST_OWNERSHIP)
            if current != observation:
                # Execution, Stage, state-entry, human epoch or route moved
                # during the remote read; the old snapshot cannot authorize work.
                return ClaimResult(ClaimStatus.EPOCH_CHANGED)
            action = self._candidate(
                session,
                axes,
                root,
                now,
                history_check=True,
                has_messages=has_messages,
                last_message_at=last_message_at,
            )
            if action is None:
                return ClaimResult(ClaimStatus.NOT_ELIGIBLE)
            if self._event(session, axes, root, action.action_id):
                # Never resend a claimed identity, but let the caller continue
                # with independent ordinary rules.
                return ClaimResult(ClaimStatus.ALREADY_CLAIMED, action)
            if self._has_unknown_whole_task_redo(session, axes, root, observation):
                # An unknown whole-task redo fences its execution/human epoch:
                # switching action id or kind (missing-work <-> stale-work) must
                # not bypass the unknown-delivery protection.
                return ClaimResult(ClaimStatus.ALREADY_CLAIMED, action)
            if self.can_claim is not None and not self.can_claim(session):
                return ClaimResult(ClaimStatus.LOST_OWNERSHIP)
            self._append(
                session, axes, root, action, "claimed", {"action": asdict(action)}
            )
            session.flush()
            return ClaimResult(ClaimStatus.CLAIMED, action)

    def _has_unknown_whole_task_redo(
        self, session, axes, root, observation: HarnessObservation
    ) -> bool:
        """Check both whole-task redo identities for an unresolved outcome.

        A claim without a result is an interrupted, cancelled or finish-failed
        delivery: it is indistinguishable from an unknown provider outcome and
        must fence the other kind in the same execution/human epoch. Changing
        the action id or kind therefore cannot authorize another whole-task redo.
        """
        for kind in (
            HarnessActionKind.MISSING_WORK_INTERVENTION,
            HarnessActionKind.STALE_WORK_INTERVENTION,
        ):
            action_id = intervention_id(
                scope=axes,
                collet_id=root.id,
                rollout_id=observation.rollout_id,
                stage_id=observation.stage_id,
                state_entry_id=observation.state_entry_id,
                human_activity_id=observation.human_activity_id,
                kind=kind,
            )
            result = self._event(session, axes, root, action_id + ":result")
            if result is None:
                if self._event(session, axes, root, action_id) is not None:
                    return True
                continue
            payload = load(result.payload)
            if type(payload) is dict and payload.get("outcome") == "unknown":
                return True
        return False

    def claim(self, collet_id: int, now: datetime) -> HarnessAction | None:
        """Reserve the ordinary idle action independent of history supervision."""
        self._check_actor()
        repo = self._repository
        axes = repo._axes()
        with repo._transaction(write=True) as session:
            root = self._root(session, axes, collet_id, lock=True)
            if root is None:
                return None
            action = self._candidate(session, axes, root, now)
            if action is None or self._event(session, axes, root, action.action_id):
                return None
            if self.can_claim is not None and not self.can_claim(session):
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
            if action.kind is HarnessActionKind.MISSING_WORK_INTERVENTION:
                candidate = self._candidate(
                    session, axes, root, now, history_check=True, has_messages=False
                )
            elif action.kind is HarnessActionKind.STALE_WORK_INTERVENTION:
                # Eligibility recheck only: staleness was fixed at claim time and
                # the message instant is not part of the action identity.
                candidate = self._candidate(
                    session,
                    axes,
                    root,
                    now,
                    history_check=True,
                    has_messages=True,
                    last_message_at=(
                        now - STALE_WORK_MESSAGE_AGE - timedelta(seconds=1)
                    ),
                )
            else:
                candidate = self._candidate(session, axes, root, now)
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
