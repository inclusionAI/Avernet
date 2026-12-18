"""BotRepository.search_bots_for_health_scan — the scan-shaped bounded read.

Background: the periodic DesktopBotLifecycle scan used the user-facing
``search_bots`` — per page a ``ac_bots⟕ac_bot_publish`` JOIN + ``COUNT(*)``
+ cross-table ``gmt_create`` sort, i.e. a full-table scan on OceanBase.
Every 2-minute round blew the 10s max query timeout (MySQL 4012) and
aborted the whole scan.

This is the repo-level contract of the replacement read: single table,
no count, PK-ordered keyset pagination (``id > after_id`` — the scan
itself flips rows to RELEASED mid-round, which used to left-shift
OFFSET pages and skip bots), RELEASED (and similar) excluded at SQL
level.
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from contextlib import contextmanager

from agentclaw.community.core.repository.implementations.bot.bot import (
    BotRepository,
)
from agentclaw.community.core.bot_collaborator.models import BotCollaboratorModel
from agentclaw.community.core.service_bot.repository.models import (
    BotPublishModel,
)
from agentclaw.community.core.devices.repository.models import EntityDeviceBinding
from agentclaw.community.core.spaces.repository.models import SpaceModel
from agentclaw.community.plugin_api.models import BotModel

pytestmark = pytest.mark.integration


class _FileSqliteDB:
    def __init__(self, engine):
        self._factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    @contextmanager
    def orm_session(self):
        db = self._factory()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    session = orm_session


@pytest.fixture
def db(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'bots.db'}",
        connect_args={"check_same_thread": False},
    )
    # Same isolated schema as test_bot_repository_unified.py: insert() runs
    # through the knowledge-effect machinery, and other mixins expect these
    # tables to exist even though the scan read itself only touches ac_bots.
    BotModel.__table__.create(engine)
    BotPublishModel.__table__.create(engine)
    BotCollaboratorModel.__table__.create(engine)
    EntityDeviceBinding.__table__.create(engine)
    SpaceModel.__table__.create(engine)
    return _FileSqliteDB(engine)


@pytest.fixture
def repo(db):
    return BotRepository(db)


def _data(**ov):
    base = dict(
        bot_id="bot-1",
        bot_name="Bot One",
        bot_desc="d",
        entity_id="staff_x",
        entity_type="staff",
        creator_id="emp1",
        owner_id="emp1",
        status="ACTIVE",
        owner_name="Alice",
    )
    base.update(ov)
    return base


def _insert_desktop(repo, n, status="ACTIVE"):
    for i in range(n):
        repo.insert(
            _data(
                # bot_id must differ per batch: (bot_id, entity_id, env,
                # avernet_tenant) is unique and _data keeps entity_id fixed.
                bot_id=f"desk-{status.lower()}-{i}",
                bot_name=f"desktop bot {status} {i}",
                bot_type="desktop",
                status=status,
                device_id=f"dev-{status.lower()}-{i}",
            )
        )


# ── scope filters ───────────────────────────────────────────────────


def test_returns_only_requested_bot_type(repo):
    repo.insert(_data(bot_id="personal-1", bot_type="personal"))
    _insert_desktop(repo, 2)
    rows = repo.search_bots_for_health_scan(bot_type="desktop")
    assert [r["bot_id"] for r in rows] == ["desk-active-0", "desk-active-1"]
    assert all(r["bot_type"] == "desktop" for r in rows)


def test_excludes_status_at_sql_level(repo):
    _insert_desktop(repo, 2, status="ACTIVE")
    _insert_desktop(repo, 2, status="RELEASED")
    rows = repo.search_bots_for_health_scan(
        bot_type="desktop", exclude_status_list=["RELEASED"]
    )
    assert [r["bot_id"] for r in rows] == ["desk-active-0", "desk-active-1"]
    # Default: no exclusion → RELEASED surfaces (caller controls scope).
    all_rows = repo.search_bots_for_health_scan(bot_type="desktop")
    assert len(all_rows) == 4


def test_env_scoped_like_every_read(repo, db):
    _insert_desktop(repo, 1)
    with db.orm_session() as s:
        s.query(BotModel).update({BotModel.env: "other-env"})
    rows = repo.search_bots_for_health_scan(bot_type="desktop")
    assert rows == []


def test_soft_deleted_rows_hidden(repo):
    _insert_desktop(repo, 1)
    with repo._db.orm_session() as s:
        s.query(BotModel).update({BotModel.is_delete: 1})
    assert repo.search_bots_for_health_scan(bot_type="desktop") == []


# ── pagination ─────────────────────────────────────────────────────


def test_paginates_by_pk_keyset_in_stable_order(repo):
    _insert_desktop(repo, 5)
    page1 = repo.search_bots_for_health_scan(bot_type="desktop", page_size=3)
    assert [r["bot_id"] for r in page1] == [
        "desk-active-0", "desk-active-1", "desk-active-2",
    ]
    page2 = repo.search_bots_for_health_scan(
        bot_type="desktop", page_size=3, after_id=page1[-1]["id"]
    )
    assert [r["bot_id"] for r in page2] == ["desk-active-3", "desk-active-4"]
    # Monotonic across pages (the scan's while-loop depends on it).
    assert [r["id"] for r in page1] < [r["id"] for r in page2]
    # Exhausted seek key → empty page, i.e. the loop terminates.
    assert repo.search_bots_for_health_scan(
        bot_type="desktop", page_size=3, after_id=page2[-1]["id"]
    ) == []


def test_mid_round_release_does_not_skip_remaining_rows(repo):
    """The scan itself flips bots to RELEASED mid-round. With OFFSET paging
    every release left-shifted the following pages, so rows could be skipped
    until the next round; the keyset seek must resume exactly after the last
    seen id, so a full walk still visits every remaining row."""
    for i in range(4):  # ids 1..4 in insertion order
        repo.insert(
            _data(
                bot_id=f"desk-active-{i}",
                bot_name=f"desktop bot {i}",
                bot_type="desktop",
                device_id=f"dev-{i}",
            )
        )
    excl = ["RELEASED"]

    page1 = repo.search_bots_for_health_scan(
        bot_type="desktop", page_size=2, exclude_status_list=excl
    )
    assert [r["id"] for r in page1] == [1, 2]

    # id=1 flips to RELEASED between pages (the scan released it).
    with repo._db.orm_session() as s:
        s.query(BotModel).filter(BotModel.id == 1).update(
            {BotModel.status: "RELEASED"}
        )

    page2 = repo.search_bots_for_health_scan(
        bot_type="desktop", page_size=2, exclude_status_list=excl,
        after_id=page1[-1]["id"],
    )
    # Keyset: rows right of id=2 are untouched — id=3, id=4 both surface.
    assert [r["id"] for r in page2] == [3, 4]


def test_exclusion_shrinks_pages_not_pagination(repo):
    """Excluded statuses are filtered inside the query, so a page is always
    page_size scan-eligible rows — unlike the old memory filter, which
    fetched up to page_size rows and could yield an empty to_check batch
    while more bots remained."""
    _insert_desktop(repo, 4, status="ACTIVE")
    _insert_desktop(repo, 4, status="RELEASED")
    page1 = repo.search_bots_for_health_scan(
        bot_type="desktop", page_size=3, exclude_status_list=["RELEASED"]
    )
    assert len(page1) == 3
    assert all(r["status"] == "ACTIVE" for r in page1)


# ── query shape (the 4012 regression guards) ────────────────────────


def test_projection_is_bot_only_no_publish_field(repo, db):
    """The scan read must not carry the ac_bot_publish join: items are plain
    bot to_dict() rows with no publish key."""
    _insert_desktop(repo, 1)
    rows = repo.search_bots_for_health_scan(bot_type="desktop")
    assert len(rows) == 1
    assert "publish" not in rows[0]
    assert rows[0]["device_id"] == "dev-active-0"


def test_query_has_no_count_or_join(repo, db):
    """SQL-shape guard: one SELECT per page, reading only ac_bots — no JOIN,
    no COUNT aggregate. The user-facing search_bots emits both per page; on
    OceanBase that combination is the full-table scan that timed out."""
    from sqlalchemy import event

    _insert_desktop(repo, 1)
    captured: dict[str, list] = {"statements": []}
    engine = db._factory.kw["bind"]

    @event.listens_for(engine, "before_cursor_execute")
    def _capture(conn, cursor, statement, parameters, context, executemany):
        captured["statements"].append(statement)

    try:
        repo.search_bots_for_health_scan(bot_type="desktop")
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    stmts = [
        s for s in captured["statements"]
        if s.lstrip().upper().startswith("SELECT")
    ]
    assert len(stmts) == 1, f"expected exactly one SELECT per page, got {stmts}"
    sql = stmts[0].upper()
    assert "AC_BOT_PUBLISH" not in sql, sql
    assert "COUNT(" not in sql, sql
    assert " JOIN " not in f" {sql} ".replace("(", " ").replace(")", " "), sql


def test_query_seeks_by_keyset_without_offset(repo, db):
    """SQL-shape guard for the pagination style: pages resume via an
    ``id > :after_id`` range predicate ordered by id. (SQLAlchemy always
    emits ``LIMIT ? OFFSET ?`` on SQLite, so the keyset proof is that the
    seek predicate is present and the OFFSET parameter stays bound to 0
    on every page — an offset-paged second read would bind it non-zero.)"""
    from sqlalchemy import event

    _insert_desktop(repo, 3)
    captured: dict[str, list] = {"statements": [], "params": []}
    engine = db._factory.kw["bind"]

    @event.listens_for(engine, "before_cursor_execute")
    def _capture(conn, cursor, statement, parameters, context, executemany):
        captured["statements"].append(statement)
        captured["params"].append(parameters)

    try:
        after = repo.search_bots_for_health_scan(
            bot_type="desktop", page_size=2,
        )[-1]["id"]
        repo.search_bots_for_health_scan(
            bot_type="desktop", page_size=2, after_id=after
        )
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    seek_stmts = [
        s for s in captured["statements"]
        if s.lstrip().upper().startswith("SELECT")
    ]
    assert len(seek_stmts) == 2, seek_stmts
    seek_sql = seek_stmts[1].upper()
    assert ".ID >" in f" {seek_sql} ", seek_sql

    second_params = captured["params"][1]
    bound = (
        set(second_params.values()) if hasattr(second_params, "values")
        else set(second_params)
    )
    assert after in bound, f"seek key {after} not bound: {second_params}"
    # The OFFSET parameter never advances across pages — keyset, not paging.
    assert 0 in bound, f"offset advanced (not keyset): {second_params}"


def test_health_scan_index_created_by_create_all(db):
    """The operator migration has a create_all mirror: environments that
    build ac_bots from the model (local/singlebox) must get the same
    covering index prod applies out-of-band, or the bounded read degrades
    back to a full scan there."""
    from sqlalchemy import inspect

    inspector = inspect(db._factory.kw["bind"])
    index_names = {ix["name"] for ix in inspector.get_indexes("ac_bots")}
    assert "idx_bots_health_scan" in index_names
    # Column order must match the operator SQL exactly — tenant/env/type
    # equality filters ahead of the ordered pk.
    ix = next(
        ix for ix in inspector.get_indexes("ac_bots")
        if ix["name"] == "idx_bots_health_scan"
    )
    assert ix["column_names"] == [
        "avernet_tenant", "env", "bot_type", "is_delete", "id",
    ]
