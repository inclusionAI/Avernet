"""Transaction tests for claiming a failed UPDATE before dispatch."""

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from secbaas.community.core.repository.publish import OrmPublishRepository, PublishModel
from secbaas.community.core.repository.publish_batch import PublishBatchModel
from secbaas.community.core.repository.publish_record import PublishRecordModel

BASE = dict(tenant="t", env="dev", creator="op", modifier="op", bot_id=7)
CLAIM = dict(
    publish_id=1,
    tenant="t",
    env="dev",
    modifier="me",
    attempt_started_at="now",
    cleanup_message="Publish marked as FAILED before this record could be processed",
)


@pytest.fixture
def retry():
    engine = create_engine("sqlite://")
    sessions = sessionmaker(engine)
    for model in (PublishModel, PublishBatchModel, PublishRecordModel):
        model.__table__.create(engine)
    with sessions.begin() as db:
        db.add(
            PublishModel(
                **BASE,
                id=1,
                publish_type="UPDATE",
                status="FAILED",
                extra_config='{"failed_from_status":"ACTIVE","target_bot_id":8}',
            )
        )
        for i, status in enumerate(("FAILED", "PENDING"), start=1):
            db.add(
                PublishBatchModel(
                    **BASE,
                    id=i,
                    publish_id=1,
                    batch_index=i,
                    batch_capacity=2,
                    status=status,
                )
            )
        for i in (1, 2, 3):
            db.add(
                PublishRecordModel(
                    **BASE,
                    id=i,
                    publish_id=1,
                    batch_id=1 if i < 3 else 2,
                    result_status="FAILED",
                    event_type="UPDATE",
                    result_message="failure",
                    extra_config='{"cleanup_reason":"stage_failed"}'
                    if i == 3
                    else '{"device_uuid":"dev"}',
                )
            )
    yield OrmPublishRepository(SimpleNamespace(orm_session=sessions.begin)), sessions
    engine.dispose()


def test_claims_once_and_restores_only_cleanup_records(retry):
    repo, sessions = retry
    assert repo.claim_failed_update(**CLAIM, expected_counts={1: 0, 2: 0})
    assert not repo.claim_failed_update(**CLAIM, expected_counts={1: 0, 2: 0})
    with sessions() as db:
        publish = db.get(PublishModel, 1)
        assert publish.status == "ACTIVE"
        assert json.loads(publish.extra_config) == {"target_bot_id": 8}
        assert db.get(PublishBatchModel, 1).status == "RUNNING"
        assert db.get(PublishBatchModel, 2).status == "PENDING"
        for i in (1, 2):
            row = db.get(PublishRecordModel, i)
            state = json.loads(row.extra_config)
            assert row.result_status == "PROCESSING"
            assert state["publish_manual_retry_count"] == 1
            assert state["publish_manual_retry_operator"] == "me"
            assert state["attempt_started_at"] == "now"
            assert state["device_uuid"] == "dev"
        cleanup = db.get(PublishRecordModel, 3)
        assert cleanup.result_status == "PENDING"
        assert cleanup.result_message is None
        assert json.loads(cleanup.extra_config) == {}


@pytest.mark.parametrize("counts", [{}, {1: 0, 2: 1}, {1: 0, 3: 0}, {1: 0, 99: 0}])
def test_stale_or_invalid_claim_changes_nothing(retry, counts):
    repo, sessions = retry
    assert not repo.claim_failed_update(**CLAIM, expected_counts=counts)
    with sessions() as db:
        assert db.get(PublishModel, 1).status == "FAILED"
        assert db.get(PublishBatchModel, 1).status == "FAILED"
        assert db.get(PublishRecordModel, 1).extra_config == '{"device_uuid":"dev"}'
        assert db.get(PublishRecordModel, 3).result_status == "FAILED"


def test_newer_workflow_excludes_superseded_retry(retry):
    repo, sessions = retry
    with sessions.begin() as db:
        db.add(PublishModel(**BASE, id=2, publish_type="UPDATE", status="ACTIVE"))
    assert not repo.claim_failed_update(**CLAIM, expected_counts={1: 0})


def test_partial_claim_leaves_real_failures_and_clears_legacy_cleanup(retry):
    repo, sessions = retry
    with sessions.begin() as db:
        cleanup = db.get(PublishRecordModel, 3)
        cleanup.extra_config = None
        cleanup.result_message = CLAIM["cleanup_message"]
    assert repo.claim_failed_update(**CLAIM, expected_counts={1: 0})
    with sessions() as db:
        assert db.get(PublishRecordModel, 1).result_status == "PROCESSING"
        assert db.get(PublishRecordModel, 2).result_status == "FAILED"
        assert db.get(PublishRecordModel, 3).result_status == "PENDING"
