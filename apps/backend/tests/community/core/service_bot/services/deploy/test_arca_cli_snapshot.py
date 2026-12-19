"""Service builds publish the Engine-owned CLI directory as opaque data."""

import errno
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from agentclaw.community.core.service_bot.services.deploy import arca_snapshot_producer
from agentclaw.community.core.service_bot.services.deploy.arca_snapshot_producer import (
    ArcaSnapshotProducer,
)
from agentclaw.community.core.service_bot.services.deploy.artifact_build_request import (
    ArtifactBuildRequest,
    ServiceArtifactBuildError,
    ServiceArtifactBuildErrorCode,
)


@pytest.fixture
def build_cli_snapshot(tmp_path):
    draft = tmp_path / "cli" / "draft" / "openclaw"
    target = tmp_path / "7" / "openclaw"
    target.mkdir(parents=True)
    build = Mock()
    build.build.return_value = {"success": True, "build_target_path": str(target)}
    skills_manifest = Mock()
    skills_manifest.capture.return_value = None
    producer = ArcaSnapshotProducer(build, skills_manifest)
    request = ArtifactBuildRequest.create(bot={"active_engine": "openclaw"}, version=7)
    return draft, target / "cli", lambda: producer.produce_artifact(request)


def _write_files(directory: Path, files: dict[str, bytes]) -> None:
    for name, payload in files.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)


def _read_files(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in directory.rglob("*")
        if path.is_file()
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    "files",
    [
        {"cli-bundle.json": b'{"future_field": true}', "cli-bundle.new-format.tar.gz": b"data"},
        {"future/state.bin": b"\x00\xff", ".opaque": b"other data"},
        {"cli-bundle.json": b"not JSON"},
    ],
)
def test_arca_build_copies_opaque_cli_directory(build_cli_snapshot, files):
    draft, published, build = build_cli_snapshot
    _write_files(draft, files)

    assert build().success
    assert _read_files(published) == files


@pytest.mark.unit
@pytest.mark.parametrize("empty_draft", [False, True])
def test_arca_build_skips_missing_or_empty_cli_directory(build_cli_snapshot, empty_draft):
    draft, published, build = build_cli_snapshot
    if empty_draft:
        draft.mkdir(parents=True)

    assert build().success
    assert not published.exists()


@pytest.mark.unit
@pytest.mark.parametrize("relative_link", [".", "draft", "draft/openclaw", "draft/openclaw/nested/link"])
def test_arca_build_rejects_cli_symlinks(tmp_path, build_cli_snapshot, relative_link):
    _, published, build = build_cli_snapshot
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_bytes(b"outside data")
    link = tmp_path / "cli" / relative_link
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside, target_is_directory=True)

    with pytest.raises(ServiceArtifactBuildError) as error:
        build()

    assert error.value.code is ServiceArtifactBuildErrorCode.SNAPSHOT_INVALID
    assert not published.exists()


@pytest.mark.unit
def test_arca_build_rejects_total_cli_snapshot_over_limit(build_cli_snapshot, monkeypatch):
    draft, published, build = build_cli_snapshot
    _write_files(draft, {"first": b"123", "nested/second": b"456"})
    monkeypatch.setattr(arca_snapshot_producer, "_MAX_CLI_SNAPSHOT_BYTES", 5)

    with pytest.raises(ServiceArtifactBuildError, match="无法复制草稿 CLI 快照"):
        build()

    assert not published.exists()
    assert list(published.parent.iterdir()) == []


@pytest.mark.unit
def test_arca_build_atomically_replaces_existing_cli_directory(build_cli_snapshot):
    draft, published, build = build_cli_snapshot
    _write_files(published, {"obsolete": b"old", "same-name": b"previous"})
    files = {"same-name": b"new", "new-directory/current": b"current"}
    _write_files(draft, files)

    assert build().success
    assert _read_files(published) == files
    assert list(published.parent.iterdir()) == [published]


@pytest.mark.unit
def test_arca_build_keeps_existing_cli_directory_when_copy_fails(build_cli_snapshot, monkeypatch):
    draft, published, build = build_cli_snapshot
    previous_files = {"same-name": b"old data", "previous-only": b"previous data"}
    _write_files(published, previous_files)
    _write_files(draft, {"same-name": b"new data"})

    real_stage_file = arca_snapshot_producer._stage_cli_file

    def fail_after_staging(*args):
        real_stage_file(*args)
        raise OSError("simulated copy failure")

    monkeypatch.setattr(arca_snapshot_producer, "_stage_cli_file", fail_after_staging)

    with pytest.raises(ServiceArtifactBuildError, match="无法复制草稿 CLI 快照"):
        build()

    assert _read_files(published) == previous_files
    assert list(published.parent.iterdir()) == [published]


def _mock_exchange(monkeypatch, code):
    exchange = Mock(return_value=-1)
    libc = Mock(renameat2=exchange, renamex_np=exchange)
    monkeypatch.setattr(arca_snapshot_producer.ctypes, "CDLL", Mock(return_value=libc))
    monkeypatch.setattr(arca_snapshot_producer.ctypes, "get_errno", lambda: code)
    return exchange


@pytest.mark.unit
@pytest.mark.parametrize("code", [errno.EINVAL, errno.EOPNOTSUPP, errno.ENOSYS, errno.EPERM, errno.EXDEV])
def test_cli_rebuild_without_exchange(build_cli_snapshot, monkeypatch, code):
    draft, published, build = build_cli_snapshot
    _write_files(draft, {"nested/data": b"old", "obsolete": b"remove"})
    assert build().success
    (draft / "obsolete").unlink()
    files = {"nested/data": b"new", ".future/archive": b"opaque"}
    _write_files(draft, files)
    exchange = _mock_exchange(monkeypatch, code)

    assert build().success
    exchange.assert_called_once()
    assert _read_files(published) == files
    assert list(published.parent.iterdir()) == [published]


@pytest.mark.unit
def test_cli_rebuild_skips_identical_tree(build_cli_snapshot, monkeypatch):
    draft, published, build = build_cli_snapshot
    files = {"nested/.data": b"\x00" * (1024 * 1024 + 1), "empty": b""}
    _write_files(draft, files)
    (draft / "empty-dir").mkdir()
    assert build().success
    replace = Mock(side_effect=AssertionError("unchanged CLI must not be renamed"))
    monkeypatch.setattr(os, "replace", replace)
    exchange = _mock_exchange(monkeypatch, errno.EIO)

    assert build().success
    exchange.assert_not_called()
    assert _read_files(published) == files
    assert (published / "empty-dir").is_dir()
    assert list(published.parent.iterdir()) == [published]


@pytest.mark.unit
@pytest.mark.parametrize("rollback_fails", [False, True])
def test_cli_rebuild_restores_backup_on_install_failure(build_cli_snapshot, monkeypatch, rollback_fails):
    draft, published, build = build_cli_snapshot
    previous = {"nested/data": b"old", "other": b"keep"}
    _write_files(published, previous)
    _write_files(draft, {"nested/data": b"new"})
    _mock_exchange(monkeypatch, errno.EINVAL)
    replace = os.replace
    logger = Mock()
    monkeypatch.setattr(arca_snapshot_producer, "logger", logger)

    def fail_install(source, target):
        if target == published and not published.exists():
            if source.name == "cli":
                raise OSError(errno.EIO, "sensitive detail")
            if rollback_fails:
                raise OSError(errno.EACCES, "sensitive detail")
        replace(source, target)

    monkeypatch.setattr(os, "replace", fail_install)
    with pytest.raises(ServiceArtifactBuildError) as error:
        build()

    assert error.value.code is ServiceArtifactBuildErrorCode.SNAPSHOT_INVALID
    assert error.value.__cause__.errno == errno.EIO
    assert "sensitive detail" not in repr(error.value.__cause__)
    assert "sensitive detail" not in str(logger.mock_calls)
    assert logger.error.call_args.args[1:] == ("replace_destination", errno.EIO, "OSError")
    if rollback_fails:
        retained = [p for p in published.parent.parent.iterdir() if p != published.parent]
        assert len(retained) == 1
        assert _read_files(retained[0] / "backup") == previous
    else:
        assert _read_files(published) == previous
        assert list(published.parent.iterdir()) == [published]
        assert list(published.parent.parent.iterdir()) == [published.parent]


@pytest.mark.unit
def test_cli_rebuild_restores_backup_when_backup_rename_raises_after_moving(build_cli_snapshot, monkeypatch):
    draft, published, build = build_cli_snapshot
    previous = {"nested/data": b"old"}
    _write_files(published, previous)
    _write_files(draft, {"nested/data": b"new"})
    _mock_exchange(monkeypatch, errno.EINVAL)
    replace = os.replace

    def flaky_backup_rename(source, target):
        replace(source, target)
        if source == published and target.name == "backup":
            raise OSError(errno.EIO, "remote ack lost after move")

    monkeypatch.setattr(os, "replace", flaky_backup_rename)
    with pytest.raises(ServiceArtifactBuildError) as error:
        build()

    assert error.value.__cause__.errno == errno.EIO
    assert "remote ack lost" not in repr(error.value.__cause__)
    assert _read_files(published) == previous
    assert list(published.parent.iterdir()) == [published]
    assert list(published.parent.parent.iterdir()) == [published.parent]


@pytest.mark.unit
def test_cli_rebuild_compares_bytes_and_empty_directories(build_cli_snapshot, monkeypatch):
    draft, published, build = build_cli_snapshot
    _write_files(draft, {"nested/blob": b"new"})
    _write_files(published, {"nested/blob": b"old"})
    _mock_exchange(monkeypatch, errno.ENOSYS)
    assert build().success
    assert (published / "nested/blob").read_bytes() == b"new"
    (draft / "empty").mkdir()
    assert build().success
    assert (published / "empty").is_dir()


@pytest.mark.unit
def test_cli_rebuild_does_not_follow_published_links(build_cli_snapshot, monkeypatch):
    draft, published, build = build_cli_snapshot
    _write_files(draft, {"nested/blob": b"same"})
    published.mkdir()
    (published / "nested").symlink_to(draft / "nested", target_is_directory=True)
    _mock_exchange(monkeypatch, errno.EINVAL)
    assert build().success
    assert not (published / "nested").is_symlink()
    assert _read_files(published) == {"nested/blob": b"same"}


@pytest.mark.unit
def test_cli_rebuild_without_exchange_symbol(build_cli_snapshot, monkeypatch):
    draft, published, build = build_cli_snapshot
    _write_files(draft, {"file": b"new"})
    _write_files(published, {"file": b"old"})
    monkeypatch.setattr(arca_snapshot_producer.ctypes, "CDLL", Mock(return_value=object()))

    assert build().success
    assert _read_files(published) == {"file": b"new"}
    assert list(published.parent.iterdir()) == [published]


@pytest.mark.unit
def test_cli_rebuild_propagates_exchange_io_error(build_cli_snapshot, monkeypatch):
    draft, published, build = build_cli_snapshot
    _write_files(draft, {"file": b"new"})
    _write_files(published, {"file": b"old"})
    _mock_exchange(monkeypatch, errno.EIO)
    with pytest.raises(ServiceArtifactBuildError) as error:
        build()

    assert error.value.code is ServiceArtifactBuildErrorCode.SNAPSHOT_INVALID
    assert error.value.__cause__.errno == errno.EIO
    assert _read_files(published) == {"file": b"old"}
    assert list(published.parent.iterdir()) == [published]


@pytest.mark.unit
@pytest.mark.parametrize("reason", ["_UnsafeCliEntry", "_CliSizeLimitExceeded"])
def test_cli_validation_logs_only_stage_and_error_type(build_cli_snapshot, monkeypatch, reason):
    draft, published, build = build_cli_snapshot
    draft.mkdir(parents=True)
    if reason == "_UnsafeCliEntry":
        (draft / "private-name").symlink_to(published)
    else:
        _write_files(draft, {"private-name": b"secret"})
        monkeypatch.setattr(arca_snapshot_producer, "_MAX_CLI_SNAPSHOT_BYTES", 1)
    logger = Mock()
    monkeypatch.setattr(arca_snapshot_producer, "logger", logger)
    with pytest.raises(ServiceArtifactBuildError):
        build()

    assert logger.error.call_args.args[1:] == ("stage_draft", None, reason)
    assert "private-name" not in str(logger.mock_calls)
    assert "secret" not in str(logger.mock_calls)
