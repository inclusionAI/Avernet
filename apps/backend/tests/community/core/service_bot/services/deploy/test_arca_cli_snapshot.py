"""Service builds publish the Engine-owned CLI directory as opaque data."""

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
