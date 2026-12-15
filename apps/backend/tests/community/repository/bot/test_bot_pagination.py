"""Complete, stable metadata selection without runtime preparation."""
from datetime import datetime

import pytest

from agentclaw.community.core.bot_collaborator.models import BotCollaboratorModel
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.utils.env_utils import get_current_env
from tests.community.repository.bot.test_stage_catalog import catalog as catalog, bot


@pytest.fixture
def page_catalog(catalog):
    repo, db = catalog
    with db.orm_session() as session:
        BotCollaboratorModel.__table__.create(session.get_bind())
    return repo, db


def test_complete_stable_metadata_and_exact_single_scope(page_catalog):
    repo, db = page_catalog
    rows = [bot(repo, f'b-{i}', kind='personal') for i in range(105)]
    with db.orm_session() as session:
        session.query(BotModel).update({BotModel.gmt_create: datetime(2026, 1, 1)})
    selected = repo.list_for_bot_pagination('owner')
    assert [b['id'] for b in selected] == [b['id'] for b in rows]
    assert repo.list_for_bot_pagination('stranger') == []
    assert [b['id'] for b in repo.list_for_bot_pagination('owner', bot_id='b-104')] == [rows[-1]['id']]
    assert repo.list_for_bot_pagination('owner', bot_id='b-104', owner_id='other') == []


def test_current_owner_collaborator_identity_and_default_are_not_collapsed(page_catalog):
    repo, db = page_catalog
    mine = bot(repo, 'default')
    shared = bot(repo, 'default', owner='new-owner')
    with db.orm_session() as session:
        session.add(BotCollaboratorModel(bot_pk=shared['id'], bot_id='default',
            owner_id='stale-owner', user_id='owner', operator_id='stale-owner', env=get_current_env()))
        session.add(BotCollaboratorModel(bot_pk=mine['id'], bot_id='default',
            owner_id='owner', user_id='owner', operator_id='owner', env=get_current_env()))
    selected = repo.list_for_bot_pagination('owner')
    assert {(b['id'], b['owner_id']) for b in selected} == {(mine['id'], 'owner'), (shared['id'], 'new-owner')}
