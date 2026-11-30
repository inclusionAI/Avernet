import hashlib
import shutil
import tarfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from agentclaw.community.core.skill_center.services.git_sync import GitSyncService


@pytest.mark.parametrize("returncode", [23, 24])
def test_skills_rsync_failure_is_reported(returncode, tmp_path):
    with patch("subprocess.run", return_value=SimpleNamespace(
        returncode=returncode, stderr=b"rsync failed",
    )) as run:
        with pytest.raises(RuntimeError, match="rsync failed"):
            GitSyncService._rsync_subtree(tmp_path, tmp_path, strict=True)
    assert "--exclude=.fuse_hidden*" in run.call_args.args[0]


@pytest.mark.skipif(not shutil.which("rsync") or not shutil.which("tar"), reason="requires rsync and tar")
@pytest.mark.parametrize("incoming", [
    "", "old", "old/retained", "old/retained/references/rules.md", "old/retained/new-skill/SKILL.md",
])
def test_publication_keeps_referenced_package_in_both_formats(tmp_path, monkeypatch, incoming):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("COPYFILE_DISABLE", "1")  # macOS tar omits AppleDouble metadata.
    git_tree = tmp_path / "git"
    shared = tmp_path / "shared"
    if incoming:
        incoming_path = git_tree / incoming
        incoming_path.parent.mkdir(parents=True)
        incoming_path.write_text("incoming Git file")

    for root, relative, content in (
        (git_tree, "updated/SKILL.md", "new content"),
        (shared, "updated/SKILL.md", "old"),
        (shared, "old/retained/SKILL.md", "retained manifest"),
        (shared, "old/retained/references/rules.md", "retained rules"),
        (shared, "old/unreferenced/SKILL.md", "should be deleted"),
    ):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    service = GitSyncService.__new__(GitSyncService)
    service.config = SimpleNamespace(
        skills_target=git_tree,
        skills_oss=shared,
        subtrees=[{"name": "skills", "oss_dir": shared}],
        oss_archive_path="skills.tar.gz",
    )
    archives = []

    def capture_archive(_key, filename):
        with tarfile.open(filename) as archive:
            archives.append({
                member.name.removeprefix("./"): archive.extractfile(member).read().decode()
                for member in archive.getmembers() if member.isfile()
            })
        return True

    service._oss_storage = MagicMock()
    service._oss_storage.put_file.side_effect = capture_archive
    service._sync_refresh_meta_to_oss = MagicMock()
    cache_key = hashlib.sha256(b"git://old/retained").hexdigest()
    incomplete = shared / ".retained-skills" / cache_key / "package"
    incomplete.mkdir(parents=True)
    (incomplete / "SKILL.md").write_text("partially uploaded manifest")
    service._sync_publish_skills_repo(["git://old/retained"])

    expected = {
        "updated/SKILL.md": "new content",
        "old/retained/SKILL.md": "retained manifest",
        "old/retained/references/rules.md": "retained rules",
    }
    if incoming.endswith("/SKILL.md"):
        expected[incoming] = "incoming Git file"
    assert archives[-1] == expected
    assert {
        path.relative_to(shared).as_posix(): path.read_text()
        for path in shared.rglob("*")
        if path.is_file() and path.relative_to(shared).parts[0] != ".retained-skills"
    } == expected
    assert not (git_tree / "old/retained/SKILL.md").exists()
    if incoming.endswith("/SKILL.md"):
        incoming_path.write_text("updated Git child content")
        service._sync_publish_skills_repo(["git://old/retained"])
        assert archives[-1][incoming] == "updated Git child content"
        assert (shared / incoming).read_text() == "updated Git child content"

        incoming_path.unlink()
        service._sync_publish_skills_repo(["git://old/retained"])
        assert incoming not in archives[-1]
        assert not (shared / incoming).exists()

    service._sync_publish_skills_repo([])

    assert "old/retained/SKILL.md" not in archives[-1]
    assert not (shared / "old/retained/SKILL.md").exists()
    assert not (shared / ".retained-skills").exists()
    if incoming and not incoming.endswith("/SKILL.md"):
        assert (shared / incoming).read_text() == "incoming Git file"
