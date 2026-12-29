from __future__ import annotations

import asyncio
import fcntl
import hashlib
import importlib.util
import json
import os
import tarfile
from datetime import datetime
from pathlib import Path

import pytest
from engine.community import config
from engine.community.core.acli import operations, snapshot
from engine.community.core.acli.legacy import LEDGER
from engine.community.core.acli.operations import INSTALL, UNINSTALL, AcliOperations, OperationStore
from engine.community.core.acli.runner import AcliRunner


@pytest.fixture
def draft(fake_acli, tmp_path, install_dir, monkeypatch):
    fake, calls = fake_acli
    monkeypatch.setenv("FAKE_ACLI_FILE_LEDGER", "1")
    monkeypatch.setenv("CHAT_ENGINE", "openclaw")
    monkeypatch.setenv("BOT_TYPE", "service")
    monkeypatch.setenv("STAGE", "draft")
    monkeypatch.delenv("MIGRATION_PATH", raising=False)
    monkeypatch.delenv("SOURCE_DIR", raising=False)
    bot_data = tmp_path / "bot-data"
    bot_data.mkdir()
    monkeypatch.setenv("AGENTCLAW_BOT_DATA_ROOT", str(bot_data))
    legacy = tmp_path / "nas" / ".agentclaw"
    runner = AcliRunner(
        environ=os.environ, executable=fake.executable, install_dir=install_dir,
        legacy_install_dir=str(legacy / "bin"),
        default_bin_dir=str(tmp_path / "agentclaw-default" / "bin"),
    )
    return (
        AcliOperations(runner, OperationStore(tmp_path / "operations"), draft_dir=config.find_acli_draft_dir),
        bot_data / "cli/draft/openclaw", runner.install_root, legacy, calls,
    )


async def _change(ops, action, name, *, state="succeeded"):
    op = await ops.wait(ops.submit(action, name), 10)
    assert op.state == state, op.error
    return op


def _pointer(directory: Path) -> dict:
    return json.loads((directory / "cli-bundle.json").read_text())


def _legacy_binary(root: Path) -> Path:
    binary = root / "bin/old"
    binary.parent.mkdir(parents=True)
    binary.write_text("legacy version")
    binary.chmod(0o755)
    record = root / LEDGER / "old.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({
        "schemaVersion": 1, "name": "old-cli", "command": "old",
        "installPath": str(binary), "installSource": "market", "installMethod": "binary_copy",
        "installedVersion": "1.0.9", "installedProduct": {
            "checksum": hashlib.sha256(binary.read_bytes()).hexdigest(),
        },
    }))
    return binary


async def test_install_uninstall_publish_and_remove_old_archives(draft):
    ops, directory, _, _, _ = draft
    await _change(ops, INSTALL, "alpha")
    first = _pointer(directory)
    assert set(first) == {"schema_version", "archive", "sha256", "size_bytes", "cli_codes", "updated_at"}
    assert first["schema_version"] == 1
    assert datetime.fromisoformat(first["updated_at"]).utcoffset().total_seconds() == 0
    assert first["cli_codes"] == ["alpha"]
    archive = directory / first["archive"]
    assert archive.name == f"cli-bundle.{first['sha256']}.tar.gz"
    assert first["sha256"] == hashlib.sha256(archive.read_bytes()).hexdigest()
    assert first["size_bytes"] == archive.stat().st_size
    with tarfile.open(archive) as tar:
        assert tar.extractfile("bin/alpha").read() == b"alpha"
        assert "acli-home/.acli/tools/records/alpha.json" in tar.getnames()

    await _change(ops, INSTALL, "beta")
    assert _pointer(directory)["cli_codes"] == ["alpha", "beta"]
    assert not archive.exists()
    await _change(ops, UNINSTALL, "alpha")
    assert _pointer(directory)["cli_codes"] == ["beta"]
    await _change(ops, UNINSTALL, "beta")
    empty = _pointer(directory)
    assert (empty["archive"], empty["sha256"], empty["size_bytes"], empty["cli_codes"]) == (None, None, 0, [])
    assert {p.name for p in directory.iterdir()} == {"cli-bundle.json"}


async def test_legacy_binary_merge_preserves_version_and_default_paths(draft):
    ops, directory, root, legacy, _ = draft
    binary = _legacy_binary(legacy)
    default_bin = binary.with_name("default")
    default_bin.write_text("default bin")
    default_dir = legacy / "cli"
    default_dir.mkdir()
    (default_dir / "install-state.json").write_text("{}")
    index = (legacy / LEDGER).parent / "installed.json"
    default = {"name": "default", "installSource": "manual"}
    index.write_text(json.dumps({
        "schemaVersion": 1, "tools": [{"name": "old-cli", "installSource": "market"}, default],
    }))
    await _change(ops, INSTALL, "alpha")
    assert _pointer(directory)["cli_codes"] == ["alpha", "old-cli"]
    assert (root / "bin/old").read_text() == "legacy version"
    assert json.loads((root / LEDGER / "old.json").read_text())["installPath"] == str(root / "bin/old")
    assert not binary.exists()
    assert not (legacy / LEDGER / "old.json").exists()
    assert json.loads(index.read_text())["tools"] == [default]
    assert default_bin.read_text() == "default bin"
    assert (default_dir / "install-state.json").exists()


async def test_active_default_is_outside_the_market_snapshot_and_uninstall(draft, tmp_path):
    ops, directory, _, _, calls = draft
    default = tmp_path / "agentclaw-default" / "bin" / "dataphin"
    default.parent.mkdir(parents=True)
    default.write_text("active default")
    default.chmod(0o755)

    absent = await _change(ops, UNINSTALL, "dataphin")
    assert absent.result == {"name": "dataphin", "uninstalled": False}
    assert not any(call["args"][:2] == ["tool", "uninstall"] for call in calls())
    assert _pointer(directory)["size_bytes"] == 0

    await _change(ops, INSTALL, "alpha")
    pointer = _pointer(directory)
    assert pointer["cli_codes"] == ["alpha"]
    with tarfile.open(directory / pointer["archive"]) as archive:
        assert set(archive.getnames()) == {
            ".", "bin", "bin/alpha", "acli-home", "acli-home/.acli", "acli-home/.acli/tools",
            "acli-home/.acli/tools/records", "acli-home/.acli/tools/records/alpha.json",
        }

    await _change(ops, INSTALL, "dataphin")
    removed = await _change(ops, UNINSTALL, "dataphin")
    assert removed.result == {"name": "dataphin", "uninstalled": True}
    assert _pointer(directory)["cli_codes"] == ["alpha"]
    assert default.read_text() == "active default"
    assert os.access(default, os.X_OK)


async def test_merge_legacy_npm_with_aliases(draft):
    ops, directory, root, legacy, _ = draft
    package = legacy / "lib/node_modules/@scope/old"
    package.mkdir(parents=True)
    (package / "entry.js").write_text("market")
    bin_dir = legacy / "bin"
    bin_dir.mkdir()
    for name in ["old", "old-alias"]:
        (bin_dir / name).symlink_to("../lib/node_modules/@scope/old/entry.js")
    default = bin_dir / "default"
    default.symlink_to("../cli/default")
    ledger = legacy / LEDGER
    ledger.mkdir(parents=True)
    (ledger / "old.json").write_text(json.dumps({
        "name": "old-cli", "command": "old", "installSource": "market",
        "installMethod": "npm_global", "installedProduct": {"packageName": "@scope/old"},
    }))
    await _change(ops, INSTALL, "alpha")
    assert _pointer(directory)["cli_codes"] == ["alpha", "old-cli"]
    assert (root / "bin/old").read_text() == (root / "bin/old-alias").read_text() == "market"
    assert not package.exists()
    assert list(bin_dir.iterdir()) == [default]


async def test_uninstall_legacy_last_cli_before_first_snapshot(draft):
    ops, directory, _, legacy, calls = draft
    binary = _legacy_binary(legacy)
    op = await _change(ops, UNINSTALL, "old")
    assert op.result == {"name": "old-cli", "uninstalled": True}
    assert any(call["args"][:3] == ["tool", "uninstall", "old-cli"] for call in calls())
    assert _pointer(directory)["archive"] is None
    assert not binary.exists()


async def test_legacy_cleanup_leaves_executable_claimed_by_default_ledger(draft):
    ops, directory, _, legacy, _ = draft
    binary = _legacy_binary(legacy)
    default_record = legacy.parent / ".acli/tools/records/old.json"
    default_record.parent.mkdir(parents=True)
    default_record.write_text(json.dumps({"name": "default-cli", "command": "old"}))
    await _change(ops, INSTALL, "alpha")
    assert _pointer(directory)["cli_codes"] == ["alpha", "old-cli"]
    assert binary.read_text() == "legacy version"
    assert default_record.is_file()
    assert not (legacy / LEDGER / "old.json").exists()


async def test_failed_pointer_write_keeps_old_snapshot_and_nas_until_retry(draft, monkeypatch):
    ops, directory, _, legacy, _ = draft
    await _change(ops, INSTALL, "alpha")
    old_pointer = _pointer(directory)
    binary = _legacy_binary(legacy)
    replace = snapshot.os.replace

    def fail_pointer(src, dst):
        if Path(dst).name == "cli-bundle.json":
            assert binary.exists()
            assert _pointer(directory) == old_pointer
            raise OSError("pointer write failed")
        replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(snapshot.os, "replace", fail_pointer)
        op = await _change(ops, INSTALL, "beta", state="failed")
    assert op.error["code"] == "install_failed"
    assert _pointer(directory) == old_pointer
    assert (directory / old_pointer["archive"]).exists()
    assert binary.exists() and (legacy / LEDGER / "old.json").exists()
    op = await _change(ops, INSTALL, "beta")
    assert op.result["already_installed"]
    assert _pointer(directory)["cli_codes"] == ["alpha", "beta"]
    assert len(list(directory.glob("*.tar.gz"))) == 1
    assert not binary.exists()


async def test_uninstall_retry_rewrites_snapshot_when_the_tool_is_already_absent(draft, monkeypatch):
    ops, directory, root, _, calls = draft
    await _change(ops, INSTALL, "alpha")
    old_pointer = _pointer(directory)
    replace = snapshot.os.replace

    def fail_pointer(source, destination):
        if Path(destination).name == "cli-bundle.json":
            raise OSError("pointer write failed")
        replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(snapshot.os, "replace", fail_pointer)
        failed = await _change(ops, UNINSTALL, "alpha", state="failed")
    assert failed.error["code"] == "uninstall_failed"
    assert not (root / "bin/alpha").exists()
    assert _pointer(directory) == old_pointer

    retry = await _change(ops, UNINSTALL, "alpha")
    assert retry.result == {"name": "alpha", "uninstalled": False}
    assert _pointer(directory)["cli_codes"] == []
    assert _pointer(directory)["archive"] is None
    assert not list(directory.glob("*.tar.gz"))
    assert sum(call["args"][:2] == ["tool", "uninstall"] for call in calls()) == 1


async def test_empty_pointer_retires_stale_legacy_without_reinstalling(draft):
    ops, directory, root, legacy, calls = draft
    binary = _legacy_binary(legacy)
    snapshot.publish_snapshot(root, directory, [])
    assert (legacy / LEDGER / "old.json").is_file()

    result = await _change(ops, UNINSTALL, "old-cli")

    assert result.result == {"name": "old-cli", "uninstalled": False}
    assert _pointer(directory)["archive"] is None
    assert not any(call["args"][:2] == ["tool", "uninstall"] for call in calls())
    assert not (root / "bin/old").exists()
    assert not list((legacy / LEDGER).iterdir())
    assert not binary.exists()


@pytest.mark.parametrize("link", ["../../outside", "/tmp/outside", "../escape/return"])
def test_archive_rejects_escape_and_preserves_pointer(tmp_path, link):
    root = tmp_path / "root"
    directory = tmp_path / "draft"
    (root / "bin").mkdir(parents=True)
    snapshot.publish_snapshot(root, directory, [])
    first = _pointer(directory)
    (root / "escape").symlink_to("../outside")
    (root / "bin/cli").symlink_to(link)
    with pytest.raises(ValueError, match="symlink"):
        snapshot.publish_snapshot(root, directory, ["cli"])
    assert _pointer(directory) == first
    assert list(directory.iterdir()) == [directory / "cli-bundle.json"]


def test_cap_applies_to_compressed_bytes(tmp_path, monkeypatch):
    root = tmp_path / "root"
    directory = tmp_path / "draft"
    root.mkdir()
    (root / "large").write_bytes(os.urandom(16_384))
    monkeypatch.setattr(snapshot, "MAX_BUNDLE_BYTES", 1024)
    with pytest.raises(ValueError, match="500 MiB"):
        snapshot.publish_snapshot(root, directory, ["cli"])
    assert not list(directory.iterdir())


async def test_plain_default_directory_preserves_legacy_and_allows_local_install(draft, monkeypatch, caplog):
    ops, directory, root, legacy, _ = draft
    binary = _legacy_binary(legacy)
    bot_data = directory.parents[2]
    monkeypatch.delenv("AGENTCLAW_BOT_DATA_ROOT")
    monkeypatch.setattr(config, "ACLI_BOT_DATA_ROOTS", (bot_data,))
    await _change(ops, INSTALL, "alpha")
    assert (root / "bin/alpha").is_file()
    assert binary.exists()
    assert (legacy / LEDGER / "old.json").is_file()
    assert not directory.exists()
    assert "market_cli_bot_data_missing" in caplog.text


def test_draft_dir_prefers_first_mount_and_uses_configured_engine(draft, tmp_path, monkeypatch):
    first, second = tmp_path / "first", tmp_path / "second"
    second.mkdir()
    monkeypatch.delenv("AGENTCLAW_BOT_DATA_ROOT")
    monkeypatch.setattr(config, "ACLI_BOT_DATA_ROOTS", (first, second))
    monkeypatch.setattr(config.os.path, "ismount", lambda path: path in {first, second} and path.is_dir())
    monkeypatch.setenv("CHAT_ENGINE", "test-engine")
    assert config.find_acli_draft_dir() == second / "cli/draft/test-engine"
    first.mkdir()
    assert config.find_acli_draft_dir() == first / "cli/draft/test-engine"
    monkeypatch.setenv("CHAT_ENGINE", "../escape")
    with pytest.raises(ValueError, match="engine"):
        config.find_acli_draft_dir()


async def test_published_instance_does_not_update_draft(draft, monkeypatch):
    ops, directory, root, _, _ = draft
    monkeypatch.setenv("STAGE", "online")
    await _change(ops, INSTALL, "alpha")
    assert (root / "bin/alpha").exists()
    assert not directory.exists()


async def test_lock_covers_full_operation(draft, monkeypatch, tmp_path):
    ops, directory, _, _, calls = draft
    lock_path = tmp_path / "lock"
    monkeypatch.setattr("engine.community.core.acli.runner.CLI_BUNDLE_LOCK", str(lock_path))
    publish = operations.publish_snapshot

    def check_lock(*args):
        with lock_path.open("rb") as lock:
            with pytest.raises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        publish(*args)

    monkeypatch.setattr(operations, "publish_snapshot", check_lock)
    with lock_path.open("wb") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        op = ops.submit(INSTALL, "alpha")
        await asyncio.sleep(0.15)
        assert not calls()
        fcntl.flock(guard, fcntl.LOCK_UN)
    assert (await ops.wait(op, 10)).state == "succeeded"
    assert _pointer(directory)["cli_codes"] == ["alpha"]


async def test_ocb_bootloader_restores_published_archive_and_empty_pointer(draft, tmp_path):
    restorer_path = os.getenv("OCB_MARKET_CLI_RESTORER")
    if restorer_path is None:
        pytest.skip("set OCB_MARKET_CLI_RESTORER to the OCB Bootloader script for the cross-repo check")
    spec = importlib.util.spec_from_file_location("restore_market_clis", restorer_path)
    restorer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(restorer)
    ops, directory, root, _, _ = draft
    restored = (tmp_path / "restored").resolve()
    (root / "bin").mkdir(parents=True)
    (root / "bin/alias").symlink_to("alpha")
    await _change(ops, INSTALL, "alpha")
    restorer.restore(directory, root=restored)
    assert (restored / "bin/alias").read_text() == "alpha"
    assert (restored / LEDGER / "alpha.json").is_file()
    await _change(ops, UNINSTALL, "alpha")
    restorer.restore(directory, root=restored)
    assert list(restored.iterdir()) == []


@pytest.mark.parametrize(("change", "message"), [
    ({"schema_version": True}, "schema"),
    ({"updated_at": ""}, "snapshot metadata"),
    ({"sha256": "a" * 64}, "empty"),
    ({"archive": "cli-bundle." + "a" * 64 + ".tar.gz"}, "archive metadata"),
])
def test_invalid_pointer_does_not_count_as_committed(tmp_path, change, message):
    snapshot.publish_snapshot(tmp_path / "root", tmp_path, [])
    pointer = tmp_path / "cli-bundle.json"
    pointer.write_text(json.dumps({**_pointer(tmp_path), **change}))

    with pytest.raises(ValueError, match=message):
        snapshot.has_committed_snapshot(tmp_path)


def test_same_snapshot_reuses_archive_and_refuses_corrupt_destination(tmp_path):
    root, directory = tmp_path / "root", tmp_path / "draft"
    root.mkdir()
    (root / "cli").write_text("tool contents")
    snapshot.publish_snapshot(root, directory, ["cli"])
    pointer = _pointer(directory)
    archive = directory / pointer["archive"]
    original_inode = archive.stat().st_ino

    snapshot.publish_snapshot(root, directory, ["cli"])
    assert archive.stat().st_ino == original_inode

    archive.write_bytes(b"bad")
    pointer = _pointer(directory)
    with pytest.raises(ValueError, match="content address"):
        snapshot.publish_snapshot(root, directory, ["cli"])
    assert _pointer(directory) == pointer


def test_unlink_failure_keeps_new_pointer_committed(tmp_path, monkeypatch, caplog):
    root, directory = tmp_path / "root", tmp_path / "draft"
    root.mkdir()
    (root / "cli").write_text("tool contents")
    snapshot.publish_snapshot(root, directory, ["cli"])
    archive = directory / _pointer(directory)["archive"]
    unlink = Path.unlink

    def fail_old_archive(path, *args, **kwargs):
        if path == archive:
            raise PermissionError("archive cannot be deleted")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_old_archive)
    snapshot.publish_snapshot(root, directory, [])

    assert snapshot.has_committed_snapshot(directory)
    assert _pointer(directory)["cli_codes"] == []
    assert archive.exists()
    assert "market_cli_old_archive_cleanup_failed" in caplog.text


@pytest.mark.parametrize("problem", ["checksum", "install_path", "record_shape", "record_symlink"])
async def test_invalid_legacy_ledger_blocks_mutation_and_preserves_source(draft, problem):
    ops, directory, root, legacy, calls = draft
    binary = _legacy_binary(legacy)
    record = legacy / LEDGER / "old.json"
    if problem == "checksum":
        binary.write_text("tampered")
    elif problem == "install_path":
        data = json.loads(record.read_text())
        record.write_text(json.dumps({**data, "installPath": str(binary.with_name("other"))}))
    elif problem == "record_shape":
        record.write_text("[]")
    else:
        target = record.rename(record.with_suffix(".backup"))
        record.symlink_to(target.name)

    op = await _change(ops, INSTALL, "alpha", state="failed")

    assert op.error["code"] == "install_failed"
    assert "prepare the market CLI snapshot" in op.error["message"]
    assert not calls()
    assert not directory.exists()
    assert not (root / "bin/old").exists()
    assert binary.is_file() and record.exists()


async def test_failed_legacy_record_write_rolls_back_new_local_files(draft, monkeypatch):
    from engine.community.core.acli import legacy as legacy_module

    ops, directory, root, legacy, _ = draft
    binary = _legacy_binary(legacy)
    record = legacy / LEDGER / "old.json"

    def fail_record(*args):
        raise OSError("cannot persist local record")

    with monkeypatch.context() as patch:
        patch.setattr(legacy_module, "_write_ledger_json", fail_record)
        op = await _change(ops, INSTALL, "alpha", state="failed")
    assert op.error["code"] == "install_failed"
    assert not (root / "bin/old").exists()
    assert not directory.exists()
    assert binary.exists() and record.exists()

    await _change(ops, INSTALL, "alpha")
    assert _pointer(directory)["cli_codes"] == ["alpha", "old-cli"]


async def test_retired_legacy_record_survives_failed_cleanup_and_is_retried(draft, caplog):
    ops, directory, root, legacy, _ = draft
    binary = _legacy_binary(legacy)
    index = (legacy / LEDGER).parent / "installed.json"
    index.write_text("[]")

    await _change(ops, INSTALL, "alpha")

    assert _pointer(directory)["cli_codes"] == ["alpha", "old-cli"]
    assert "market_cli_legacy_cleanup_failed" in caplog.text
    assert not binary.exists()
    record = legacy / LEDGER / "old.json"
    retired = record.with_suffix(".retired")
    assert not record.exists()
    assert retired.is_file()

    index.write_text(json.dumps({
        "tools": [{"name": "old-cli", "installSource": "market"}],
    }))
    await _change(ops, UNINSTALL, "old-cli")

    assert not retired.exists()
    assert not (root / "bin/old").exists()
    assert json.loads(index.read_text())["tools"] == []
    assert _pointer(directory)["cli_codes"] == ["alpha"]


async def test_cancel_waits_for_snapshot_writer_and_republishes_restored_state(draft, monkeypatch, tmp_path):
    import threading

    ops, directory, root, _, _ = draft
    lock_path = tmp_path / "lock"
    monkeypatch.setattr("engine.community.core.acli.runner.CLI_BUNDLE_LOCK", str(lock_path))
    writing, release_writer = threading.Event(), threading.Event()
    publish = operations.publish_snapshot

    def pause_first_publish(install_root, output_dir, codes):
        if codes == ["alpha"]:
            writing.set()
            assert release_writer.wait(5)
        return publish(install_root, output_dir, codes)

    monkeypatch.setattr(operations, "publish_snapshot", pause_first_publish)
    op = ops.submit(INSTALL, "alpha")
    try:
        assert await asyncio.to_thread(writing.wait, 5)
        ops.cancel(INSTALL, "alpha")
        assert (await ops.wait(op, 0.1)).state == "cancelling"
        with lock_path.open("rb") as lock:
            with pytest.raises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        release_writer.set()
    assert (await ops.wait(op, 10)).state == "cancelled", op.error
    assert not (root / "bin/alpha").exists()
    assert _pointer(directory)["cli_codes"] == []


def test_snapshot_excludes_npm_and_xdg_caches_while_preserving_ledger_and_gzip_compat(
    tmp_path, monkeypatch,
):
    root, directory = tmp_path / "root", tmp_path / "draft"
    (root / "bin").mkdir(parents=True)
    (root / "bin/alpha").write_text("alpha-bin")
    ledger_record = root / "acli-home/.acli/tools/records/alpha.json"
    ledger_record.parent.mkdir(parents=True)
    ledger_record.write_text('{"name":"alpha"}')
    # Legacy container caches under acli-home must be excluded from the archive.
    (root / "acli-home/.npm/_cacache/content-v2").mkdir(parents=True)
    (root / "acli-home/.npm/_cacache/content-v2/blob").write_bytes(b"npm-cache" * 1024)
    (root / "acli-home/.cache/pip").mkdir(parents=True)
    (root / "acli-home/.cache/pip/wheel.whl").write_bytes(b"xdg-cache" * 1024)
    # A nested directory with a similar name outside acli-home stays intact.
    (root / "lib/node_modules/pkg/.cache").mkdir(parents=True)
    (root / "lib/node_modules/pkg/.cache/keep.txt").write_text("keep")

    seen_compresslevels: list[int] = []
    seen_buffer_sizes: list[int] = []
    real_gzip = snapshot.gzip.GzipFile
    real_buffered_writer = snapshot.io.BufferedWriter

    def track_gzip(*args, **kwargs):
        seen_compresslevels.append(kwargs.get("compresslevel"))
        return real_gzip(*args, **kwargs)

    def track_buffered_writer(*args, **kwargs):
        seen_buffer_sizes.append(kwargs.get("buffer_size"))
        return real_buffered_writer(*args, **kwargs)

    monkeypatch.setattr(snapshot.gzip, "GzipFile", track_gzip)
    monkeypatch.setattr(snapshot.io, "BufferedWriter", track_buffered_writer)

    snapshot.publish_snapshot(root, directory, ["alpha"])

    assert seen_compresslevels == [1]
    assert seen_buffer_sizes[0] == 4 * 1024 * 1024
    pointer = _pointer(directory)
    archive = directory / pointer["archive"]
    raw = archive.read_bytes()
    # RFC 1952 gzip magic header + SHA-256 & size metadata integrity
    assert raw[:2] == b"\x1f\x8b"
    assert pointer["sha256"] == hashlib.sha256(raw).hexdigest()
    assert pointer["size_bytes"] == len(raw)
    assert snapshot.has_committed_snapshot(directory)
    with tarfile.open(archive, mode="r:gz") as tar:
        names = set(tar.getnames())
    assert "bin/alpha" in names
    assert "acli-home/.acli/tools/records/alpha.json" in names
    assert "lib/node_modules/pkg/.cache/keep.txt" in names
    assert not any(name == "acli-home/.npm" or name.startswith("acli-home/.npm/") for name in names)
    assert not any(name == "acli-home/.cache" or name.startswith("acli-home/.cache/") for name in names)
