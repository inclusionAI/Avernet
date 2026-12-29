"""Contract and SQL-shape regression tests for ``BotRepository.search_bots``.

Covers the zero-contract-change optimizations implemented in
``implementations/bot/search.py``:

- ``ac_bot_publish`` is 1:N with ``ac_bots``: multi-version service bots expand
  to one item per publish row, count matches expanded rows, and ordering keeps
  ``(ac_bots.gmt_create DESC, ac_bot_publish.gmt_create DESC)``.
- ``bot_type="personal"`` keeps the ``ac_bot_publish`` join (2A safety).
- ``bot_type="desktop"`` without ``service_status_list`` skips the
  ``ac_bot_publish`` join and cross-table secondary sort key.
- ``provider`` filtering uses correlated ``EXISTS`` with no ``DISTINCT``.
- ``collaborator_user_id`` omits redundant ``DISTINCT`` and uses explicit
  ``INNER JOIN`` when ``owner_id`` is absent; ``service_status_list`` uses
  explicit ``INNER JOIN`` on ``ac_bot_publish``.
- Two-phase narrow-key pagination (Deferred Join): Phase 1 sorts narrow key
  columns (never ``ac_bots.ext`` or ``ac_bot_publish.ext``); Phase 2 hydrates
  only the winning page's PKs.
- ``LIMIT page_size + 1`` skips ``COUNT(*)`` on single-page, exact-page,
  last-page, and empty page-1 results; when a count is needed, it runs a flat
  ``SELECT COUNT(*)`` without SQLAlchemy's wide-column subquery wrapper.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateIndex

from agentclaw.community.core.bot_collaborator.models import BotCollaboratorModel
from agentclaw.community.core.devices.repository.models import EntityDeviceBinding
from agentclaw.community.core.repository.implementations.bot.bot import BotRepository
from agentclaw.community.core.service_bot.repository.models import BotPublishModel
from agentclaw.community.core.spaces.repository.models import SpaceModel
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope
from agentclaw.community.utils.env_utils import get_current_env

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
        f"sqlite:///{tmp_path / 'bots_search.db'}",
        connect_args={"check_same_thread": False},
    )
    BotModel.__table__.create(engine)
    BotPublishModel.__table__.create(engine)
    BotCollaboratorModel.__table__.create(engine)
    EntityDeviceBinding.__table__.create(engine)
    SpaceModel.__table__.create(engine)
    return _FileSqliteDB(engine)


@pytest.fixture
def repo(db):
    return BotRepository(db)


@contextmanager
def _capture_selects(db):
    engine = db._factory.kw["bind"]
    stmts: list[str] = []

    def _on_exec(_conn, _cursor, statement, _params, _context, _many):
        if statement.lstrip().upper().startswith("SELECT"):
            stmts.append(statement)

    event.listen(engine, "before_cursor_execute", _on_exec)
    try:
        yield stmts
    finally:
        event.remove(engine, "before_cursor_execute", _on_exec)


def _bot_data(**overrides):
    base = {
        "bot_id": "bot-1",
        "bot_name": "Bot One",
        "bot_desc": "desc",
        "entity_id": "staff_x",
        "entity_type": "staff",
        "creator_id": "emp1",
        "owner_id": "emp1",
        "status": "ACTIVE",
        "owner_name": "Alice",
        "bot_type": "service",
    }
    base.update(overrides)
    return base


def _set_bot_created(db, bot_pk: int, ts: datetime) -> None:
    with db.orm_session() as s:
        s.query(BotModel).filter(BotModel.id == bot_pk).update(
            {BotModel.gmt_create: ts}
        )


def _add_publish(
    db,
    *,
    source_bot_pk: int,
    source_bot_id: str,
    version: int,
    status: str = "success",
    gmt_create: datetime | None = None,
    owner_id: str = "emp1",
) -> None:
    with db.orm_session() as s:
        s.add(
            BotPublishModel(
                source_bot_pk=source_bot_pk,
                source_bot_id=source_bot_id,
                publish_bot_id=f"{source_bot_id}.pub.{version}",
                name=f"Pub v{version}",
                owner_id=owner_id,
                status=status,
                version=version,
                last_pub_id=0,
                env=get_current_env(),
                permission_owner=owner_id,
                gmt_create=gmt_create or datetime(2026, 1, 1, 0, version, 0),
            )
        )


# ── SQL-shape guards: desktop path skips publish JOIN & cross-table sort ──


def test_desktop_search_single_page_omits_publish_join_and_count(repo, db):
    for i in range(3):
        repo.insert(
            _bot_data(
                bot_id=f"desk-{i}",
                bot_name=f"Desktop {i}",
                bot_type="desktop",
                device_id=f"dev-{i}",
            )
        )

    with _capture_selects(db) as stmts:
        total, items = repo.search_bots(bot_type="desktop", page=1, page_size=20)

    assert total == 3
    assert len(items) == 3
    assert all(item["publish"] is None for item in items)
    # Phase 1 narrow key query + Phase 2 PK hydration (no COUNT).
    assert len(stmts) == 2
    phase1 = stmts[0].upper()
    assert "AC_BOT_PUBLISH" not in phase1
    assert "COUNT(" not in phase1
    assert "DISTINCT" not in phase1
    assert "AC_BOTS.EXT" not in phase1.split("FROM")[0]
    assert "ORDER BY AC_BOTS.GMT_CREATE DESC" in phase1
    assert "AC_BOT_PUBLISH.GMT_CREATE" not in phase1


def test_desktop_search_multi_page_uses_flat_count_without_publish_join(repo, db):
    base_ts = datetime(2026, 6, 1, 12, 0, 0)
    for i in range(5):
        rec = repo.insert(
            _bot_data(
                bot_id=f"desk-{i}",
                bot_name=f"Desktop {i}",
                bot_type="desktop",
                device_id=f"dev-{i}",
            )
        )
        _set_bot_created(db, rec["id"], base_ts + timedelta(minutes=i))

    with _capture_selects(db) as stmts:
        total, items = repo.search_bots(bot_type="desktop", page=1, page_size=2)

    assert total == 5
    assert [i["bot_id"] for i in items] == ["desk-4", "desk-3"]
    # Phase 1 + flat COUNT(*) + Phase 2 PK hydration.
    assert len(stmts) == 3
    count_sql = stmts[1].upper()
    assert count_sql.lstrip().startswith("SELECT COUNT(*)")
    assert "FROM (SELECT" not in count_sql
    assert "AC_BOT_PUBLISH" not in count_sql


def test_desktop_search_empty_page_one_runs_single_narrow_query(repo, db):
    with _capture_selects(db) as stmts:
        total, items = repo.search_bots(bot_type="desktop", page=1, page_size=20)

    assert (total, items) == (0, [])
    assert len(stmts) == 1
    assert "COUNT(" not in stmts[0].upper()
    assert "AC_BOT_PUBLISH" not in stmts[0].upper()


def test_desktop_search_with_service_status_list_preserves_publish_join(repo, db):
    repo.insert(_bot_data(bot_id="desk-0", bot_type="desktop"))

    with _capture_selects(db) as stmts:
        total, items = repo.search_bots(
            bot_type="desktop",
            service_status_list=["success"],
            page=1,
            page_size=20,
        )

    assert (total, items) == (0, [])
    assert len(stmts) == 1
    sql = stmts[0].upper()
    assert "JOIN AC_BOT_PUBLISH" in sql
    assert "LEFT OUTER JOIN AC_BOT_PUBLISH" not in sql


# ── 2A contract guard: personal keeps ac_bot_publish join ────────────


def test_personal_search_retains_publish_join_for_historical_rows(repo, db):
    rec = repo.insert(_bot_data(bot_id="pers-legacy", bot_type="personal"))
    _add_publish(db, source_bot_pk=rec["id"], source_bot_id="pers-legacy", version=1)

    with _capture_selects(db) as stmts:
        total, items = repo.search_bots(bot_type="personal", page=1, page_size=10)

    assert total == 1
    assert len(items) == 1
    assert items[0]["publish"]["publish_bot_id"] == "pers-legacy.pub.1"
    assert "LEFT OUTER JOIN AC_BOT_PUBLISH" in stmts[0].upper()


# ── 1A contract guard: 1:N publish multiplicity, ordering & pagination ─


def test_multi_version_service_bot_preserves_count_order_and_dict_isolation(repo, db):
    t0 = datetime(2026, 7, 1, 10, 0, 0)
    bot_old = repo.insert(_bot_data(bot_id="svc-old", bot_type="service"))
    bot_new = repo.insert(_bot_data(bot_id="svc-new", bot_type="service"))
    _set_bot_created(db, bot_old["id"], t0)
    _set_bot_created(db, bot_new["id"], t0 + timedelta(hours=1))

    # bot_new has 3 publish versions (1:N); bot_old has 1 publish version.
    for v in (1, 2, 3):
        _add_publish(
            db,
            source_bot_pk=bot_new["id"],
            source_bot_id="svc-new",
            version=v,
            gmt_create=t0 + timedelta(hours=2, minutes=v),
        )
    _add_publish(
        db,
        source_bot_pk=bot_old["id"],
        source_bot_id="svc-old",
        version=1,
        gmt_create=t0 + timedelta(hours=5),
    )

    # Page 1 (size 2) of 4 total rows: triggers flat COUNT(*) + Phase 2 hydration.
    with _capture_selects(db) as p1_stmts:
        total1, items1 = repo.search_bots(bot_type="service", page=1, page_size=2)

    assert total1 == 4
    assert [(i["bot_id"], i["publish"]["version"]) for i in items1] == [
        ("svc-new", 3),
        ("svc-new", 2),
    ]
    # Returned dicts for the same bot_pk must not alias each other.
    items1[0]["can_delete_bot"] = True
    assert "can_delete_bot" not in items1[1]

    # Phase 1 sorts narrow keys only (no wide ext/description projection).
    phase1_proj = p1_stmts[0].upper().split("FROM")[0]
    assert "AC_BOTS.EXT" not in phase1_proj
    assert "AC_BOT_PUBLISH.EXT" not in phase1_proj
    assert "AC_BOT_PUBLISH.DESCRIPTION" not in phase1_proj
    assert "ORDER BY AC_BOTS.GMT_CREATE DESC, AC_BOT_PUBLISH.GMT_CREATE DESC" in p1_stmts[0].upper()
    # Flat COUNT(*) without derived-table subquery wrapper.
    count_sql = p1_stmts[1].upper()
    assert count_sql.lstrip().startswith("SELECT COUNT(*)")
    assert "FROM (SELECT" not in count_sql

    # Page 2 (size 2) hits exact end: skips COUNT(*) completely!
    with _capture_selects(db) as p2_stmts:
        total2, items2 = repo.search_bots(bot_type="service", page=2, page_size=2)

    assert total2 == 4
    assert [(i["bot_id"], i["publish"]["version"]) for i in items2] == [
        ("svc-new", 1),
        ("svc-old", 1),
    ]
    assert not any("COUNT(" in s.upper() for s in p2_stmts)

    # Page 3 (out-of-range): still reports exact total=4 with empty items.
    with _capture_selects(db) as p3_stmts:
        total3, items3 = repo.search_bots(bot_type="service", page=3, page_size=2)

    assert (total3, items3) == (4, [])
    assert any(s.upper().lstrip().startswith("SELECT COUNT(*)") for s in p3_stmts)
    assert not any("FROM (SELECT" in s.upper() for s in p3_stmts)


def test_exact_page_size_boundary_skips_count(repo, db):
    for i in range(2):
        repo.insert(_bot_data(bot_id=f"b-{i}", bot_type="service"))

    with _capture_selects(db) as stmts:
        total, items = repo.search_bots(bot_type="service", page=1, page_size=2)

    assert total == 2
    assert len(items) == 2
    assert not any("COUNT(" in s.upper() for s in stmts)


def test_out_of_range_page_on_empty_result_and_zero_page_size(repo, db):
    total_empty, items_empty = repo.search_bots(bot_type="desktop", page=2, page_size=10)
    assert (total_empty, items_empty) == (0, [])

    repo.insert(_bot_data(bot_id="b-zero", bot_type="desktop"))
    total_zero, items_zero = repo.search_bots(bot_type="desktop", page=1, page_size=0)
    assert (total_zero, items_zero) == (1, [])


# ── provider EXISTS & collaborator DISTINCT removal ──────────────────


def test_provider_filter_uses_exists_without_distinct_and_deduplicates_bindings(
    repo, db
):
    repo.insert(_bot_data(bot_id="b-arca", device_id="dev-shared"))
    repo.insert(_bot_data(bot_id="b-no-dev", device_id=None))
    env = get_current_env()
    # Multiple matching binding rows for the same device_id must NOT duplicate the bot.
    with db.orm_session() as s:
        for idx in range(3):
            s.add(
                EntityDeviceBinding(
                    entity_id=f"emp{idx}",
                    entity_type="staff",
                    device_id="dev-shared",
                    device_provider="arca",
                    env=env,
                    device_props="{}",
                    status="ACTIVE",
                    applied_by="emp1",
                )
            )

    with _capture_selects(db) as stmts:
        total, items = repo.search_bots(provider="arca", page=1, page_size=10)

    assert total == 1
    assert [i["bot_id"] for i in items] == ["b-arca"]
    phase1 = stmts[0].upper()
    assert "EXISTS (" in phase1
    assert "DISTINCT" not in phase1
    assert "OUTER JOIN AC_ENTITY_DEVICE_BINDING" not in phase1


def test_collaborator_queries_omit_distinct_and_inner_join_when_owner_absent(repo, db):
    rec = repo.insert(_bot_data(bot_id="b-collab", owner_id="owner1"))
    env = get_current_env()
    with db.orm_session() as s:
        s.add(
            BotCollaboratorModel(
                bot_pk=rec["id"],
                bot_id="b-collab",
                owner_id="owner1",
                user_id="collab1",
                user_name="Collab One",
                role="member",
                operator_id="owner1",
                env=env,
            )
        )

    # collaborator_user_id only -> explicit INNER JOIN, no DISTINCT.
    with _capture_selects(db) as collab_only_stmts:
        total, items = repo.search_bots(collaborator_user_id="collab1", page=1, page_size=10)

    assert total == 1
    assert items[0]["bot_id"] == "b-collab"
    assert items[0]["user_role"] == "member"
    sql = collab_only_stmts[0].upper()
    assert "DISTINCT" not in sql
    assert "JOIN AC_BOT_COLLABORATOR" in sql
    assert "LEFT OUTER JOIN AC_BOT_COLLABORATOR" not in sql

    # owner_id + collaborator_user_id -> LEFT OUTER JOIN, no DISTINCT.
    with _capture_selects(db) as combined_stmts:
        total2, items2 = repo.search_bots(
            owner_id="collab1", collaborator_user_id="collab1", page=1, page_size=10
        )

    assert total2 == 1
    assert items2[0]["user_role"] == "member"
    combined_sql = combined_stmts[0].upper()
    assert "DISTINCT" not in combined_sql
    assert "LEFT OUTER JOIN AC_BOT_COLLABORATOR" in combined_sql


def test_service_status_list_uses_inner_join_and_flat_count(repo, db):
    for i in range(3):
        rec = repo.insert(_bot_data(bot_id=f"svc-{i}", bot_type="service"))
        _add_publish(
            db,
            source_bot_pk=rec["id"],
            source_bot_id=f"svc-{i}",
            version=1,
            status="success",
        )

    with _capture_selects(db) as stmts:
        total, items = repo.search_bots(
            service_status_list=["success"], page=1, page_size=2
        )

    assert total == 3
    assert len(items) == 2
    assert "JOIN AC_BOT_PUBLISH" in stmts[0].upper()
    assert "LEFT OUTER JOIN AC_BOT_PUBLISH" not in stmts[0].upper()
    assert stmts[1].upper().lstrip().startswith("SELECT COUNT(*)")
    assert "FROM (SELECT" not in stmts[1].upper()


# ── Tenant isolation across Phase 1, flat COUNT(*), and Phase 2 ─────


def test_search_bots_tenant_isolation_across_multipage_and_count(repo, db):
    with avernet_tenant_scope("tenant-a"):
        for i in range(3):
            repo.insert(_bot_data(bot_id=f"ta-{i}", bot_type="desktop"))
    with avernet_tenant_scope("tenant-b"):
        for i in range(2):
            repo.insert(_bot_data(bot_id=f"tb-{i}", bot_type="desktop"))

    with avernet_tenant_scope("tenant-a"):
        with _capture_selects(db) as stmts:
            total, items = repo.search_bots(bot_type="desktop", page=1, page_size=2)

    assert total == 3
    assert len(items) == 2
    assert all(i["bot_id"].startswith("ta-") for i in items)
    assert len(stmts) == 3
    assert all("AVERNET_TENANT" in s.upper() for s in stmts)


# ── Index declaration, create_all parity & operator migration DDL ────


def test_search_bots_gc_index_declared_on_bot_model():
    """BotModel declares idx_bots_search_gc with exact column order and keeps
    all existing ac_bots indexes intact."""
    indexes_by_name = {ix.name: ix for ix in BotModel.__table__.indexes}

    search_ix = indexes_by_name.get("idx_bots_search_gc")
    assert search_ix is not None
    assert [col.name for col in search_ix.columns] == [
        "avernet_tenant",
        "env",
        "bot_type",
        "is_delete",
        "gmt_create",
    ]
    assert not search_ix.unique

    health_ix = indexes_by_name.get("idx_bots_health_scan")
    assert health_ix is not None
    assert [col.name for col in health_ix.columns] == [
        "avernet_tenant",
        "env",
        "bot_type",
        "is_delete",
        "id",
    ]
    assert not health_ix.unique

    candidate_ix = indexes_by_name.get("idx_bot_knowledge_candidates")
    assert candidate_ix is not None
    assert [col.name for col in candidate_ix.columns] == [
        "avernet_tenant",
        "env",
        "space_id",
        "is_delete",
        "id",
    ]
    assert not candidate_ix.unique


def test_search_bots_gc_index_created_by_create_all(db):
    """create_all installs idx_bots_search_gc on new tables alongside existing
    ac_bots indexes with exact column ordering."""
    inspector = inspect(db._factory.kw["bind"])
    indexes = {ix["name"]: ix for ix in inspector.get_indexes("ac_bots")}

    assert "idx_bots_search_gc" in indexes
    assert indexes["idx_bots_search_gc"]["column_names"] == [
        "avernet_tenant",
        "env",
        "bot_type",
        "is_delete",
        "gmt_create",
    ]
    assert not indexes["idx_bots_search_gc"]["unique"]

    assert "idx_bots_health_scan" in indexes
    assert indexes["idx_bots_health_scan"]["column_names"] == [
        "avernet_tenant",
        "env",
        "bot_type",
        "is_delete",
        "id",
    ]
    assert "idx_bot_knowledge_candidates" in indexes
    assert indexes["idx_bot_knowledge_candidates"]["column_names"] == [
        "avernet_tenant",
        "env",
        "space_id",
        "is_delete",
        "id",
    ]


def test_search_bots_gc_operator_migration_matches_orm_and_preserves_indexes(db):
    """Operator migration DDL matches the ORM mirror, includes preflight and
    commented rollback guidance, and applies cleanly to an existing table."""
    migration = (
        Path(__file__).resolve().parents[4]
        / "src/agentclaw/community/core/bot_management/sql"
        / "2026_12_29_search_bots_gmt_create_index.sql"
    )
    sql_text = migration.read_text(encoding="utf-8")
    assert "SHOW INDEX FROM ac_bots;" in sql_text
    assert "-- DROP INDEX idx_bots_search_gc ON ac_bots;" in sql_text

    active_ddl = (
        "\n".join(
            line
            for line in sql_text.splitlines()
            if not line.lstrip().startswith("--")
        )
        .strip()
        .rstrip(";")
    )
    orm_index = next(
        ix for ix in BotModel.__table__.indexes if ix.name == "idx_bots_search_gc"
    )
    assert " ".join(active_ddl.split()) == " ".join(
        str(CreateIndex(orm_index).compile(dialect=mysql.dialect())).split()
    )

    engine = db._factory.kw["bind"]
    orm_index.drop(engine)
    assert "idx_bots_search_gc" not in {
        ix["name"] for ix in inspect(engine).get_indexes("ac_bots")
    }

    with engine.begin() as conn:
        conn.exec_driver_sql(active_ddl)

    indexes = {ix["name"]: ix for ix in inspect(engine).get_indexes("ac_bots")}
    assert indexes["idx_bots_search_gc"]["column_names"] == [
        "avernet_tenant",
        "env",
        "bot_type",
        "is_delete",
        "gmt_create",
    ]
    assert not indexes["idx_bots_search_gc"]["unique"]
    assert "idx_bots_health_scan" in indexes
    assert "idx_bot_knowledge_candidates" in indexes
    assert inspect(engine).get_unique_constraints("ac_bots")[0]["name"] == (
        "uk_bot_id_entity_id_env_tenant"
    )
