"""Configured root aliases retain counting and unrelated-target confinement."""
import logging

import pytest

from engine.community.kernel.file_count import FileCountPolicy
from engine.community.plugins.file_count import count_files
from engine.community.plugins.file_count_worker import ScanError, count


@pytest.mark.asyncio
@pytest.mark.parametrize('effective', [False, True])
async def test_workspace_counts_through_extension_root_alias(tmp_path, caplog, effective):
    root = tmp_path / '.openclaw'
    work = root / 'workspace'
    work.mkdir(parents=True)
    physical = tmp_path / 'opt' / 'openclawExt'
    extension = physical / 'clawmind'
    extension.mkdir(parents=True)
    (extension / 'file').touch()
    (extension / 'file-alias').symlink_to('file')
    outside = tmp_path / 'private'
    outside.mkdir()
    (outside / 'secret').touch()
    (extension / 'outside').symlink_to(outside)
    (extension / 'dangling').symlink_to('missing')
    (extension / 'loop').symlink_to('.')
    (tmp_path / 'openclawExt').symlink_to(physical, target_is_directory=True)
    (work / 'clawmind').symlink_to('../../openclawExt/clawmind')
    policy = FileCountPolicy(paths=(), ignore_revision=0) if effective else None

    with caplog.at_level(logging.INFO, logger='engine.file_count'):
        result = await count_files(root, 'workspace', policy=policy)

    assert result['file_count'] == 2
    assert result['skills_local_file_count'] == 0
    assert result['complete'] is True
    assert result['timed_out'] is False
    event = next(r for r in caplog.records if r.msg == 'engine.file_count.scan_completed')
    assert event.root_symlink_policy == 'follow_configured_targets'
    assert event.skipped_links == {'outside': 1, 'dangling': 1, 'cycle': 1}


@pytest.mark.parametrize('ancestor', [False, True])
def test_configured_root_and_ancestor_aliases_are_counted(tmp_path, ancestor):
    physical = tmp_path / 'physical'
    work = physical / 'workspace'
    work.mkdir(parents=True)
    (work / 'file').touch()
    alias = tmp_path / 'alias'
    alias.symlink_to(physical, target_is_directory=True)
    root = alias / 'workspace' if ancestor else alias
    path = '.' if ancestor else 'workspace'
    assert count(str(root), path, allowed_roots=(root,)) == 1


def test_root_alias_does_not_authorize_its_physical_parent(tmp_path):
    physical = tmp_path / 'physical' / 'extension'
    physical.mkdir(parents=True)
    (physical.parent / 'secret').touch()
    (physical / 'outside').symlink_to('..')
    (physical / 'file').touch()
    alias = tmp_path / 'alias'
    alias.symlink_to(physical)
    skipped = {}
    assert count(str(alias), '.', skipped, allowed_roots=(alias,)) == 1
    assert skipped == {'outside': 1}
    with pytest.raises(ScanError, match='path_forbidden'):
        count(str(alias), '../secret', allowed_roots=(alias,))
    with pytest.raises(ScanError, match='path_forbidden'):
        count(str(alias), str(physical.parent), allowed_roots=(alias,))


def test_root_alias_to_filesystem_root_is_rejected(tmp_path):
    alias = tmp_path / 'alias'
    alias.symlink_to('/')
    with pytest.raises(ScanError, match='path_forbidden'):
        count(str(alias), '.', allowed_roots=(alias,))


@pytest.mark.asyncio
async def test_effective_alias_preserves_ignore_and_local_skill_counts(tmp_path):
    root = tmp_path / '.openclaw'
    work = root / 'workspace'
    work.mkdir(parents=True)
    physical = tmp_path / 'physical'
    extension = physical / 'clawmind'
    extension.mkdir(parents=True)
    (extension / 'keep').touch()
    (extension / 'ignored').touch()
    alias = tmp_path / 'openclawExt'
    alias.symlink_to(physical)
    (work / 'clawmind').symlink_to(alias / 'clawmind')
    policy = FileCountPolicy(paths=('workspace/clawmind/ignored',), ignore_revision=7)
    result = await count_files(root, 'workspace', policy=policy, local_roots=(alias / 'clawmind',))
    assert result['file_count'] == 1
    assert result['skills_local_file_count'] == 1
    assert result['complete'] is True


def test_root_alias_retargeted_during_resolution_is_detected(tmp_path, monkeypatch):
    from engine.community.plugins import file_count_worker as worker

    physical = tmp_path / 'physical'
    physical.mkdir()
    alias = tmp_path / 'alias'
    alias.symlink_to(physical)
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'secret').touch()
    original_readlink = worker.os.readlink

    def retarget(name, **kwargs):
        target = original_readlink(name, **kwargs)
        if name == 'alias' and 'dir_fd' in kwargs:
            alias.rename(tmp_path / 'old-alias')
            alias.symlink_to(outside)
        return target

    monkeypatch.setattr(worker.os, 'readlink', retarget)
    with pytest.raises(ScanError, match='directory_changed'):
        count(str(alias), '.', allowed_roots=(alias,))


@pytest.mark.parametrize('ancestor', [False, True])
def test_configured_root_alias_chain_is_counted(tmp_path, ancestor):
    physical = tmp_path / 'physical'
    work = physical / 'workspace'
    work.mkdir(parents=True)
    (work / 'file').touch()
    intermediate = tmp_path / 'intermediate'
    intermediate.symlink_to(physical)
    alias = tmp_path / 'alias'
    alias.symlink_to(intermediate)
    root = alias / 'workspace' if ancestor else alias
    path = '.' if ancestor else 'workspace'
    assert count(str(root), path, allowed_roots=(root,)) == 1
