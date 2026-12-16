"""OrmBotRunRepository unit tests.

Uses pytest + MagicMock pattern matching the existing
test_zdas_bot_run_repository.py.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from secbaas.community.core.repository.bot_run import OrmBotRunRepository

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_session():
    """Mock SQLAlchemy ORM session."""
    session = MagicMock()
    return session


@pytest.fixture
def mock_database(mock_session):
    """Mock database that yields a mock ORM session."""
    database = MagicMock()
    database.orm_session.return_value.__enter__ = MagicMock(return_value=mock_session)
    database.orm_session.return_value.__exit__ = MagicMock(return_value=False)
    return database


@pytest.fixture
def repository(mock_database):
    return OrmBotRunRepository(database=mock_database)


# ---------------------------------------------------------------------------
# TestInsertRun
# ---------------------------------------------------------------------------


class TestInsertRun:
    def test_insert_returns_run_id(self, repository, mock_session):
        result = repository.insert_run(
            run_id="run-abc-123",
            bot_id="bot-001",
            api_key_prefix="ak_test",
            message_long="User message here",
            metadata={"source": "web"},
        )

        assert result == "run-abc-123"
        mock_session.add.assert_called_once()
        mock_session.flush.assert_called_once()

    def test_insert_model_fields(self, repository, mock_session):
        repository.insert_run(
            run_id="run-abc-123",
            bot_id="bot-001",
            api_key_prefix="ak_test",
            message_long="User message here",
            metadata={"source": "web"},
        )

        added_model = mock_session.add.call_args[0][0]
        assert added_model.run_id == "run-abc-123"
        assert added_model.bot_id == "bot-001"
        assert added_model.api_key_prefix == "ak_test"
        assert added_model.message == "User message here"  # truncated to 256
        assert added_model.message_long == "User message here"
        assert added_model.metadata_ == json.dumps(
            {"source": "web"}, ensure_ascii=False
        )
        assert added_model.status == "PENDING"
        assert added_model.external_task_id is None

    def test_insert_with_external_task_id(self, repository, mock_session):
        repository.insert_run(
            run_id="run-external",
            bot_id="bot-001",
            api_key_prefix="ak_test",
            message_long="User message here",
            metadata={"source": "a2a"},
            external_task_id="task-external",
        )

        added_model = mock_session.add.call_args[0][0]
        assert added_model.external_task_id == "task-external"

    def test_insert_truncates_long_message(self, repository, mock_session):
        long_message = "x" * 300
        repository.insert_run(
            run_id="run-long",
            bot_id="bot-001",
            api_key_prefix="ak_",
            message_long=long_message,
            metadata=None,
        )

        added_model = mock_session.add.call_args[0][0]
        assert len(added_model.message) == 256
        assert added_model.message == long_message[:256]
        assert added_model.message_long == long_message

    def test_insert_with_none_metadata(self, repository, mock_session):
        repository.insert_run(
            run_id="run-minimal",
            bot_id="bot-002",
            api_key_prefix="ak_",
            message_long="minimal",
            metadata=None,
        )

        added_model = mock_session.add.call_args[0][0]
        assert added_model.metadata_ is None

    def test_insert_with_empty_message(self, repository, mock_session):
        repository.insert_run(
            run_id="run-empty",
            bot_id="bot-003",
            api_key_prefix="ak_",
            message_long="",
            metadata=None,
        )

        added_model = mock_session.add.call_args[0][0]
        assert added_model.message == ""
        assert added_model.message_long == ""


# ---------------------------------------------------------------------------
# TestGetByRunId
# ---------------------------------------------------------------------------


class TestGetRunIdByExternalTaskId:
    def test_found(self, repository, mock_session):
        mock_session.query.return_value.filter.return_value.scalar.return_value = (
            "run-123"
        )

        assert repository.get_run_id_by_external_task_id("task-123") == "run-123"
        mock_session.query.assert_called_once()
        mock_session.query.return_value.filter.assert_called_once()

    def test_not_found(self, repository, mock_session):
        mock_session.query.return_value.filter.return_value.scalar.return_value = None

        assert repository.get_run_id_by_external_task_id("missing-task") is None


class TestGetByRunId:
    def test_found(self, repository, mock_session):
        mock_model = MagicMock()
        mock_record = MagicMock()
        mock_model.to_record.return_value = mock_record
        mock_session.query.return_value.filter.return_value.first.return_value = (
            mock_model
        )

        result = repository.get_by_run_id("run-xyz")

        assert result is mock_record
        mock_model.to_record.assert_called_once()
        mock_session.query.assert_called_once()

    def test_not_found(self, repository, mock_session):
        mock_session.query.return_value.filter.return_value.first.return_value = None

        result = repository.get_by_run_id("nonexistent")

        assert result is None


# ---------------------------------------------------------------------------
# TestUpdateStatus
# ---------------------------------------------------------------------------


class TestUpdateStatus:
    def test_update_to_completed(self, repository, mock_session):
        repository.update_status("run-001", "COMPLETED")

        mock_session.query.return_value.filter.return_value.update.assert_called_once()
        call_kwargs = (
            mock_session.query.return_value.filter.return_value.update.call_args
        )
        update_dict = call_kwargs[0][0]
        assert update_dict["status"] == "COMPLETED"
        assert "gmt_modified" in update_dict

    def test_update_to_failed(self, repository, mock_session):
        repository.update_status("run-002", "FAILED")

        call_kwargs = (
            mock_session.query.return_value.filter.return_value.update.call_args
        )
        update_dict = call_kwargs[0][0]
        assert update_dict["status"] == "FAILED"

    def test_update_to_running(self, repository, mock_session):
        repository.update_status("run-003", "RUNNING")

        call_kwargs = (
            mock_session.query.return_value.filter.return_value.update.call_args
        )
        update_dict = call_kwargs[0][0]
        assert update_dict["status"] == "RUNNING"


class TestMarkRunning:
    def test_marks_running_and_returns_match_status(self, repository, mock_session):
        mock_session.query.return_value.filter.return_value.update.return_value = 1
        assert repository.mark_running("run-003") is True

        call_kwargs = (
            mock_session.query.return_value.filter.return_value.update.call_args
        )
        update_dict = call_kwargs[0][0]
        assert update_dict["status"] == "RUNNING"
        assert "gmt_modified" in update_dict

        mock_session.query.return_value.filter.return_value.update.return_value = 0
        assert repository.mark_running("run-003") is False


# ---------------------------------------------------------------------------
# TestUpdateResult
# ---------------------------------------------------------------------------


class TestUpdateResult:
    def test_sets_completed_with_extra(self, repository, mock_session):
        mock_session.query.return_value.filter.return_value.update.return_value = 1
        repository.update_result(
            "run-001",
            "Response content here",
            {"tokens": 150, "model": "gpt-4"},
        )

        mock_session.query.return_value.filter.return_value.update.assert_called_once()
        call_kwargs = (
            mock_session.query.return_value.filter.return_value.update.call_args
        )
        update_dict = call_kwargs[0][0]
        assert update_dict["status"] == "COMPLETED"
        assert update_dict["result_content"] == "Response content here"
        assert update_dict["result_content_long"] == "Response content here"
        assert update_dict["result_extra"] == json.dumps(
            {"tokens": 150, "model": "gpt-4"}, ensure_ascii=False
        )
        assert "completed_at" in update_dict
        assert "gmt_modified" in update_dict

    def test_sets_completed_with_none_extra(self, repository, mock_session):
        mock_session.query.return_value.filter.return_value.update.return_value = 1
        repository.update_result("run-002", "Done", None)

        call_kwargs = (
            mock_session.query.return_value.filter.return_value.update.call_args
        )
        update_dict = call_kwargs[0][0]
        assert update_dict["result_extra"] is None

    def test_truncates_long_content(self, repository, mock_session):
        mock_session.query.return_value.filter.return_value.update.return_value = 1
        long_content = "y" * 300
        repository.update_result("run-003", long_content, None)

        call_kwargs = (
            mock_session.query.return_value.filter.return_value.update.call_args
        )
        update_dict = call_kwargs[0][0]
        assert len(update_dict["result_content"]) == 256
        assert update_dict["result_content"] == long_content[:256]
        assert update_dict["result_content_long"] == long_content

    def test_empty_content(self, repository, mock_session):
        mock_session.query.return_value.filter.return_value.update.return_value = 1
        repository.update_result("run-004", "", None)

        call_kwargs = (
            mock_session.query.return_value.filter.return_value.update.call_args
        )
        update_dict = call_kwargs[0][0]
        assert update_dict["result_content"] == ""
        assert update_dict["result_content_long"] == ""

    def test_skips_when_already_terminal(self, repository, mock_session):
        mock_session.query.return_value.filter.return_value.update.return_value = 0
        repository.update_result("run-005", "late result", None)

        mock_session.query.return_value.filter.return_value.update.assert_called_once()


# ---------------------------------------------------------------------------
# TestUpdateError
# ---------------------------------------------------------------------------


class TestUpdateError:
    def test_sets_failed_with_error(self, repository, mock_session):
        mock_session.query.return_value.filter.return_value.update.return_value = 1
        repository.update_error("run-001", "Connection timeout")

        mock_session.query.return_value.filter.return_value.update.assert_called_once()
        call_kwargs = (
            mock_session.query.return_value.filter.return_value.update.call_args
        )
        update_dict = call_kwargs[0][0]
        assert update_dict["status"] == "FAILED"
        assert update_dict["error"] == "Connection timeout"
        assert "completed_at" in update_dict
        assert "gmt_modified" in update_dict

    def test_sets_failed_with_empty_error(self, repository, mock_session):
        mock_session.query.return_value.filter.return_value.update.return_value = 1
        repository.update_error("run-002", "")

        call_kwargs = (
            mock_session.query.return_value.filter.return_value.update.call_args
        )
        update_dict = call_kwargs[0][0]
        assert update_dict["status"] == "FAILED"
        assert update_dict["error"] == ""

    def test_skips_when_already_terminal(self, repository, mock_session):
        mock_session.query.return_value.filter.return_value.update.return_value = 0
        repository.update_error("run-003", "late error")

        mock_session.query.return_value.filter.return_value.update.assert_called_once()


# ---------------------------------------------------------------------------
# TestUpdateAborted
# ---------------------------------------------------------------------------


class TestUpdateAborted:
    def test_sets_aborted_with_reason(self, repository, mock_session):
        mock_session.query.return_value.filter.return_value.update.return_value = 1
        repository.update_aborted("run-001", "aborted by chat.abort")

        mock_session.query.return_value.filter.return_value.update.assert_called_once()
        call_kwargs = (
            mock_session.query.return_value.filter.return_value.update.call_args
        )
        update_dict = call_kwargs[0][0]
        assert update_dict["status"] == "ABORTED"
        assert update_dict["error"] == "aborted by chat.abort"
        assert "completed_at" in update_dict
        assert "gmt_modified" in update_dict

    def test_skips_when_already_terminal(self, repository, mock_session):
        mock_session.query.return_value.filter.return_value.update.return_value = 0
        repository.update_aborted("run-002", "aborted by chat.abort")

        mock_session.query.return_value.filter.return_value.update.assert_called_once()


class TestBeginAbort:
    @pytest.mark.parametrize("status", ["PENDING", "RUNNING"])
    def test_sets_aborted_with_reason(self, repository, mock_session, status):
        query = mock_session.query.return_value.filter.return_value
        query.with_for_update.return_value.first.return_value = MagicMock(
            status=status, result_extra=json.dumps({"session_id": "shared"})
        )
        query.update.return_value = 1
        repository.begin_abort("run-001", "aborted by chat.abort")

        mock_session.query.return_value.filter.return_value.update.assert_called_once()
        call_kwargs = (
            mock_session.query.return_value.filter.return_value.update.call_args
        )
        update_dict = call_kwargs[0][0]
        assert update_dict["status"] == "ABORTED"
        assert json.loads(update_dict["result_extra"]) == {
            "session_id": "shared",
            "abort_requires_engine": status == "RUNNING",
        }
        assert update_dict["error"] == "aborted by chat.abort"
        assert "completed_at" in update_dict
        assert "gmt_modified" in update_dict

    def test_skips_when_already_terminal(self, repository, mock_session):
        query = mock_session.query.return_value.filter.return_value
        query.with_for_update.return_value.first.return_value = None
        repository.begin_abort("run-002", "aborted by chat.abort")

        query.update.assert_not_called()


@pytest.mark.parametrize(
    ("candidate", "result"),
    [
        ("007", "007"),
        (None, None),
        (" \n", None),
        (7, None),
        ("\ud800", None),
        ("X" * 65_535, "X" * 65_535),
        ("X" * 65_536, None),
        ("🐾" * 16_383 + "XYZ", "🐾" * 16_383 + "XYZ"),
        ("🐾" * 16_384, None),
    ],
    ids=[
        "code",
        "missing",
        "blank",
        "not-string",
        "invalid-unicode",
        "max-ascii",
        "over-ascii",
        "max-utf8",
        "over-utf8",
    ],
)
def test_update_error_stores_only_representable_codes(
    repository, mock_session, candidate, result
):
    update = mock_session.query.return_value.filter.return_value.update
    update.return_value = 1
    repository.update_error("run-001", "original failure", error_code=candidate)
    update.assert_called_once()
    values = update.call_args.args[0]
    assert (values["status"], values["error"], values["error_code"]) == (
        "FAILED",
        "original failure",
        result,
    )
