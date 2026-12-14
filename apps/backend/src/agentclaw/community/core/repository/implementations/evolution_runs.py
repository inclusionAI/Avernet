"""Durable single-flight stages. Never reassign an unconfirmed ARCA attempt."""

from time import time
from uuid import uuid4

from agentclaw.community.core.evolution_runs.orm import EvolutionRunModel as Run
from agentclaw.community.core.evolution_runs.protocols import RunConflict, RunJournal
from agentclaw.community.plugin_api.database import DatabasePlugin
from injector import inject
from sqlalchemy.exc import IntegrityError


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
                q.filter_by(fence=row["fence"]).update(
                    {
                        Run.payload: row["payload"] | {"review": decision},
                        Run.fence: uuid4().hex,
                    },
                    synchronize_session=False,
                )
            saved = q.one_or_none()
            if saved is None or "review" not in saved.payload:
                raise RunConflict
            return saved.payload["review"]

    def move(self, row, state, payload):
        change = dict(state=state, fence=uuid4().hex, payload=payload)
        with self.db.transactional_orm_session() as s:
            if (
                s.query(Run)
                .filter_by(
                    scope=row["scope"],
                    id=row["id"],
                    state=row["state"],
                    fence=row["fence"],
                )
                .filter(Run.deadline > int(time()))
                .update(change, synchronize_session=False)
                != 1
            ):
                raise RunConflict
        return row | change

    def native_due(self, scope):
        """Lease one observation, never requeue or reclaim an ARCA assignment."""
        now = int(time())
        with self.db.transactional_orm_session() as s:
            self._expire(s, scope)
            due = Run.payload["next_check"].as_integer()
            r = (
                s.query(Run)
                .filter(
                    Run.scope == scope,
                    Run.payload["executor"].as_string() == "clawevolve",
                    Run.state.in_(["running", "cancelled", "expired", "failed"]),
                    (Run.state == "running")
                    | (Run.payload["dispatched"].as_boolean().is_(True)),
                    Run.payload["settled"].as_boolean().is_not(True),
                    (due.is_(None) | (due <= now)),
                )
                .order_by(due, Run.created)
                .first()
            )
            if r is None:
                return None
            row = _row(r)
            change = dict(
                fence=uuid4().hex, payload=r.payload | {"next_check": now + 30}
            )
            if (
                s.query(Run)
                .filter_by(id=r.id, fence=r.fence, state=r.state)
                .update(change, synchronize_session=False)
                != 1
            ):
                return None
            return row | change

    def record_stop(self, row, payload):
        if (
            row["state"] not in {"expired", "cancelled", "failed"}
            or row["payload"].get("executor") != "clawevolve"
        ):
            raise RunConflict
        updates = {
            k: payload[k]
            for k in ("native_task", "next_check", "settled")
            if k in payload
        }
        with self.db.transactional_orm_session() as s:
            if (
                s.query(Run)
                .filter_by(
                    scope=row["scope"],
                    id=row["id"],
                    state=row["state"],
                    fence=row["fence"],
                )
                .update(
                    dict(fence=uuid4().hex, payload=row["payload"] | updates),
                    synchronize_session=False,
                )
                != 1
            ):
                raise RunConflict
