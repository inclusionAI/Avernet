"""Real ORM checks for Bot file sync's scoped locator change."""

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentclaw.community.core.models import Skill
from agentclaw.community.core.repository.implementations.skill_center.skill import SkillRepository
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope


@pytest.mark.integration
def test_synced_locator_is_scoped_and_compared_before_replacement():
    engine = create_engine("sqlite://")
    Skill.__table__.create(engine)
    transaction = sessionmaker(engine).begin
    repo = SkillRepository(SimpleNamespace(
        orm_session=transaction, transactional_orm_session=transaction,
    ))
    with avernet_tenant_scope("tenant-a"):
        old = "/workspace/skills/skills-local/qc"
        new = "/workspace/skills-pool/skills-local/qc"
        skill = repo.create({
            "name": "qc", "description": "old", "git_path": f"local://{old}",
            "user_id": "owner", "bolt_id": "bot",
        })
        args = dict(
            skill_id=skill["id"], owner_id="owner", bot_id="bot",
            old_locator=old, new_locator=new, description="new",
        )
        with pytest.raises(ValueError, match="cannot change git_path"):
            repo.replace_bot_local_skill(**args)
        with pytest.raises(ValueError, match="package name"):
            repo.reconcile_synced_local_skill(**{**args, "new_locator": "/other"})
        for field in ("bot_id", "owner_id"):
            assert repo.reconcile_synced_local_skill(**{**args, field: "other"}) is None
        result = repo.reconcile_synced_local_skill(**args)
        assert result["git_path"] == f"local://{new}"
        assert repo.reconcile_synced_local_skill(**args) is None
        persisted = repo.get_by_id(skill["id"])
        assert persisted["git_path"] == f"local://{new}"
        assert persisted["description"] == "new"
