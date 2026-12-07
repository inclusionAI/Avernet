"""Real filesystem regression for bounded symlink counting."""
import os

import pytest

from engine.community.plugins.file_count_worker import count


def test_links_count_logical_entries_and_external_allowed_root(tmp_path):
    root = tmp_path / '.openclaw'
    work = root / 'workspace'
    work.mkdir(parents=True)
    external = tmp_path / 'openclawExt' / 'clawmind'
    external.mkdir(parents=True)
    (external / 'a').write_text('a')
    (work / 'a').write_text('a')
    (work / 'file-link').symlink_to('a')
    (work / 'clawmind').symlink_to('../../openclawExt/clawmind')
    (work / 'alias').symlink_to('clawmind')
    assert count(str(root), 'workspace') == 4
    assert count(str(root), 'workspace/clawmind') == 1
    assert count(str(root), str(external)) == 1
    (external / 'sub').mkdir()
    (external / 'sub' / 'nested').touch()
    assert count(str(root), 'workspace/alias/sub') == 1


@pytest.mark.parametrize('kind', ['self', 'mutual', 'outside', 'dangling', 'ancestor'])
def test_abnormal_links_are_skipped(tmp_path, kind):
    root = tmp_path / 'root'
    root.mkdir()
    (root / 'file').write_text('a')
    link = root / 'link'
    target = {'self': 'link', 'mutual': 'other', 'outside': '/etc',
              'dangling': 'missing', 'ancestor': '.'}[kind]
    link.symlink_to(target)
    if kind == 'mutual':
        (root / 'other').symlink_to('link')
    assert count(str(root), '.') == 1
    if kind != 'ancestor':
        assert count(str(root), 'link') == 0


def test_directory_aliases_not_globally_deduplicated(tmp_path):
    root = tmp_path / 'root'
    child = root / 'dir'
    child.mkdir(parents=True)
    (child / 'file').touch()
    os.link(child / 'file', child / 'hardlink')
    (root / 'alias').symlink_to('dir')
    assert count(str(root), '.') == 4


def test_backlink_parent_does_not_reenter_active_ordinary_child(tmp_path):
    root = tmp_path / 'root'
    sub = root / 'sub'
    sub.mkdir(parents=True)
    (sub / 'sub-file').touch()
    (root / 'parent-file').touch()
    (sub / 'backlink').symlink_to('..')
    skipped = {}
    assert count(str(root), 'sub', skipped) == 2
    assert skipped == {'cycle': 1}


def test_link_dotdot_uses_resolved_parent_not_lexical_parent(tmp_path):
    root = tmp_path / 'root'
    work = root / 'workspace'
    deep = root / 'other' / 'deep'
    deep.mkdir(parents=True)
    work.mkdir()
    (deep.parent / 'file').touch()
    (work / 'bridge').symlink_to('../other/deep')
    (work / 'target').symlink_to('bridge/../file')
    assert count(str(root), 'workspace') == 1


def test_linked_subtree_ordinary_scan_error_is_not_skipped(tmp_path, monkeypatch):
    from engine.community.plugins import file_count_worker as worker
    root = tmp_path / 'root'
    child = root / 'child'
    child.mkdir(parents=True)
    (root / 'alias').symlink_to('child')

    def vanished(_fd):
        raise FileNotFoundError

    monkeypatch.setattr(worker.os, 'scandir', vanished)
    with pytest.raises(worker.ScanError, match='directory_changed'):
        count(str(root), 'alias')


def test_symlink_replacement_during_resolution_fails(tmp_path, monkeypatch):
    from engine.community.plugins import file_count_worker as worker
    child = tmp_path / 'child'
    child.mkdir()
    link = tmp_path / 'link'
    link.symlink_to('child')
    readlink = worker.os.readlink

    def replace(name, **kwargs):
        result = readlink(name, **kwargs)
        link.rename(tmp_path / 'old-link')
        link.symlink_to('/etc')
        return result

    monkeypatch.setattr(worker.os, 'readlink', replace)
    with pytest.raises(worker.ScanError, match='directory_changed'):
        count(str(tmp_path), 'link')


def test_intermediate_outside_link_is_not_lexically_cancelled(tmp_path):
    root = tmp_path / 'root'
    root.mkdir()
    (root / 'file').touch()
    (root / 'escape').symlink_to('/etc')
    (root / 'cancelled').symlink_to('escape/../file')
    skipped = {}
    assert count(str(root), 'cancelled', skipped) == 0
    assert skipped == {'outside': 1}


def test_special_link_and_dangling_intermediate_are_skipped(tmp_path):
    os.mkfifo(tmp_path / 'pipe')
    (tmp_path / 'link').symlink_to('pipe')
    (tmp_path / 'broken').symlink_to('pipe/subdir')
    skipped = {}
    assert count(str(tmp_path), '.', skipped) == 0
    assert skipped == {'dangling': 1}


def test_permission_failure_in_link_target_remains_error(tmp_path, monkeypatch):
    from engine.community.plugins import file_count_worker as worker
    child = tmp_path / 'child'
    child.mkdir()
    (tmp_path / 'link').symlink_to('child')
    opening = worker.os.open

    def denied(name, flags, **kwargs):
        if name == 'child':
            raise PermissionError
        return opening(name, flags, **kwargs)

    monkeypatch.setattr(worker.os, 'open', denied)
    with pytest.raises(worker.ScanError, match='permission_denied'):
        count(str(tmp_path), 'link')


def test_requested_directory_replaced_before_open_is_detected(tmp_path, monkeypatch):
    from engine.community.plugins import file_count_worker as worker
    child = tmp_path / 'child'
    child.mkdir()
    opening = worker.os.open

    def replace(name, flags, **kwargs):
        if name == 'child':
            child.rename(tmp_path / 'old')
            child.mkdir()
        return opening(name, flags, **kwargs)

    monkeypatch.setattr(worker.os, 'open', replace)
    with pytest.raises(worker.ScanError, match='directory_changed'):
        count(str(tmp_path), 'child')


def test_link_to_shared_parent_is_outside_and_extra_root_must_be_real(tmp_path):
    from engine.community.plugins.file_count_worker import ScanError
    root = tmp_path / 'root'
    root.mkdir()
    (root / 'parent').symlink_to('..')
    skipped = {}
    assert count(str(root), 'parent', skipped) == 0
    assert skipped == {'outside': 1}
    (tmp_path / 'openclawExt').symlink_to(root)
    with pytest.raises(ScanError, match='path_forbidden'):
        count(str(root), str(tmp_path / 'openclawExt'))


@pytest.mark.asyncio
async def test_scan_budget_and_bounded_skip_logs(tmp_path, monkeypatch, caplog):
    from engine.community.plugins import file_count as scanner
    from engine.community.kernel.file_count import file_count_request_id
    import asyncio
    import logging

    root = tmp_path / 'root'
    root.mkdir()
    (root / 'private-target-must-not-be-logged').symlink_to('/secret-do-not-log')
    (root / 'dangling').symlink_to('missing')
    (root / 'cycle').symlink_to('cycle')
    original_timeout = asyncio.timeout
    budgets = []

    def timeout(delay):
        budgets.append(delay)
        return original_timeout(delay)

    monkeypatch.setattr(scanner.asyncio, 'timeout', timeout)
    request_context = file_count_request_id.set('skip-test')
    try:
        with caplog.at_level(logging.INFO, logger='engine.file_count'):
            result = await scanner.count_files(root, '.')
    finally:
        file_count_request_id.reset(request_context)
    assert result['file_count'] == 0
    assert 120 in budgets
    event = next(r for r in caplog.records if r.msg == 'engine.file_count.scan_completed')
    assert event.skipped_links == {'outside': 1, 'dangling': 1, 'cycle': 1}
    assert event.request_id == 'skip-test'
    assert 'secret-do-not-log' not in caplog.text


def test_openclaw_legacy_and_pool_skills_local_exclusion(tmp_path):
    # Host ancestor named skills-local outside allowed_roots must not exclude files inside root.
    host_prefix = tmp_path.resolve() / "skills-local"
    root = host_prefix / ".openclaw"
    work = root / "workspace"
    pool_local = work / "skills-pool" / "skills-local" / "w"
    pool_repo = work / "skills-pool" / "skills-repo" / "repo_s"
    pool_center = work / "skills-pool" / "skill-center" / "uuid-1" / "v1"
    skills = work / "skills"
    for directory in (pool_local, pool_repo, pool_center, skills, work / "notes", work / "my-skills-local"):
        directory.mkdir(parents=True)

    (pool_local / "SKILL.md").write_text("local skill")
    (pool_repo / "SKILL.md").write_text("repo skill")
    (pool_center / "SKILL.md").write_text("center skill")
    (skills / "skills-local").symlink_to("../skills-pool/skills-local", target_is_directory=True)
    (skills / "w").symlink_to("../skills-pool/skills-local/w", target_is_directory=True)
    (skills / "w-file.md").symlink_to("../skills-pool/skills-local/w/SKILL.md")
    (skills / "repo_s").symlink_to("../skills-pool/skills-repo/repo_s", target_is_directory=True)
    (skills / "center_s").symlink_to("../skills-pool/skill-center/uuid-1/v1", target_is_directory=True)
    # Ordinary file named skills-local and symlink to it must remain counted.
    (work / "notes" / "skills-local").write_text("plain file named skills-local")
    (work / "notes" / "link-to-file").symlink_to("skills-local")
    # Sibling directory containing substring must remain counted.
    (work / "my-skills-local" / "a.txt").write_text("sibling dir")

    # Full count includes pool_local(1) + skills/skills-local(1) + skills/w(1) + skills/w-file.md(1)
    # + pool_repo(1) + skills/repo_s(1) + pool_center(1) + skills/center_s(1)
    # + notes/skills-local(1) + notes/link-to-file(1) + my-skills-local/a.txt(1) = 11.
    assert count(str(root), "workspace", exclude_skills_local=False) == 11

    excluded = {}
    effective = count(str(root), "workspace", exclude_skills_local=True, excluded=excluded)
    # Remaining: pool_repo(1) + skills/repo_s(1) + pool_center(1) + skills/center_s(1)
    # + notes/skills-local(1) + notes/link-to-file(1) + my-skills-local/a.txt(1) = 7.
    assert effective == 7
    assert excluded == {"skills_local": 4}


def test_logical_and_physical_symlink_build_ignore_interaction(tmp_path):
    base = tmp_path.resolve()
    root = base / ".openclaw"
    work = root / "workspace"
    work.mkdir(parents=True)

    external = base / "openclawExt" / "clawmind"
    (external / "cache").mkdir(parents=True)
    (external / "skills-local" / "ext_local").mkdir(parents=True)
    (external / "keep.txt").write_text("keep")
    (external / "cache" / "tmp.txt").write_text("cache")
    (external / "skills-local" / "ext_local" / "SKILL.md").write_text("ext local")

    ignored = work / "ignored"
    ignored.mkdir()
    (ignored / "a.txt").write_text("ignored")
    keep_dir = work / "keep_dir"
    keep_dir.mkdir()
    (keep_dir / "k.txt").write_text("k")

    (work / "clawmind").symlink_to("../../openclawExt/clawmind", target_is_directory=True)
    (work / "alias_ignored").symlink_to("ignored", target_is_directory=True)
    (work / "alias_ignored_file").symlink_to("ignored/a.txt")
    (work / "link_self_ignored").symlink_to("keep_dir", target_is_directory=True)

    rules = ("workspace/clawmind/cache", "workspace/ignored", "workspace/link_self_ignored")
    excluded = {}
    total = count(
        str(root),
        "workspace",
        ignore_paths=rules,
        exclude_skills_local=True,
        excluded=excluded,
    )
    # Counted: keep_dir/k.txt (1) + clawmind/keep.txt (1) = 2.
    # Excluded: ignored, alias_ignored, alias_ignored_file, link_self_ignored, clawmind/cache, clawmind/skills-local.
    assert total == 2
    assert excluded == {"build_ignore": 5, "skills_local": 1}

    # Direct query to symlink whose physical target is ignored returns 0.
    assert count(str(root), "workspace/alias_ignored", ignore_paths=rules) == 0
    # Direct query to external allowed root outside rule_roots is not hit by .openclaw relative rules,
    # but still respects exclude_skills_local.
    assert count(str(root), str(external), ignore_paths=rules, exclude_skills_local=True) == 2
    assert count(str(root), str(external), ignore_paths=rules, exclude_skills_local=False) == 3


def test_link_dotdot_still_uses_physical_parent_under_filtering(tmp_path):
    root = tmp_path.resolve() / "root"
    work = root / "workspace"
    deep = root / "other" / "deep"
    deep.mkdir(parents=True)
    work.mkdir()
    (deep.parent / "file").touch()
    (work / "bridge").symlink_to("../other/deep")
    (work / "target").symlink_to("bridge/../file")
    assert count(str(root), "workspace", ignore_paths=("workspace/unrelated",), exclude_skills_local=True) == 1
