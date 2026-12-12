"""Unified BotPublish repository — behavior + contract.

Round-3/session-4 criteria: single ORM body, 13-method
``BotPublishRepositoryProtocol`` parity. Covers the prod-parity
guarantees: plain INSERT (no upsert despite uk_oi_p_b_v), single
optimistic-lock UPDATEs (wrong source-status → None, no row touched),
and single hard DELETE.
"""
from contextlib import contextmanager
from datetime import datetime
from threading import Event, Thread, current_thread

import pytest
from sqlalchemy import create_engine, event as sqlalchemy_event
from sqlalchemy.orm import sessionmaker

from agentclaw.community.core.base import Base
from agentclaw.community.core.models.skill import Skill
from agentclaw.community.core.skill_center.errors import SkillOfflineError
from agentclaw.community.core.service_bot.repository.models import (
    BotPublishModel,
    PublishStatus,
)
from agentclaw.community.core.service_bot.repository.config_artifact_offload import (
    ARTIFACT_KEY,
    ARTIFACT_OSS_MARKER,
    ARTIFACT_OSS_THRESHOLD_BYTES,
    ConfigArtifactOffloader,
)
from agentclaw.community.core.service_bot.services.service_artifact_lineage_reader import (
    ServiceArtifactLineageReader,
)
from agentclaw.community.core.repository.implementations.publishing.bot_publish import BotPublishRepository
from agentclaw.community.plugin_api.models import BotModel

pytestmark = pytest.mark.integration


class _FileSqliteDB:
    def __init__(self, engine):
        self._factory = sessionmaker(
            bind=engine, autocommit=False, autoflush=False
        )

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
    transactional_orm_session = orm_session


@pytest.fixture
def repo(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'bp.db'}",
        connect_args={"check_same_thread": False},
    )
    BotPublishModel.__table__.create(engine)
    # The offloader is DI-provided in prod; parity tests wrap the in-memory fake.
    return BotPublishRepository(
        _FileSqliteDB(engine), offload=ConfigArtifactOffloader(_FakeOSS())
    )


def _data(**overrides):
    base = dict(
        source_bot_pk=1,
        source_bot_id="src-bot",
        publish_bot_id="src-bot.pub.1",
        name="My Bot",
        description="desc",
        owner_id="emp001",
        owner_name="Alice",
        status="DRAFT",
        version=1,
        last_pub_id=0,
        env="dev",
        ext={"k": "v"},
        permission_owner="emp001",
    )
    base.update(overrides)
    return base


def _full_repo(tmp_path, oss=None):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'bp-full.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    return BotPublishRepository(
        _FileSqliteDB(engine),
        offload=ConfigArtifactOffloader(oss or _FakeOSS()),
    )


def _seed_service_bot_and_skill(repo, *, deleted=False, offline=False):
    with repo._db.orm_session() as session:
        bot = BotModel(
            bot_id="src-bot",
            bot_name="Service",
            entity_id="emp001",
            entity_type="staff",
            creator_id="emp001",
            owner_id="emp001",
            active_engine="teclaw",
            status="ACTIVE",
            is_delete=1 if deleted else 0,
            env="dev",
            bot_type="service",
        )
        skill = Skill(
            name="center",
            git_path="center://center",
            skill_uuid="11111111-1111-4111-8111-111111111111",
            offline_at=(datetime(2026, 8, 30) if offline else None),
            env="dev",
        )
        session.add_all((bot, skill))
        session.flush()
        return int(bot.id), str(skill.skill_uuid)


# ── insert (plain INSERT — no upsert) ───────────────────────────────

def test_insert_and_get_by_id(repo):
    rec = repo.insert(_data())
    assert rec.id > 0
    assert rec.name == "My Bot"
    assert rec.ext == {"k": "v"}
    got = repo.get_by_id(rec.id)
    assert got.id == rec.id


def test_insert_is_plain_not_upsert(repo):
    """Same (owner_id, publish_bot_id, version) inserts a 2nd row,
    not an upsert (prod parity — versioned/append-only)."""
    a = repo.insert(_data())
    b = repo.insert(_data())
    assert a.id != b.id
    rows = repo.list_by_owner("emp001", "dev")
    assert len(rows) == 2


def test_get_by_id_missing(repo):
    assert repo.get_by_id(999999) is None


# ── queries ─────────────────────────────────────────────────────────

def test_query_methods(repo):
    r = repo.insert(_data(status="RELEASE", version=2, last_pub_id=42))
    other = repo.insert(
        _data(
            source_bot_pk=2,
            source_bot_id="other",
            publish_bot_id="other.pub.1",
            version=1,
        )
    )
    assert repo.get_by_publish_bot_id(
        "src-bot.pub.1", "emp001", "dev"
    ).id == r.id
    assert repo.get_by_publish_bot_id(
        "src-bot.pub.1", "emp001", "dev", publish_status="RELEASE"
    ).id == r.id
    assert repo.get_by_publish_bot_id_and_version(
        "src-bot.pub.1", "emp001", 2, "dev"
    ).id == r.id
    assert [x.id for x in repo.list_by_source_bot(1, "dev")] == [r.id]
    assert {x.id for x in repo.list_by_source_bots([1, 2], "dev")} == {
        r.id,
        other.id,
    }
    assert repo.list_by_source_bots([], "dev") == []
    assert [x.id for x in repo.list_by_status("RELEASE", "dev")] == [
        r.id
    ]
    assert repo.get_by_last_pub_id(42).id == r.id


def test_query_env_isolation(repo):
    repo.insert(_data(env="dev"))
    repo.insert(_data(env="pre"))
    assert len(repo.list_by_owner("emp001", "dev")) == 1
    assert len(repo.list_by_owner("emp001", "pre")) == 1


# ── draft lookup (owner-agnostic, for teclaw artifact recording) ─────

_DRAFT = PublishStatus.DRAFT  # "draft" — the stored enum value


def test_get_draft_by_publish_bot_id_returns_latest_draft(repo):
    # Two DRAFT versions for the same publish_bot_id → highest version wins.
    repo.insert(_data(publish_bot_id="t-bot", status=_DRAFT, version=1))
    hi = repo.insert(_data(publish_bot_id="t-bot", status=_DRAFT, version=2))
    got = repo.get_draft_by_publish_bot_id("t-bot", "dev")
    assert got is not None and got.id == hi.id


def test_get_draft_by_publish_bot_id_is_owner_agnostic(repo):
    # No owner filter: a draft created under a different owner is still found.
    r = repo.insert(
        _data(publish_bot_id="t-bot", owner_id="creator", status=_DRAFT)
    )
    assert repo.get_draft_by_publish_bot_id("t-bot", "dev").id == r.id


def test_get_draft_by_publish_bot_id_skips_non_draft_and_other_env(repo):
    # Non-DRAFT status and other env are both excluded → None.
    repo.insert(
        _data(publish_bot_id="t-bot", status=PublishStatus.RELEASED, version=3)
    )
    repo.insert(_data(publish_bot_id="t-bot", status=_DRAFT, env="pre"))
    assert repo.get_draft_by_publish_bot_id("t-bot", "dev") is None
    # No row at all → None.
    assert repo.get_draft_by_publish_bot_id("missing", "dev") is None


# ── optimistic-lock updates ─────────────────────────────────────────

def test_update_status_optimistic_match(repo):
    r = repo.insert(_data(status="DRAFT"))
    out = repo.update_status(r.id, "RELEASE", source_status="DRAFT")
    assert out is not None
    assert out.status == "RELEASE"


def test_update_status_optimistic_mismatch_returns_none(repo):
    r = repo.insert(_data(status="DRAFT"))
    # source_status doesn't match current → 0 rows → None, no change.
    out = repo.update_status(r.id, "RELEASE", source_status="RELEASE")
    assert out is None
    assert repo.get_by_id(r.id).status == "DRAFT"


def test_update_status_no_guard(repo):
    r = repo.insert(_data(status="DRAFT"))
    out = repo.update_status(r.id, "FAIL")
    assert out.status == "FAIL"


def test_update_status_with_ext(repo):
    r = repo.insert(_data(status="DRAFT"))
    out = repo.update_status_with_ext(
        r.id, "RELEASE", {"trace": "abc"}, source_status="DRAFT"
    )
    assert out.status == "RELEASE"
    assert out.ext == {"trace": "abc"}
    # mismatch path
    assert repo.update_status_with_ext(
        r.id, "X", {"y": 1}, source_status="DRAFT"
    ) is None


def test_compare_and_set_ext_updates_only_matching_snapshot(repo):
    rec = repo.insert(_data(ext={"service_bot_config": {"device_count": 2}}))

    updated = repo.compare_and_set_ext(
        publish_id=rec.id,
        expected_ext={"service_bot_config": {"device_count": 2}},
        ext={
            "service_bot_config": {"device_count": 2},
            "sbot_use_default_image": True,
        },
    )

    assert updated is not None
    assert updated.ext == {
        "service_bot_config": {"device_count": 2},
        "sbot_use_default_image": True,
    }


def test_compare_and_set_ext_rejects_stale_snapshot(repo):
    rec = repo.insert(_data(ext={"concurrent": "new"}))

    updated = repo.compare_and_set_ext(
        publish_id=rec.id,
        expected_ext={"concurrent": "old"},
        ext={"sbot_pin_image": True, "sbot_docker_image": "arca:v2"},
    )

    assert updated is None
    assert repo.get_by_id(rec.id).ext == {"concurrent": "new"}


def test_compare_and_set_ext_supports_null_expected_ext(repo):
    rec = repo.insert(_data(ext=None))

    updated = repo.compare_and_set_ext(
        publish_id=rec.id,
        expected_ext=None,
        ext={"sbot_runtime_kind": "arca"},
    )

    assert updated is not None
    assert updated.ext == {"sbot_runtime_kind": "arca"}


def test_compare_and_set_status_with_ext_guards_both_snapshots(repo):
    rec = repo.insert(_data(status="DRAFT", ext={"concurrent": "preserve"}))

    updated = repo.compare_and_set_status_with_ext(
        publish_id=rec.id,
        source_status="DRAFT",
        target_status="BUILT",
        expected_ext={"concurrent": "preserve"},
        ext={"concurrent": "preserve", "build": {"done": True}},
    )
    assert updated is not None
    assert updated.status == "BUILT"

    stale = repo.compare_and_set_status_with_ext(
        publish_id=rec.id,
        source_status="BUILT",
        target_status="SUCCESS",
        expected_ext={"concurrent": "preserve"},
        ext={"lost": "update"},
    )
    assert stale is None
    persisted = repo.get_by_id(rec.id)
    assert persisted.status == "BUILT"
    assert persisted.ext == {"concurrent": "preserve", "build": {"done": True}}


def test_update_version_and_last_pub_id(repo):
    r = repo.insert(_data(version=1))
    out = repo.update_version(r.id, 5, status="RELEASE")
    assert out.version == 5 and out.status == "RELEASE"
    out2 = repo.update_last_pub_id(r.id, 777)
    assert out2.last_pub_id == 777


# ── delete (single hard DELETE) ─────────────────────────────────────

def test_delete_is_hard(repo):
    r = repo.insert(_data())
    assert repo.delete(r.id) is True
    assert repo.get_by_id(r.id) is None
    assert repo.delete(r.id) is False



def test_get_latest_by_source_bot_id_and_owner_and_status_returns_latest_id(repo):
    repo.insert(_data(source_bot_id="src-1", owner_id="emp001", status="SUCCESS", env="dev"))
    latest = repo.insert(_data(source_bot_id="src-1", owner_id="emp001", status="SUCCESS", env="dev", version=2))
    repo.insert(_data(source_bot_id="src-1", owner_id="emp001", status="FAILED", env="dev", version=3))
    repo.insert(_data(source_bot_id="src-1", owner_id="other", status="SUCCESS", env="dev", version=4))
    repo.insert(_data(source_bot_id="src-1", owner_id="emp001", status="SUCCESS", env="pre", version=5))

    got = repo.get_latest_by_source_bot_id_and_owner_and_status(
        source_bot_id="src-1",
        owner_id="emp001",
        status="SUCCESS",
        env="dev",
    )

    assert got is not None
    assert got.id == latest.id


def test_get_latest_by_source_bot_id_and_owner_and_status_returns_none_when_missing(repo):
    repo.insert(_data(source_bot_id="src-1", owner_id="emp001", status="SUCCESS", env="dev"))

    got = repo.get_latest_by_source_bot_id_and_owner_and_status(
        source_bot_id="src-missing",
        owner_id="emp001",
        status="SUCCESS",
        env="dev",
    )

    assert got is None


def test_source_bot_pk_queries_ignore_owner_snapshot(repo):
    first = repo.insert(
        _data(source_bot_pk=9, owner_id="owner-a", status="SUCCESS", version=1)
    )
    latest = repo.insert(
        _data(source_bot_pk=9, owner_id="owner-b", status="SUCCESS", version=2)
    )
    repo.insert(
        _data(source_bot_pk=10, owner_id="owner-b", status="SUCCESS", version=3)
    )

    assert repo.get_by_source_bot_and_version(9, 1, "dev").id == first.id
    assert repo.get_latest_by_source_bot(9, "dev").id == latest.id
    assert repo.get_latest_by_source_bot_and_status(9, "SUCCESS", "dev").id == latest.id


def test_get_latest_success_by_source_bot_id_owner_agnostic_returns_latest(repo):
    """Multi-instance bot_id → binding_id resolution: latest success row,
    owner-agnostic (org bot entity_id may differ from create owner_id)."""
    repo.insert(_data(source_bot_id="src-1", owner_id="emp001", status="success", env="dev"))
    latest = repo.insert(
        _data(source_bot_id="src-1", owner_id="other-owner", status="success", env="dev", version=2)
    )
    repo.insert(_data(source_bot_id="src-1", owner_id="emp001", status="failed", env="dev", version=3))
    repo.insert(_data(source_bot_id="src-1", owner_id="emp001", status="success", env="pre", version=4))

    got = repo.get_latest_success_by_source_bot_id("src-1", "dev")

    assert got is not None
    assert got.id == latest.id


def test_get_latest_success_by_source_bot_id_returns_none_when_no_success(repo):
    repo.insert(_data(source_bot_id="src-1", owner_id="emp001", status="failed", env="dev"))

    assert repo.get_latest_success_by_source_bot_id("src-1", "dev") is None
    assert repo.get_latest_success_by_source_bot_id("src-missing", "dev") is None


def test_get_latest_built_by_source_bot_id_owner_agnostic_returns_latest(repo):
    """Eval 区版本锚定：latest non-online (built/validating) row, owner-agnostic."""
    repo.insert(_data(source_bot_id="src-1", owner_id="emp001", status="built", env="dev"))
    latest = repo.insert(
        _data(source_bot_id="src-1", owner_id="other-owner", status="built", env="dev", version=2)
    )
    repo.insert(_data(source_bot_id="src-1", owner_id="emp001", status="success", env="dev", version=3))
    repo.insert(_data(source_bot_id="src-1", owner_id="emp001", status="built", env="pre", version=4))

    got = repo.get_latest_built_by_source_bot_id("src-1", "dev")

    assert got is not None
    assert got.id == latest.id


def test_get_latest_built_by_source_bot_id_includes_validating(repo):
    """status=validating 也属于非上线版本，应被查到。"""
    repo.insert(_data(source_bot_id="src-1", owner_id="emp001", status="success", env="dev", version=1))
    validating = repo.insert(
        _data(source_bot_id="src-1", owner_id="emp001", status="validating", env="dev", version=2)
    )

    got = repo.get_latest_built_by_source_bot_id("src-1", "dev")

    assert got is not None
    assert got.id == validating.id


def test_get_latest_built_by_source_bot_id_prefers_higher_id_across_statuses(repo):
    """built 和 validating 都存在时，返回 id 更大的那一条。"""
    built = repo.insert(
        _data(source_bot_id="src-1", owner_id="emp001", status="built", env="dev", version=1)
    )
    validating = repo.insert(
        _data(source_bot_id="src-1", owner_id="emp001", status="validating", env="dev", version=2)
    )

    got = repo.get_latest_built_by_source_bot_id("src-1", "dev")

    assert got is not None
    assert got.id == validating.id  # id 更大


def test_get_latest_built_by_source_bot_id_returns_none_when_no_built(repo):
    repo.insert(_data(source_bot_id="src-1", owner_id="emp001", status="success", env="dev"))

    assert repo.get_latest_built_by_source_bot_id("src-1", "dev") is None
    assert repo.get_latest_built_by_source_bot_id("src-missing", "dev") is None


# ── get_draft_by_source_bot_id ─────────────────────────────────────


def test_get_draft_by_source_bot_id_returns_draft(repo):
    repo.insert(_data(source_bot_id="src-1", status="built", env="dev"))
    draft = repo.insert(_data(source_bot_id="src-1", status="draft", version=2, env="dev"))

    result = repo.get_draft_by_source_bot_id("src-1", "dev")
    assert result is not None
    assert result.id == draft.id
    assert result.status == "draft"


def test_get_draft_by_source_bot_id_returns_latest_draft(repo):
    """多条 DRAFT 记录时返回 id 最大的。"""
    repo.insert(_data(source_bot_id="src-1", status="draft", env="dev"))
    later = repo.insert(_data(source_bot_id="src-1", status="draft", version=2, env="dev"))

    result = repo.get_draft_by_source_bot_id("src-1", "dev")
    assert result is not None
    assert result.id == later.id


def test_get_draft_by_source_bot_id_returns_none_when_no_draft(repo):
    repo.insert(_data(source_bot_id="src-1", status="built", env="dev"))

    assert repo.get_draft_by_source_bot_id("src-1", "dev") is None
    assert repo.get_draft_by_source_bot_id("src-missing", "dev") is None


def test_get_draft_by_source_bot_id_filters_by_env(repo):
    repo.insert(_data(source_bot_id="src-1", status="draft", env="dev"))
    repo.insert(_data(source_bot_id="src-1", status="draft", version=2, env="prod"))

    result = repo.get_draft_by_source_bot_id("src-1", "dev")
    assert result is not None
    assert result.env == "dev"


# ── config_artifact OSS offload ─────────────────────────────────────
#
# When ``ext['config_artifact']`` serializes past the inline TEXT-column
# threshold, the repository stashes its JSON in object storage and stores a
# self-describing marker instead, transparently re-inlining on read. The fake
# below is a minimal in-memory ObjectStoragePlugin covering the slice the repo
# uses (put/get/delete/list).


class _FakeOSS:
    """In-memory object store; records put_object calls for assertions."""

    def __init__(self):
        self.store: dict[str, bytes] = {}
        self.put_calls = 0

    def put_object(self, key: str, content) -> bool:
        self.put_calls += 1
        if isinstance(content, str):
            content = content.encode("utf-8")
        self.store[key] = content
        return True

    def get_object(self, key: str):
        return self.store.get(key)

    def delete_object(self, key: str) -> bool:
        self.store.pop(key, None)
        return True

    def list_objects(self, prefix: str, max_keys: int = 1000):
        return [k for k in self.store if k.startswith(prefix)][:max_keys]


class _FakeOSSPutFails(_FakeOSS):
    def put_object(self, key: str, content) -> bool:
        self.put_calls += 1
        return False


def _repo_with(engine_tmp, oss):
    engine = create_engine(
        f"sqlite:///{engine_tmp / 'bp.db'}",
        connect_args={"check_same_thread": False},
    )
    BotPublishModel.__table__.create(engine)
    return BotPublishRepository(
        _FileSqliteDB(engine), offload=ConfigArtifactOffloader(oss)
    )


@pytest.fixture
def oss():
    return _FakeOSS()


@pytest.fixture
def repo_oss(tmp_path, oss):
    return _repo_with(tmp_path, oss)


def _big_artifact():
    """A serialized artifact comfortably over the inline threshold."""
    return {
        "schema_version": 4,
        "engine_type": "openclaw",
        "blob": "x" * (ARTIFACT_OSS_THRESHOLD_BYTES + 2048),
    }


def _small_artifact():
    return {"schema_version": 4, "engine_type": "openclaw", "blob": "tiny"}


def _raw_ext(repo, publish_id):
    """The ext JSON actually persisted in the column (unresolved), as a dict."""
    import json

    with repo._db.orm_session() as db:
        row = (
            db.query(BotPublishModel.ext)
            .filter(BotPublishModel.id == publish_id)
            .first()
        )
    return json.loads(row[0]) if row and row[0] else None


def test_small_artifact_stays_inline(repo_oss, oss):
    art = _small_artifact()
    rec = repo_oss.insert(_data(ext={"config_artifact": art}))
    # No offload: nothing written to object storage, no marker in the column.
    assert oss.put_calls == 0
    assert oss.store == {}
    raw = _raw_ext(repo_oss, rec.id)
    assert ARTIFACT_KEY in raw and ARTIFACT_OSS_MARKER not in raw
    # Read path returns the artifact unchanged.
    assert repo_oss.get_by_id(rec.id).ext["config_artifact"] == art


def test_large_artifact_offloaded_and_reinlined(repo_oss, oss):
    art = _big_artifact()
    rec = repo_oss.insert(_data(ext={"config_artifact": art, "keep": "me"}))
    # Offloaded exactly once, under this record's prefix.
    assert oss.put_calls == 1
    keys = list(oss.store)
    assert len(keys) == 1
    assert keys[0].startswith(f"teclaw/dev/bot_publish/{rec.id}/")
    # Column holds the marker (self-describing), NOT the inline artifact.
    raw = _raw_ext(repo_oss, rec.id)
    assert ARTIFACT_KEY not in raw
    marker = raw[ARTIFACT_OSS_MARKER]
    assert marker["offloaded"] is True
    assert marker["oss_key"] == keys[0]
    assert marker["size_bytes"] > ARTIFACT_OSS_THRESHOLD_BYTES
    assert "note" in marker
    assert raw["keep"] == "me"  # sibling ext fields untouched
    # Every read path re-inlines the full artifact and hides the marker.
    for got in (
        repo_oss.get_by_id(rec.id),
        repo_oss.get_by_publish_bot_id("src-bot.pub.1", "emp001", "dev"),
        repo_oss.list_by_owner("emp001", "dev")[0],
    ):
        assert got.ext["config_artifact"] == art
        assert got.ext["keep"] == "me"
        assert ARTIFACT_OSS_MARKER not in got.ext


def test_offload_via_update_status_with_ext(repo_oss, oss):
    rec = repo_oss.insert(_data(status="DRAFT", ext={"k": "v"}))
    assert oss.put_calls == 0
    out = repo_oss.update_status_with_ext(
        rec.id, "BUILT", {"config_artifact": _big_artifact()},
        source_status="DRAFT",
    )
    assert out.status == "BUILT"
    assert out.ext["config_artifact"] == _big_artifact()
    assert oss.put_calls == 1


def test_rejected_update_does_not_upload(repo_oss, oss):
    rec = repo_oss.insert(_data(status="DRAFT"))
    # source_status mismatch → 0 rows updated → artifact must NOT be uploaded.
    out = repo_oss.update_status_with_ext(
        rec.id, "BUILT", {"config_artifact": _big_artifact()},
        source_status="BUILT",
    )
    assert out is None
    assert oss.put_calls == 0
    assert oss.store == {}


def test_rewrite_new_content_and_delete_sweeps_all(repo_oss, oss):
    rec = repo_oss.insert(_data(status="DRAFT", ext={"config_artifact": _big_artifact()}))
    v2 = {**_big_artifact(), "blob": "y" * (ARTIFACT_OSS_THRESHOLD_BYTES + 4096)}
    repo_oss.update_status_with_ext(
        rec.id, "DRAFT", {"config_artifact": v2}, source_status="DRAFT",
    )
    # Content-addressed: two distinct versions coexist under the prefix.
    assert len(oss.store) == 2
    # Latest read returns the newest content.
    assert repo_oss.get_by_id(rec.id).ext["config_artifact"] == v2
    # Delete sweeps every version under the record's prefix.
    assert repo_oss.delete(rec.id) is True
    assert oss.store == {}


def test_delete_without_offload_leaves_store_untouched(repo_oss, oss):
    rec = repo_oss.insert(_data(ext={"config_artifact": _small_artifact()}))
    assert oss.store == {}
    assert repo_oss.delete(rec.id) is True
    assert oss.store == {}


def test_offload_put_failure_raises_and_rolls_back(tmp_path):
    fake = _FakeOSSPutFails()
    repo = _repo_with(tmp_path, fake)
    with pytest.raises(RuntimeError):
        repo.insert(_data(ext={"config_artifact": _big_artifact()}))
    # The insert transaction rolled back — no half-written row persisted.
    assert repo.list_by_owner("emp001", "dev") == []


def test_write_strips_stale_marker_end_to_end(repo_oss, oss):
    # A caller hands ext carrying BOTH a fresh inline artifact and a stale marker
    # (the degrade-path shape). The write must persist only the inline artifact,
    # and the read must never fetch the stale key. Exercised through the public
    # API, not the private helper.
    rec = repo_oss.insert(_data(status="DRAFT"))
    repo_oss.update_status_with_ext(
        rec.id, "DRAFT",
        {
            "config_artifact": _small_artifact(),
            "config_artifact_oss": {"oss_key": "stale/key", "offloaded": True},
        },
        source_status="DRAFT",
    )
    raw = _raw_ext(repo_oss, rec.id)
    assert ARTIFACT_OSS_MARKER not in raw
    assert raw["config_artifact"] == _small_artifact()
    got = repo_oss.get_by_id(rec.id)
    assert got.ext["config_artifact"] == _small_artifact()
    assert oss.store == {}  # stale key never fetched


def test_update_source_none_existing_row_uploads(repo_oss, oss):
    # source_status=None against an existing row still takes the write (affected
    # > 0) → the large artifact IS uploaded.
    rec = repo_oss.insert(_data(status="DRAFT"))
    out = repo_oss.update_status_with_ext(
        rec.id, "DRAFT", {"config_artifact": _big_artifact()}, source_status=None,
    )
    assert out is not None
    assert oss.put_calls == 1
    assert out.ext["config_artifact"] == _big_artifact()


def test_update_source_none_missing_row_does_not_upload(repo_oss, oss):
    # The exact round-2 orphan gap: source_status=None against a nonexistent
    # publish_id → affected == 0 → must NOT upload (no row to reference it).
    out = repo_oss.update_status_with_ext(
        999999, "DRAFT", {"config_artifact": _big_artifact()}, source_status=None,
    )
    assert out is None
    assert oss.put_calls == 0
    assert oss.store == {}


def test_delete_tolerates_sweep_failure(tmp_path):
    # delete()'s best-effort cleanup must never fail the DB delete, even if the
    # object-storage sweep raises (e.g. an impl lacking or breaking list_objects).
    class _FakeOSSListRaises(_FakeOSS):
        def list_objects(self, prefix: str, max_keys: int = 1000):
            raise RuntimeError("list_objects unavailable")

    fake = _FakeOSSListRaises()
    repo = _repo_with(tmp_path, fake)
    rec = repo.insert(_data(ext={"config_artifact": _big_artifact()}))
    assert fake.put_calls == 1  # it did offload
    # Sweep raises inside delete → swallowed → DB delete still reports success.
    assert repo.delete(rec.id) is True
    assert repo.get_by_id(rec.id) is None


def test_built_artifact_commit_refuses_skill_that_offline_won_first(tmp_path):
    repo = _full_repo(tmp_path)
    bot_pk, skill_uuid = _seed_service_bot_and_skill(repo, offline=True)
    record = repo.insert(
        _data(
            source_bot_pk=bot_pk,
            status=PublishStatus.BUILDING.value,
            ext={"building": True},
        )
    )

    with pytest.raises(SkillOfflineError, match="SKILL_OFFLINE"):
        repo.compare_and_set_built_with_ext(
            publish_id=record.id,
            source_status=PublishStatus.BUILDING.value,
            target_status=PublishStatus.BUILT.value,
            expected_ext={"building": True},
            ext={"skills_manifest": {"schema_version": 1}},
            center_skill_uuids=(skill_uuid,),
            env="dev",
        )

    persisted = repo.get_by_id(record.id)
    assert persisted.status == PublishStatus.BUILDING.value
    assert persisted.ext == {"building": True}


def test_artifact_commit_waits_for_concurrent_offline_and_then_fails(tmp_path):
    offline_holds_transaction = Event()
    artifact_entered_transaction = Event()
    engine = create_engine(
        f"sqlite:///{tmp_path / 'artifact-offline-race.db'}",
        connect_args={"check_same_thread": False, "timeout": 5},
    )

    @sqlalchemy_event.listens_for(engine, "connect")
    def _manual_transactions(dbapi_connection, _connection_record):
        dbapi_connection.isolation_level = None

    @sqlalchemy_event.listens_for(engine, "begin")
    def _begin_immediate(connection):
        if current_thread().name == "artifact-commit":
            artifact_entered_transaction.set()
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    Base.metadata.create_all(engine)
    db = _FileSqliteDB(engine)
    repo = BotPublishRepository(
        db,
        offload=ConfigArtifactOffloader(_FakeOSS()),
    )
    bot_pk, skill_uuid = _seed_service_bot_and_skill(repo)
    record = repo.insert(
        _data(
            source_bot_pk=bot_pk,
            status=PublishStatus.BUILDING.value,
            ext={"building": True},
        )
    )
    errors: list[Exception] = []

    def _offline_winner():
        with db.orm_session() as session:
            skill = (
                session.query(Skill)
                .filter(Skill.skill_uuid == skill_uuid)
                .with_for_update()
                .one()
            )
            skill.offline_at = datetime(2026, 8, 30, 12, 0)
            skill.offline_by = "owner"
            offline_holds_transaction.set()
            assert artifact_entered_transaction.wait(timeout=2)

    def _artifact_loser():
        assert offline_holds_transaction.wait(timeout=2)
        try:
            repo.compare_and_set_built_with_ext(
                publish_id=record.id,
                source_status=PublishStatus.BUILDING.value,
                target_status=PublishStatus.BUILT.value,
                expected_ext={"building": True},
                ext={"skills_manifest": {"schema_version": 1}},
                center_skill_uuids=(skill_uuid,),
                env="dev",
            )
        except Exception as exc:  # captured for the parent test thread
            errors.append(exc)

    offline_thread = Thread(target=_offline_winner, name="offline-command")
    artifact_thread = Thread(target=_artifact_loser, name="artifact-commit")
    offline_thread.start()
    artifact_thread.start()
    offline_thread.join(timeout=5)
    artifact_thread.join(timeout=5)

    assert not offline_thread.is_alive()
    assert not artifact_thread.is_alive()
    assert len(errors) == 1
    assert isinstance(errors[0], SkillOfflineError)
    assert repo.get_by_id(record.id).status == PublishStatus.BUILDING.value


def test_lineage_page_is_stable_complete_reinlined_and_excludes_deleted_bot(tmp_path):
    oss = _FakeOSS()
    repo = _full_repo(tmp_path, oss)
    live_pk, _ = _seed_service_bot_and_skill(repo)
    with repo._db.orm_session() as session:
        deleted = BotModel(
            bot_id="deleted-bot",
            bot_name="Deleted",
            entity_id="emp002",
            entity_type="staff",
            creator_id="emp002",
            owner_id="emp002",
            active_engine="teclaw",
            status="ACTIVE",
            is_delete=1,
            env="dev",
            bot_type="service",
        )
        session.add(deleted)
        session.flush()
        deleted_pk = int(deleted.id)
    live = repo.insert(
        _data(
            source_bot_pk=live_pk,
            status=PublishStatus.SUCCESS.value,
            ext={"config_artifact": _big_artifact()},
        )
    )
    repo.insert(
        _data(
            source_bot_pk=deleted_pk,
            source_bot_id="deleted-bot",
            publish_bot_id="deleted-bot.pub.1",
            status=PublishStatus.SUCCESS.value,
            ext={"config_artifact": _big_artifact()},
        )
    )

    page = repo.list_lineage_candidates_page(env="dev", after_id=None, limit=1)

    assert page.complete is True
    assert page.next_cursor is None
    assert [record.id for record in page.records] == [live.id]
    assert page.records[0].ext["config_artifact"] == _big_artifact()


def test_lineage_reader_resolves_exact_ref_from_offloaded_artifact(tmp_path):
    oss = _FakeOSS()
    repo = _full_repo(tmp_path, oss)
    bot_pk, skill_uuid = _seed_service_bot_and_skill(repo)
    artifact = {
        "schema_version": 4,
        "engine_type": "teclaw",
        "skills": [
            {
                "name": "center",
                "scope": "shared",
                "store": "skill-center",
                "path": f"{skill_uuid}/3.2.1",
            }
        ],
        "stores": {
            "skill-center": {
                "type": "oss",
                "bucket": "skills",
                "base": "skill-center",
            }
        },
        "engine_ext": {
            "padding": "x" * (ARTIFACT_OSS_THRESHOLD_BYTES + 2048)
        },
    }
    record = repo.insert(
        _data(
            source_bot_pk=bot_pk,
            status=PublishStatus.SUCCESS.value,
            ext={"config_artifact": artifact},
        )
    )

    raw = _raw_ext(repo, record.id)
    assert ARTIFACT_KEY not in raw
    assert ARTIFACT_OSS_MARKER in raw

    lineage = ServiceArtifactLineageReader(repo).scan(
        skill_uuid=skill_uuid,
        env="dev",
    )

    assert lineage.unknown == ()
    assert [
        (item.publish_id, item.sc_version_number)
        for item in lineage.references
    ] == [(record.id, "3.2.1")]


def _artifact_of_json_size(nbytes):
    """A ``{"b": "x"*k}`` artifact whose JSON is exactly ``nbytes`` bytes."""
    import json

    base = len(json.dumps({"b": ""}, ensure_ascii=False).encode("utf-8"))
    return {"b": "x" * (nbytes - base)}


def test_threshold_boundary(tmp_path):
    fake = _FakeOSS()
    repo = _repo_with(tmp_path, fake)
    # Exactly at the threshold → inline (the check is ``> threshold``).
    at = _artifact_of_json_size(ARTIFACT_OSS_THRESHOLD_BYTES)
    repo.insert(_data(publish_bot_id="b-at", ext={"config_artifact": at}))
    assert fake.put_calls == 0
    # One byte over → offloaded.
    over = _artifact_of_json_size(ARTIFACT_OSS_THRESHOLD_BYTES + 1)
    repo.insert(_data(publish_bot_id="b-over", ext={"config_artifact": over}))
    assert fake.put_calls == 1


def test_upgrade_restart_failure_keeps_persisted_draft_for_idempotent_retry(repo):
    from unittest.mock import Mock

    from agentclaw.community.core.service_bot.services.bot_publish_service import BotPublishService
    from agentclaw.community.core.service_bot.services.publish_exceptions import UpgradeDraftRestartError

    from agentclaw.community.plugins.community.service_bot_release_audit import DatabaseServiceBotReleaseAudit

    repo = BotPublishRepository(repo._db, repo._offload, audit=DatabaseServiceBotReleaseAudit())
    Base.metadata.create_all(repo._db._factory.kw["bind"])
    with repo._db.orm_session() as session:
        session.add(BotModel(id=1, bot_id="src-bot", bot_name="Source", entity_id="emp001",
                             entity_type="staff", creator_id="original-creator", owner_id="current-owner",
                             active_engine="openclaw", status="ACTIVE", env="dev", bot_type="service"))
    original = repo.insert(_data(status=PublishStatus.SUCCESS, ext=None))
    bot_repo = Mock()
    bot_repo.get_by_pk.return_value = {
        "id": 1, "bot_id": "src-bot", "entity_id": "emp001",
        "owner_id": "current-owner", "env": "dev", "active_engine": "openclaw",
    }
    lifecycle = Mock()
    lifecycle.is_teclaw_bot.return_value = False
    lifecycle.restart_bot.side_effect = RuntimeError("provider unavailable")
    service = BotPublishService(
        bot_publish_repo=repo, bot_repo=bot_repo, bot_service=lifecycle,
        publish_flow_service_provider=Mock(), device_binding_repo=Mock(),
        bcn_service=Mock(), quality_task_service=Mock(), publish_operation_repo=Mock(),
        task_queue_service=Mock(), bot_process_registry=Mock(), common_config_service=Mock(),
        passport_plugin=Mock(),
    )
    service._env = "dev"
    service._get_next_version = Mock(return_value=2)
    with pytest.raises(UpgradeDraftRestartError) as raised:
        service.upgrade_publish(original.id, "collaborator")
    draft = repo.get_by_id(raised.value.draft_record.id)
    assert draft.status == PublishStatus.DRAFT
    assert draft.last_pub_id == original.id
    assert draft.source_bot_pk == original.source_bot_pk
    assert service.upgrade_publish(original.id, "collaborator").id == draft.id
    assert lifecycle.restart_bot.call_count == 1
    lifecycle.restart_bot.assert_called_once_with(bot_id="src-bot", user_id="current-owner")


def test_get_latest_by_source_bots_and_statuses_ordering_env_and_artifacts(tmp_path, monkeypatch):
    from agentclaw.community.core.repository.implementations.publishing import (
        bot_publish as bot_publish_mod,
    )

    fake_oss = _FakeOSS()
    repo = _repo_with(tmp_path, fake_oss)

    assert repo.get_latest_by_source_bots_and_statuses([], [PublishStatus.SUCCESS], "dev") == {}
    assert repo.get_latest_by_source_bots_and_statuses([1], [], "dev") == {}

    big_artifact = _artifact_of_json_size(ARTIFACT_OSS_THRESHOLD_BYTES + 10)

    # Bot 1: older SUCCESS v1, two SUCCESS v2 (higher id must win), VALIDATING v3,
    # DRAFT v4 and UPGRADED v0 (excluded), plus another env SUCCESS v9 (excluded).
    repo.insert(_data(source_bot_pk=1, status=PublishStatus.SUCCESS, version=1))
    repo.insert(_data(source_bot_pk=1, status=PublishStatus.SUCCESS, version=2))
    b1_s_v2_latest = repo.insert(
        _data(
            source_bot_pk=1,
            status=PublishStatus.SUCCESS,
            version=2,
            ext={"binding": {"online": 11}, "config_artifact": big_artifact},
        )
    )
    b1_val_v3 = repo.insert(
        _data(
            source_bot_pk=1,
            status=PublishStatus.VALIDATING,
            version=3,
            ext={"binding": {"verify": 12}},
        )
    )
    repo.insert(_data(source_bot_pk=1, status=PublishStatus.DRAFT, version=4))
    repo.insert(_data(source_bot_pk=1, status=PublishStatus.UPGRADED, version=5))
    repo.insert(_data(source_bot_pk=1, status=PublishStatus.SUCCESS, version=9, env="pre"))

    # Bot 2: only SUCCESS v1
    b2_s_v1 = repo.insert(
        _data(
            source_bot_pk=2,
            source_bot_id="src-bot-2",
            publish_bot_id="src-bot-2.pub.1",
            status=PublishStatus.SUCCESS,
            version=1,
            ext={"binding": {"online": 21}},
        )
    )
    # Bot 3: only VALIDATING v1 (force chunking across 2 chunks)
    b3_val_v1 = repo.insert(
        _data(
            source_bot_pk=3,
            source_bot_id="src-bot-3",
            publish_bot_id="src-bot-3.pub.1",
            status=PublishStatus.VALIDATING,
            version=1,
            ext={"binding": {"verify": 31}},
        )
    )

    monkeypatch.setattr(bot_publish_mod, "_BATCH_SOURCE_BOT_CHUNK_SIZE", 2)
    from unittest.mock import Mock

    resolve_spy = Mock(wraps=repo._offload.resolve)
    monkeypatch.setattr(repo._offload, "resolve", resolve_spy)

    batch = repo.get_latest_by_source_bots_and_statuses(
        [1, 2, 3, 1],
        [PublishStatus.VALIDATING, PublishStatus.SUCCESS],
        "dev",
    )
    assert resolve_spy.call_count == 0
    assert set(batch.keys()) == {
        (1, PublishStatus.SUCCESS.value),
        (1, PublishStatus.VALIDATING.value),
        (2, PublishStatus.SUCCESS.value),
        (3, PublishStatus.VALIDATING.value),
    }
    assert batch[(1, PublishStatus.SUCCESS.value)].id == b1_s_v2_latest.id
    assert batch[(1, PublishStatus.VALIDATING.value)].id == b1_val_v3.id
    assert batch[(2, PublishStatus.SUCCESS.value)].id == b2_s_v1.id
    assert batch[(3, PublishStatus.VALIDATING.value)].id == b3_val_v1.id
    # Offloaded artifact stays a storage marker when resolve_artifacts=False.
    assert ARTIFACT_OSS_MARKER in batch[(1, PublishStatus.SUCCESS.value)].ext
    assert ARTIFACT_KEY not in batch[(1, PublishStatus.SUCCESS.value)].ext

    # When resolve_artifacts=True, offloaded artifact is re-inlined.
    resolved = repo.get_latest_by_source_bots_and_statuses(
        [1],
        [PublishStatus.SUCCESS],
        "dev",
        resolve_artifacts=True,
    )
    assert resolve_spy.call_count == 1
    assert resolved[(1, PublishStatus.SUCCESS.value)].ext[ARTIFACT_KEY] == big_artifact
