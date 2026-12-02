"""The retirement projection has an SQL bound and never fetches artifacts."""
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentclaw.community.core.repository.implementations.publishing.bot_publish import BotPublishRepository
from agentclaw.community.core.service_bot.repository.models import BotPublishModel


class _Database:
    def __init__(self, engine):
        self.sessions = sessionmaker(engine)

    @contextmanager
    def orm_session(self):
        with self.sessions.begin() as session:
            yield session


class _NoArtifactReads:
    def resolve(self, ext):
        raise AssertionError("Retirement must not hydrate build artifacts")


def test_read_is_source_env_scoped_bounded_and_does_not_resolve_artifacts(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'retirement.db'}")
    BotPublishModel.__table__.create(engine)
    database = _Database(engine)
    with database.orm_session() as db:
        for version in range(1, 104):
            db.add(BotPublishModel(
                source_bot_pk=1, source_bot_id="source", publish_bot_id="source",
                name="Source", owner_id="owner", permission_owner="owner",
                status="draft", version=version, env="dev", ext='{"binding":{"verify":7}}',
            ))
        for source, env in [(2, "dev"), (1, "other")]:
            db.add(BotPublishModel(
                source_bot_pk=source, source_bot_id="other", publish_bot_id="other",
                name="Other", owner_id="owner", permission_owner="owner",
                status="draft", version=1, env=env,
            ))
    repository = BotPublishRepository(database, offload=_NoArtifactReads())
    records = repository.list_retirement_candidates(1, "dev")
    assert len(records) == 101
    assert all(r.source_bot_pk == 1 and r.env == "dev" for r in records)
    assert all(r.ext["binding"]["verify"] == 7 for r in records)
    assert [r.id for r in records] == sorted((r.id for r in records), reverse=True)
    assert repository.list_retirement_candidates(99, "dev") == []
    engine.dispose()
