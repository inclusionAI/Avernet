import hashlib
import os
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


@pytest.fixture
def publication(tmp_path, monkeypatch):
    if not shutil.which("rsync") or not shutil.which("tar"):
        pytest.skip("requires rsync and tar")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("COPYFILE_DISABLE", "1")  # macOS tar omits AppleDouble metadata.
    git_tree = tmp_path / "git"
    shared = tmp_path / "shared"
    service = GitSyncService.__new__(GitSyncService)
    service.config = SimpleNamespace(
        skills_target=git_tree,
        skills_oss=shared,
        subtrees=[{"name": "skills", "oss_dir": shared}],
        oss_archive_path="skills.tar.gz",
    )
    archives = []
    archive_links = []

    def capture_archive(_key, filename):
        with tarfile.open(filename) as archive:
            archives.append({
                member.name.removeprefix("./"): archive.extractfile(member).read().decode()
                for member in archive.getmembers() if member.isfile()
            })
            archive_links.append({
                member.name.removeprefix("./"): member.linkname
                for member in archive.getmembers() if member.issym()
            })
        return True

    service._oss_storage = MagicMock()
    service._oss_storage.put_file.side_effect = capture_archive
    service._sync_refresh_meta_to_oss = MagicMock()
    return service, archives, archive_links


@pytest.mark.parametrize("incoming", [
    "", "old", "old/retained", "old/retained/references/rules.md", "old/retained/new-skill/SKILL.md",
])
def test_publication_keeps_referenced_package_in_both_formats(publication, incoming):
    service, archives, archive_links = publication
    git_tree = service.config.skills_target
    shared = service.config.skills_oss
    if incoming:
        incoming_path = git_tree / incoming
        incoming_path.parent.mkdir(parents=True)
        incoming_path.write_text("incoming Git file")

    files = [
        (git_tree, "updated/SKILL.md", "new content"),
        (shared, "updated/SKILL.md", "old"),
        (shared, "old/retained/SKILL.md", "retained manifest"),
        (shared, "old/retained/references/rules.md", "retained rules"),
        (shared, "old/unreferenced/SKILL.md", "should be deleted"),
    ]
    current_children = {}
    current_links = {}
    if incoming.endswith("/SKILL.md"):
        current_children = {
            "old/retained/child[1]/SKILL.md": "new child manifest",
            "old/retained/group/child/SKILL.md": "current grouped child manifest",
            "current-group/child/SKILL.md": "current linked child manifest",
        }
        current_links = {
            "old/retained/linked": "../../current-group",
            "old/linked-parent": "../current-group",
        }
        files.extend((git_tree, path, content) for path, content in current_children.items())
        files.extend([
            (shared, "old/retained/child[1]/SKILL.md", "old child manifest"),
            (shared, "old/retained/child[1]/stale.md", "stale child attachment"),
            (shared, "old/retained/group", "old file in place of the Git directory"),
            (shared, "old/retained/linked/child/SKILL.md", "stale linked child manifest"),
            (shared, "old/linked-parent/SKILL.md", "retained root manifest at a Git symlink"),
        ])

    for root, relative, content in files:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        if relative == "old/retained/child[1]/SKILL.md":
            os.utime(path, (100, 100))
    for relative, target in current_links.items():
        (git_tree / relative).symlink_to(target, target_is_directory=True)

    cache_key = hashlib.sha256(b"git://old/retained").hexdigest()
    incomplete = shared / ".retained-skills" / cache_key / "package"
    incomplete.mkdir(parents=True)
    (incomplete / "SKILL.md").write_text("partially uploaded manifest")
    retained_paths = ["git://old/retained"]
    git_paths = {"git://updated"}
    git_paths.update(f"git://{path.removesuffix('/SKILL.md')}" for path in current_children)
    incoming_skill = f"git://{incoming.removesuffix('/SKILL.md')}"
    if incoming.endswith("/SKILL.md"):
        git_paths.add(incoming_skill)
        git_paths.update(f"git://{path}/child" for path in current_links)
        retained_paths.append("git://old/linked-parent")
    service._sync_publish_skills_repo(retained_paths, git_paths)

    expected = {
        "updated/SKILL.md": "new content",
        "old/retained/SKILL.md": "retained manifest",
        "old/retained/references/rules.md": "retained rules",
        **current_children,
    }
    if incoming.endswith("/SKILL.md"):
        expected[incoming] = "incoming Git file"
    assert archives[-1] == expected
    assert archive_links[-1] == current_links
    for relative in current_links:
        assert (shared / relative).is_symlink()
        assert (shared / relative / "child/SKILL.md").read_text() == "current linked child manifest"
    assert {
        path.relative_to(shared).as_posix(): path.read_text()
        for path in shared.rglob("*")
        if path.is_file() and path.relative_to(shared).parts[0] != ".retained-skills"
    } == expected
    assert not (git_tree / "old/retained/SKILL.md").exists()
    if incoming.endswith("/SKILL.md"):
        incoming_path.write_text("updated Git child content")
        service._sync_publish_skills_repo(retained_paths, git_paths)
        assert archives[-1][incoming] == "updated Git child content"
        assert (shared / incoming).read_text() == "updated Git child content"

        incoming_path.unlink()
        git_paths.remove(incoming_skill)
        service._sync_publish_skills_repo(retained_paths, git_paths)
        assert incoming not in archives[-1]
        assert not (shared / incoming).exists()

        for relative in (*current_children, *current_links):
            (git_tree / relative).unlink()
        git_paths = {"git://updated"}
        service._sync_publish_skills_repo(retained_paths, git_paths)

        # The pinned and previous Git manifests share their size and mtime.
        restored_child = "old/retained/child[1]/SKILL.md"
        assert archives[-1][restored_child] == "old child manifest"
        assert (shared / restored_child).read_text() == archives[-1][restored_child]

        # Reintroduce the Git child as the retained parent loses its references.
        (git_tree / restored_child).write_text(current_children[restored_child])
        os.utime(git_tree / restored_child, (100, 100))
        git_paths.add("git://old/retained/child[1]")

        with patch.object(service, "_rsync_subtree", side_effect=RuntimeError("interrupted")) as rsync:
            with pytest.raises(RuntimeError, match="interrupted"):
                service._sync_publish_skills_repo([], git_paths)
        assert "--exclude=/.retained-skills" in rsync.call_args.kwargs["options"]
        assert (shared / ".retained-skills").is_dir()

    service._sync_publish_skills_repo([], git_paths)

    assert "old/retained/SKILL.md" not in archives[-1]
    assert not (shared / "old/retained/SKILL.md").exists()
    assert not (shared / ".retained-skills").exists()
    if incoming.endswith("/SKILL.md"):
        assert archives[-1][restored_child] == current_children[restored_child]
        assert (shared / restored_child).read_text() == archives[-1][restored_child]
    elif incoming:
        assert (shared / incoming).read_text() == "incoming Git file"


@pytest.mark.parametrize("attachment", ["parent/child", "parent/child/current.md"])
def test_current_git_ancestor_owns_retained_child_path(publication, attachment):
    service, archives, _ = publication
    git_tree = service.config.skills_target
    shared = service.config.skills_oss
    current_files = {
        "parent/SKILL.md": "current parent manifest",
        attachment: "current parent attachment",
    }
    retained_path = "git://parent/child"
    previous_manifest = shared / "parent/child/SKILL.md"
    previous_manifest.parent.mkdir(parents=True)
    previous_manifest.write_text("retained child manifest")
    for relative, content in current_files.items():
        path = git_tree / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    service._sync_publish_skills_repo([retained_path], {"git://parent"})

    assert archives[-1] == current_files
    assert (shared / attachment).read_text() == current_files[attachment]
    assert not previous_manifest.exists()
    cache_key = hashlib.sha256(retained_path.encode()).hexdigest()
    pinned = shared / ".retained-skills" / cache_key
    assert (pinned / ".complete").is_file()
    assert (pinned / "package/SKILL.md").read_text() == "retained child manifest"
