import pytest
from .fixtures import inline

@pytest.mark.asyncio
async def test_stage_fields(runtime):
    h = runtime
    profile = await h.facade.create_product_profile('single', '', collaboration=inline('single(candidates=["bot-a"])'))
    collet = await h.facade.create_product_collet(profile.id, 'one')
    from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import StageRolloutRow
    with h.storage.transaction() as session:
        before = h.storage.query(session, StageRolloutRow).one()
        print('BEFORE', before.id, before.assignee_type, before.assignee_uuid, before.session_id)
    await h.dsl.worker.drive(collet.id, h.actor)
    with h.storage.transaction() as session:
        after = h.storage.query(session, StageRolloutRow).one()
        print('AFTER', after.id, after.assignee_type, after.assignee_uuid, after.session_id, after.status)
