"""Durable single-flight stages. Never reassign an unconfirmed ARCA attempt."""

from time import time
from uuid import uuid4

from injector import inject
from sqlalchemy.exc import IntegrityError

from agentclaw.community.core.evolution_runs.orm import EvolutionRunModel as Run
from agentclaw.community.core.evolution_runs.protocols import (
    RunConflict,
    RunJournal,
    key,
)
from agentclaw.community.plugin_api.database import DatabasePlugin


def _row(r):
    return {
        k: getattr(r, k)
        for k in ("id", "scope", "state", "created", "deadline", "fence", "payload")
    }


class SqlRunJournal(RunJournal):
    @inject
    def __init__(self, db: DatabasePlugin):
        self.db = db

    def replay(self, submission, fingerprint):
        with self.db.orm_session() as s:
            r = s.query(Run).filter_by(submission=submission).one_or_none()
            if r is not None and r.fingerprint != fingerprint:
                raise RunConflict
            return r.id if r is not None else None

    def submit(self, scope, submission, fingerprint, payload, seconds):
        rid, now = uuid4().hex, int(time())
        try:
            with self.db.transactional_orm_session() as s:
                s.add(
                    Run(
                        id=rid,
                        scope=scope,
                        submission=submission,
                        fingerprint=fingerprint,
                        created=now,
                        deadline=now + seconds,
                        state="queued",
                        fence=uuid4().hex,
                        payload=payload,
                    )
                )
                s.flush()
        except IntegrityError:
            prior = self.replay(submission, fingerprint)
            if prior is None:
                raise
            return prior
        return rid

    def _expire(self, s, scope):
        s.query(Run).filter(
            Run.scope == scope,
            Run.deadline <= int(time()),
            Run.state.in_(["queued", "running", "committing"]),
        ).update(
            {Run.state: "expired", Run.fence: uuid4().hex}, synchronize_session=False
        )

    def get(self, scope, run):
        with self.db.transactional_orm_session() as s:
            self._expire(s, scope)
            r = s.query(Run).filter_by(scope=scope, id=run).one_or_none()
            return _row(r) if r is not None else None

    def page(self, scope, page, size):
        with self.db.transactional_orm_session() as s:
            self._expire(s, scope)
            q = s.query(Run).filter_by(scope=scope)
            return q.count(), [
                _row(r)
                for r in q.order_by(Run.created.desc(), Run.id.desc())
                .offset((page - 1) * size)
                .limit(size)
            ]

    def list_states(self, scope, states, size=20):
        with self.db.transactional_orm_session() as s:
            self._expire(s, scope)
            return [
                _row(r)
                for r in s.query(Run)
                .filter(Run.scope == scope, Run.state.in_(list(states)))
                .order_by(Run.created.desc(), Run.id.desc())
                .limit(size)
            ]

    def running_mount(self, scope):
        with self.db.transactional_orm_session() as s:
            self._expire(s, scope)
            for run in (
                s.query(Run)
                .filter_by(scope=scope, state="running")
                .order_by(Run.created, Run.id)
            ):
                if run.payload.get("io_mode") == "mount_v1":
                    return _row(run)
        return None

    def claim(self, scope):
        with self.db.transactional_orm_session() as s:
            self._expire(s, scope)
            r = (
                s.query(Run)
                .filter_by(scope=scope, state="queued")
                .order_by(Run.created, Run.id)
                .first()
            )
            if r is None:
                return None
            row = _row(r)
        try:
            return self.move(row, "running", row["payload"])
        except RunConflict:
            return None

    def record_review(self, row, decision):
        # The worker deadline fences remote execution, not subsequent human review.
        # A completed run has no more worker writes; exactly one decision can win.
        with self.db.transactional_orm_session() as s:
            q = s.query(Run).filter_by(
                scope=row["scope"], id=row["id"], state="completed"
            )
            if "review" not in row["payload"]:
                payload = row["payload"] | {"review": decision}
                exp = (payload.get("spec") or {}).get("bot_experience") or {}
                if exp.get("draft_only"):
                    payload["delivery"] = None
                q.filter_by(fence=row["fence"]).update(
                    {
                        Run.payload: payload,
                        Run.fence: uuid4().hex,
                    },
                    synchronize_session=False,
                )
            saved = q.one_or_none()
            if saved is None or "review" not in saved.payload:
                raise RunConflict
            return saved.payload["review"]

    def record_delivery(self, row, receipt):
        # The execution deadline does not expire an approved delivery. The
        # fence changes for every transition, including retries and expiry.
        if (row["payload"].get("review") or {}).get("decision") != "approve":
            raise RunConflict
        change = dict(payload=row["payload"] | {"delivery": receipt}, fence=uuid4().hex)
        with self.db.transactional_orm_session() as s:
            updated = (
                s.query(Run)
                .filter_by(
                    id=row["id"],
                    scope=row["scope"],
                    state="completed",
                    fence=row["fence"],
                )
                .update(change, synchronize_session=False)
            )
            if updated != 1:
                raise RunConflict
        return row | change

    def complete_and_enqueue(self, row, payload, child, seconds):
        """The parent fence and the unique child submission commit together."""
        rid, now = uuid4().hex, int(time())
        with self.db.transactional_orm_session() as s:
            updated = self._move(
                s, row, "completed", payload | {"next_round_run_id": rid}
            )
            s.add(
                Run(
                    id=rid,
                    scope=row["scope"],
                    submission=key("rsi-round", row["id"]),
                    fingerprint=key(child),
                    created=now,
                    deadline=now + seconds,
                    state="queued",
                    fence=uuid4().hex,
                    payload=child,
                )
            )
            s.flush()
            return updated

    def move(self, row, state, payload):
        with self.db.transactional_orm_session() as s:
            return self._move(s, row, state, payload)

    @staticmethod
    def _move(s, row, state, payload):
        change = dict(state=state, fence=uuid4().hex, payload=payload)
        if (
            s.query(Run)
            .filter_by(
                scope=row["scope"], id=row["id"], state=row["state"], fence=row["fence"]
            )
            .filter(Run.deadline > int(time()))
            .update(change, synchronize_session=False)
            != 1
        ):
            raise RunConflict
        return row | change
