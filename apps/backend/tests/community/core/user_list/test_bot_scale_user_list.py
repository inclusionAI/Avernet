"""Unit and repository tests for bot-scoped user lists and business_ext."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import Mock

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentclaw.community.adapters.http.access.schemas import UserListCorrectionRequest
from agentclaw.community.core.repository.implementations.identity.user_list import (
    UserListRepository,
)
from agentclaw.community.core.user_list.models import EntityUserListModel, UserListEntry
from agentclaw.community.core.user_list.rules import (
    BUSINESS_EXT_MAX_LENGTH,
    format_bot_subject_entity_id,
    validate_bot_subject_entity_id,
    validate_business_ext,
    validate_membership,
)
from agentclaw.community.core.user_list.server_managed import (
    SERVICE_BOT_SCALE_USER_LIST_TYPE,
)
from agentclaw.community.core.user_list.service import UserListService


class _SqliteDatabase:
    def __init__(self, engine) -> None:
        self._factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    @contextmanager
    def orm_session(self):
        session = self._factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


@pytest.fixture
def repository(tmp_path) -> UserListRepository:
    engine = create_engine(f"sqlite:///{tmp_path / 'bot-scale-user-list.db'}")
    EntityUserListModel.__table__.create(engine)
    return UserListRepository(_SqliteDatabase(engine))


class TestBotSubjectAndBusinessExtRules:
    def test_format_and_validate_bot_subject_entity_id(self):
        assert format_bot_subject_entity_id("bot-1", "entity-1") == "bot-1:entity-1"
        assert validate_bot_subject_entity_id("bot-1:entity-1") == "bot-1:entity-1"
        assert (
            validate_membership("bot-1:entity-1", "bot", "service") == "bot-1:entity-1"
        )

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "no-colon",
            ":entity-1",
            "bot-1:",
            " :entity-1",
            "bot-1: ",
            " bot-1:entity-1",
            "bot-1:entity-1 ",
            "a" * 1020 + ":entity-1",
            123,
        ],
    )
    def test_validate_bot_subject_entity_id_rejects_invalid(self, raw):
        with pytest.raises(ValueError):
            validate_bot_subject_entity_id(raw)  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        ("bot_id", "entity_id"),
        [
            ("", "entity-1"),
            ("bot-1", ""),
            ("bot:1", "entity-1"),
            (None, "entity-1"),
            ("bot-1", None),
        ],
    )
    def test_format_bot_subject_entity_id_rejects_invalid(self, bot_id, entity_id):
        with pytest.raises(ValueError):
            format_bot_subject_entity_id(bot_id, entity_id)  # type: ignore[arg-type]

    def test_validate_business_ext_accepts_none_and_json_object(self):
        assert validate_business_ext(None) is None
        assert validate_business_ext(' {"capacity": 32} ') == '{"capacity": 32}'

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "   ",
            "not-json",
            "[]",
            "123",
            '"text"',
            '{"k":"' + ("x" * BUSINESS_EXT_MAX_LENGTH) + '"}',
            {"capacity": 32},
        ],
    )
    def test_validate_business_ext_rejects_invalid(self, raw):
        with pytest.raises(ValueError):
            validate_business_ext(raw)  # type: ignore[arg-type]


class TestUserListRepositoryBotEntries:
    def test_set_membership_and_get_entry_roundtrip_with_upsert(self, repository):
        key = format_bot_subject_entity_id("bot-1", "entity-1")
        repository.set_membership(
            entity_id=key,
            user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
            in_whitelist=True,
            env="dev",
            subject_type="bot",
            bot_type="service",
            business_ext='{"capacity": 16}',
        )

        entry = repository.get_entry(
            entity_id=key,
            user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
            env="dev",
            subject_type="bot",
            bot_types=("service", "all"),
        )
        assert entry == UserListEntry(
            entity_id=key,
            subject_type="bot",
            bot_type="service",
            user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
            env="dev",
            business_ext='{"capacity": 16}',
        )

        # Upsert updates business_ext idempotently.
        repository.set_membership(
            entity_id=key,
            user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
            in_whitelist=True,
            env="dev",
            subject_type="bot",
            bot_type="service",
            business_ext='{"capacity": "32c"}',
        )
        updated = repository.get_entry(
            entity_id=key,
            user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
            env="dev",
            subject_type="bot",
            bot_types=("service", "all"),
        )
        assert updated is not None
        assert updated.business_ext == '{"capacity": "32c"}'

        # Deleting removes only that scope.
        repository.set_membership(
            entity_id=key,
            user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
            in_whitelist=False,
            env="dev",
            subject_type="bot",
            bot_type="service",
        )
        assert (
            repository.get_entry(
                entity_id=key,
                user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
                env="dev",
                subject_type="bot",
                bot_types=("service", "all"),
            )
            is None
        )

    def test_get_entry_prefers_service_over_all_deterministically(self, repository):
        key = format_bot_subject_entity_id("bot-2", "entity-2")
        # Insert 'all' first so physical row order favors 'all' if unsorted.
        repository.set_membership(
            entity_id=key,
            user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
            in_whitelist=True,
            env="dev",
            subject_type="bot",
            bot_type="all",
            business_ext='{"capacity": 8}',
        )
        repository.set_membership(
            entity_id=key,
            user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
            in_whitelist=True,
            env="dev",
            subject_type="bot",
            bot_type="service",
            business_ext='{"capacity": 32}',
        )

        entry = repository.get_entry(
            entity_id=key,
            user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
            env="dev",
            subject_type="bot",
            bot_types=("service", "all"),
        )
        assert entry is not None
        assert entry.bot_type == "service"
        assert entry.business_ext == '{"capacity": 32}'

        # Reversing caller priority selects 'all'.
        entry_all_first = repository.get_entry(
            entity_id=key,
            user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
            env="dev",
            subject_type="bot",
            bot_types=("all", "service"),
        )
        assert entry_all_first is not None
        assert entry_all_first.bot_type == "all"

    def test_get_entry_isolates_env_and_subject_type(self, repository):
        key = format_bot_subject_entity_id("bot-3", "entity-3")
        repository.set_membership(
            entity_id=key,
            user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
            in_whitelist=True,
            env="prod",
            subject_type="bot",
            bot_type="service",
            business_ext='{"capacity": 32}',
        )
        repository.set_membership(
            entity_id=key,
            user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
            in_whitelist=True,
            env="dev",
            subject_type="user",
            bot_type="all",
            business_ext='{"capacity": 32}',
        )

        assert (
            repository.get_entry(
                entity_id=key,
                user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
                env="dev",
                subject_type="bot",
                bot_types=("service", "all"),
            )
            is None
        )

    def test_get_entry_rejects_invalid_scope_args(self, repository):
        with pytest.raises(ValueError):
            repository.get_entry(
                entity_id="bot-1:entity-1",
                user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
                env="dev",
                subject_type="invalid",
                bot_types=("service",),
            )
        with pytest.raises(ValueError):
            repository.get_entry(
                entity_id="bot-1:entity-1",
                user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
                env="dev",
                subject_type="bot",
                bot_types=(),
            )
        with pytest.raises(ValueError):
            repository.get_entry(
                entity_id="bot-1:entity-1",
                user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
                env="dev",
                subject_type="bot",
                bot_types=("unknown",),
            )

    def test_bot_entries_never_match_user_eligibility(self, repository):
        service = UserListService(repository=repository, staff_dept=Mock())
        repository.set_membership(
            entity_id="bot-1:staff-1",
            user_list_type="feature_a",
            in_whitelist=True,
            env="dev",
            subject_type="bot",
            bot_type="service",
            business_ext='{"capacity": 16}',
        )
        assert not service.matches_user(
            entity_id="bot-1:staff-1",
            user_list_type="feature_a",
            env="dev",
            bot_type="service",
        )


class TestUserListCorrectionRequestBotScope:
    def test_accepts_bot_subject_with_dict_or_str_business_ext(self):
        req_dict = UserListCorrectionRequest(
            entity_id="bot-1:entity-1",
            user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
            in_whitelist=True,
            subject_type="bot",
            bot_type="service",
            business_ext={"capacity": 32},
        )
        assert req_dict.business_ext == '{"capacity":32}'

        req_str = UserListCorrectionRequest(
            entity_id="bot-1:entity-1",
            user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
            in_whitelist=True,
            subject_type="bot",
            bot_type="all",
            business_ext='{"capacity": "32c"}',
        )
        assert req_str.business_ext == '{"capacity": "32c"}'

    def test_rejects_malformed_bot_entity_id_or_business_ext(self):
        with pytest.raises(ValidationError):
            UserListCorrectionRequest(
                entity_id="missing-colon",
                user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
                in_whitelist=True,
                subject_type="bot",
            )
        with pytest.raises(ValidationError):
            UserListCorrectionRequest(
                entity_id="bot-1:entity-1",
                user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
                in_whitelist=True,
                subject_type="bot",
                business_ext="[1, 2]",
            )
