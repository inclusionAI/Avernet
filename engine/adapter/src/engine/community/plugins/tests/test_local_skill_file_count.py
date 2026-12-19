"""Local Skills are included in totals and reported as a counted subset."""
import pytest

from engine.community.kernel.file_count import FileCountPolicy
from engine.community.plugins.file_count import count_files


@pytest.mark.asyncio
@pytest.mark.parametrize("effective,path,ignored,expected", [
    (False, ".", (), (5, 3)),
    (True, ".", (), (5, 3)),
    (True, ".", ("workspace/active",), (4, 2)),
    (True, ".", ("workspace/skills-pool/skills-local",), (4, 2)),
    (True, "workspace/skills-pool/skills-local", (), (1, 1)),
    (True, "workspace/skills-pool/skills-local", ("workspace/skills-pool/skills-local",), (0, 0)),
])
async def test_local_files_aliases_and_user_rules(tmp_path, effective, path, ignored, expected):
    local = tmp_path / "workspace/skills-pool/skills-local"
    local.mkdir(parents=True)
    (local / "SKILL.md").write_text("local")
    (tmp_path / "workspace/active").symlink_to(local, target_is_directory=True)
    legacy = tmp_path / "workspace/skills/skills-local"
    legacy.mkdir(parents=True)
    (legacy / "old.md").write_text("local")
    business = tmp_path / "workspace/reports/skills-local"
    business.mkdir(parents=True)
    (business / "business.md").write_text("ordinary")
    (tmp_path / "workspace/ordinary.md").write_text("ordinary")
    result = await count_files(tmp_path, path, policy=FileCountPolicy(ignored, 7) if effective else None,
                               local_roots=(local, legacy))
    assert (result["file_count"], result["skills_local_file_count"]) == expected
    assert result["complete"] is True


@pytest.mark.asyncio
async def test_canonical_local_store_target_counts_through_all_aliases(tmp_path):
    target = tmp_path / "content"
    target.mkdir()
    (target / "SKILL.md").write_text("local")
    local = tmp_path / "workspace/skills-pool/skills-local"
    local.parent.mkdir(parents=True)
    local.symlink_to(target, target_is_directory=True)
    (tmp_path / "active").symlink_to(target, target_is_directory=True)
    (tmp_path / "business").write_text("ordinary")
    result = await count_files(tmp_path, ".", local_roots=(local,))
    assert result["file_count"] == 4 and result["skills_local_file_count"] == 3


@pytest.mark.asyncio
async def test_local_store_and_alias_retain_local_origin_across_outward_links(tmp_path):
    local = tmp_path / "workspace/skills-pool/skills-local"
    local.mkdir(parents=True)
    (tmp_path / "ordinary.md").write_text("ordinary")
    ordinary_dir = tmp_path / "ordinary-dir"
    ordinary_dir.mkdir()
    (ordinary_dir / "child.md").write_text("ordinary")
    (local / "linked-file").symlink_to(tmp_path / "ordinary.md")
    (local / "linked-dir").symlink_to(ordinary_dir, target_is_directory=True)
    (tmp_path / "alias").symlink_to(local, target_is_directory=True)
    result = await count_files(tmp_path, ".", local_roots=(local,))
    assert result["file_count"] == 6
    assert result["skills_local_file_count"] == 4
