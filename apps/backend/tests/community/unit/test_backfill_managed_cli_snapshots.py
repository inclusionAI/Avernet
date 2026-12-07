import hashlib
import json
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from scripts import backfill_managed_cli_snapshots as backfill

LEDGER = Path("acli-home/.acli/tools/records")


@pytest.fixture
def mounts(tmp_path):
    nas = tmp_path / "nas"
    oss = tmp_path / "oss"
    legacy = nas / "tenant/bot/.agentclaw"
    legacy.mkdir(parents=True)
    return nas, oss, legacy


def _ledger(legacy, name, **fields):
    record = legacy / LEDGER / f"{name}.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"name": name, "command": name, "installSource": "market", **fields}))
    return record


def _binary(legacy, name, **fields):
    executable = legacy / "bin" / name
    executable.parent.mkdir(parents=True, exist_ok=True)
    executable.write_bytes(name.encode())
    executable.chmod(0o755)
    record = _ledger(
        legacy, name, installMethod="binary_copy",
        installPath=f"/home/admin/.agentclaw/bin/{name}", **fields,
    )
    return executable, record


def _argv(nas, oss, *flags):
    return ["--nas-root", str(nas), "--oss-root", str(oss), *flags]


def _cli(nas, oss, *flags, status=0):
    result = subprocess.run(
        [sys.executable, "-I", "-S", backfill.__file__, *_argv(nas, oss, *flags)],
        text=True, capture_output=True,
    )
    assert result.returncode == status, result.stderr
    return json.loads(result.stdout)


def test_dry_run_then_migrate_and_skip_existing_pointer(mounts):
    nas, oss, legacy = mounts
    _binary(legacy, "example")
    (nas / "tenant/empty/.agentclaw").mkdir(parents=True)
    assert _cli(nas, oss, "--dry-run", "--clean-legacy") == {
        "scanned": 2, "migrated": 1, "skipped_existing": 0, "skipped_empty": 1, "failed": 0,
    }
    assert not oss.exists()
    assert (legacy / "bin/example").is_file()
    assert _cli(nas, oss, "--engine", "test-engine")["migrated"] == 1
    target = oss / "tenant/bot/cli/draft/test-engine"
    pointer = target / "cli-bundle.json"
    initial = pointer.read_bytes()
    bundle = json.loads(initial)
    assert bundle["schema_version"] == 1
    assert bundle["cli_codes"] == ["example"]
    archive = target / bundle["archive"]
    assert archive.name == f"cli-bundle.{bundle['sha256']}.tar.gz"
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == bundle["sha256"]
    assert archive.stat().st_size == bundle["size_bytes"]
    with tarfile.open(archive) as tar:
        assert tar.extractfile("bin/example").read() == b"example"
        assert tar.getmember("bin/example").mode & 0o111
        record = json.load(tar.extractfile(str(LEDGER / "example.json")))
        assert record["installPath"] == "/opt/agentclaw/bin/example"

    _binary(legacy, "another")
    assert _cli(nas, oss, "--engine", "test-engine", "--clean-legacy")["skipped_existing"] == 1
    assert pointer.read_bytes() == initial
    assert (legacy / "bin/another").is_file()
    assert _cli(nas, oss, "--engine", "test-engine", "--force")["migrated"] == 1
    assert json.loads(pointer.read_bytes())["cli_codes"] == ["another", "example"]
    assert not archive.exists()


def test_clean_preserves_defaults_and_migrates_npm_aliases(mounts):
    nas, oss, legacy = mounts
    default_binary, default_record = _binary(legacy, "default", installSource="manual")
    protected_binary, protected_record = _binary(legacy, "shared")
    default_ledger = legacy.parent / ".acli/tools/records/default.json"
    default_ledger.parent.mkdir(parents=True)
    default_ledger.write_text(json.dumps({"name": "default", "command": "shared"}))
    state = legacy / "cli/install-state.json"
    state.parent.mkdir()
    state.write_text('{"installed":{"default":{}}}')
    package = legacy / "lib/node_modules/@scope/tool"
    package.mkdir(parents=True)
    (package / "entry.js").write_text("market")
    for name in ("tool", "tool-alias"):
        (legacy / "bin" / name).symlink_to("../lib/node_modules/@scope/tool/entry.js")
    market_record = _ledger(
        legacy, "tool", installMethod="npm_global", installedProduct={"packageName": "@scope/tool"},
    )
    index = market_record.parent.parent / "installed.json"
    default_entry = {"name": "default", "installSource": "manual"}
    index.write_text(json.dumps({"tools": [default_entry, {"name": "tool", "installSource": "market"}]}))

    assert _cli(nas, oss, "--clean-legacy")["migrated"] == 1
    target = oss / "tenant/bot/cli/draft/openclaw"
    bundle = json.loads((target / "cli-bundle.json").read_bytes())
    assert bundle["cli_codes"] == ["tool"]
    with tarfile.open(target / bundle["archive"]) as tar:
        assert tar.getmember("bin/tool-alias").linkname == "../lib/node_modules/@scope/tool/entry.js"
        assert "bin/shared" not in tar.getnames()
        assert "bin/default" not in tar.getnames()
    defaults = (default_binary, default_record, protected_binary, protected_record, default_ledger, state)
    assert all(path.is_file() for path in defaults)
    assert json.loads(index.read_bytes())["tools"] == [default_entry]
    assert not package.exists() and not market_record.exists()
    assert set((legacy / "bin").iterdir()) == {default_binary, protected_binary}


@pytest.mark.parametrize("limit_or_link", ["limit", "link"])
def test_rejects_invalid_archive_without_nas_cleanup(mounts, tmp_path, monkeypatch, capsys, limit_or_link):
    nas, oss, legacy = mounts
    if limit_or_link == "limit":
        _binary(legacy, "example")
        monkeypatch.setattr("engine.community.core.acli.snapshot.MAX_BUNDLE_BYTES", 32)
    else:
        package = legacy / "lib/node_modules/example"
        package.mkdir(parents=True)
        (package / "escape").symlink_to(tmp_path / "outside")
        (package / "entry").write_text("example")
        (legacy / "bin").mkdir()
        (legacy / "bin/example").symlink_to("../lib/node_modules/example/entry")
        _ledger(legacy, "example", installMethod="npm_global", installedProduct={"packageName": "example"})
    assert backfill.main(_argv(nas, oss, "--clean-legacy")) == 1
    result = capsys.readouterr()
    assert json.loads(result.out)["failed"] == 1
    assert ("500 MiB" if limit_or_link == "limit" else "symlink") in json.loads(result.err)["error"]
    assert not list(oss.rglob("cli-bundle.*"))
    assert (legacy / LEDGER / "example.json").is_file()


def test_pointer_commit_failure_leaves_source_and_old_pointer(mounts, monkeypatch, capsys):
    nas, oss, legacy = mounts
    executable, record = _binary(legacy, "example")
    assert _cli(nas, oss)["migrated"] == 1
    target = oss / "tenant/bot/cli/draft/openclaw"
    pointer = target / "cli-bundle.json"
    first = pointer.read_bytes()
    _binary(legacy, "another")
    real_replace = backfill.os.replace

    def reject_pointer(source, destination):
        if destination == pointer:
            raise OSError("pointer commit failed")
        return real_replace(source, destination)

    monkeypatch.setattr(backfill.os, "replace", reject_pointer)
    assert backfill.main(_argv(nas, oss, "--force", "--clean-legacy")) == 1
    assert json.loads(capsys.readouterr().out)["failed"] == 1
    assert pointer.read_bytes() == first
    assert (target / json.loads(first)["archive"]).is_file()
    assert record.is_file() and executable.is_file()


def test_destination_symlink_is_rejected(mounts, tmp_path):
    nas, oss, legacy = mounts
    _binary(legacy, "example")
    outside = tmp_path / "outside"
    outside.mkdir()
    oss.mkdir()
    (oss / "tenant").symlink_to(outside)
    assert _cli(nas, oss, "--clean-legacy", status=1)["failed"] == 1
    assert not list(outside.iterdir())
    assert (legacy / "bin/example").is_file()


@pytest.mark.parametrize("engine", ["openclaw", "claude_code"])
def test_arca_nas_home_maps_to_runtime_bot_data(tmp_path, engine):
    nas, oss = tmp_path / "nas", tmp_path / "oss"
    legacy = nas / f"pre_staff_223492_{engine}_20260401_r5j3w8lv/.agentclaw"
    executable, record = _binary(legacy, "example")

    assert _cli(nas, oss, "--layout", "arca-nas", "--clean-legacy")["migrated"] == 1
    pointer = oss / f"staff_223492/20260401_r5j3w8lv/cli/draft/{engine}/cli-bundle.json"
    assert json.loads(pointer.read_text())["cli_codes"] == ["example"]
    assert not executable.exists() and not record.exists()


def test_unparseable_arca_home_blocks_the_entire_cleanup(tmp_path, capsys):
    nas, oss = tmp_path / "nas", tmp_path / "oss"
    valid = _binary(nas / "pre_staff_223492_openclaw_20260401_r5j3w8lv/.agentclaw", "valid")
    invalid = _binary(nas / "ambiguous_bot/.agentclaw", "invalid")

    assert backfill.main(_argv(nas, oss, "--layout", "arca-nas", "--clean-legacy")) == 1
    result = capsys.readouterr()
    assert json.loads(result.out)["failed"] == 1
    assert "ambiguous_bot" in result.err and "--clean-legacy refused" in result.err
    assert all(path.is_file() for path in (*valid, *invalid))
    assert not oss.exists()


@pytest.mark.parametrize("extension", ["json", "csv"])
def test_explicit_mapping_supports_historical_nas_homes(tmp_path, extension):
    nas, oss = tmp_path / "nas", tmp_path / "oss"
    executable, record = _binary(nas / "old-home/.agentclaw", "example")
    mapping = tmp_path / f"mapping.{extension}"
    mapping.write_text(
        '{"old-home": "staff_223492/old-bot"}' if extension == "json"
        else "nas_rel,oss_rel\nold-home,staff_223492/old-bot\n"
    )
    assert _cli(nas, oss, "--mapping-file", str(mapping), "--clean-legacy")["migrated"] == 1
    assert (oss / "staff_223492/old-bot/cli/draft/openclaw/cli-bundle.json").is_file()
    assert not executable.exists() and not record.exists()


def test_duplicate_arca_destination_leaves_both_nas_homes_intact(tmp_path):
    nas, oss = tmp_path / "nas", tmp_path / "oss"
    pre = _binary(nas / "pre_staff_223492_openclaw_20260401_r5j3w8lv/.agentclaw", "pre")
    prod = _binary(nas / "prod_staff_223492_openclaw_20260401_r5j3w8lv/.agentclaw", "prod")

    result = _cli(nas, oss, "--layout", "arca-nas", "--clean-legacy", status=1)

    assert result["failed"] == 2
    assert all(path.is_file() for path in (*pre, *prod))
    assert not oss.exists()
