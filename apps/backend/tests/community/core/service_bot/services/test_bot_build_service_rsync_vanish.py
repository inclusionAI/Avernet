"""Migration rsync must tolerate vanished source files (NFS live-workspace race).

Reproduces the production error class observed on the step-2.1 migration rsync:
the source tree is the old bot's live NFS workspace, so files the source
itself deletes mid-copy (NFS ``.nfs*`` silly-renames of deleted-but-open
handles) are skipped by rsync, which exits 24 ("partial transfer due to
vanished source files"). The pre-fix behaviour raised ``BotBuildMigrationError``
on any non-zero exit and failed the whole publish build for that benign skip.

Contract verified here:

- The migration call site passes rsync's documented vanished-source exit code
  as a tolerated whitelist; ``_run_local_command`` degrades the skip to a
  WARNING instead of failing the build (``.nfs*`` entries are content the
  source deleted, so the artifact stays consistent).
- The whitelist is opt-in and fail-closed: without it the same exit code
  still hard-fails, and every other non-zero rsync exit — most importantly
  23, rsync's generic "partial transfer due to I/O errors" — keeps failing
  the build at the same call site.
"""

import logging
import subprocess
from unittest.mock import MagicMock

import pytest

from agentclaw.community.core.service_bot.services import bot_build_service as module
from agentclaw.community.core.service_bot.services.bot_build_service import (
    BotBuildMigrationError,
    BotBuildService,
)

_VANISHED = module._RSYNC_VANISHED_SOURCE_EXIT_CODE


def _completed(returncode: int, stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=["sudo", "rsync"], returncode=returncode, stdout="", stderr=stderr
    )


def _bare_service() -> BotBuildService:
    return BotBuildService.__new__(BotBuildService)


def test_run_local_command_tolerates_whitelisted_vanished_exit(monkeypatch, caplog):
    """rsync 24 with the migration whitelist: WARNING + success, no raise."""
    seen: dict[str, subprocess.CompletedProcess] = {}

    def fake_run(cmd, **_kwargs):
        seen["cmd"] = cmd
        return _completed(
            _VANISHED, stderr='file has vanished: "/nas/bot/.openclaw/devices/.nfs0001"'
        )

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    service = _bare_service()

    with caplog.at_level(logging.WARNING, logger=module.logger.name):
        result = service._run_local_command(
            cmd=["sudo", "rsync", "-av"],
            command_name="rsync",
            error_message="rsync migration failed",
            tolerated_returncodes=frozenset({_VANISHED}),
        )

    assert result.returncode == _VANISHED
    assert "tolerated exit code" in caplog.text and "file has vanished" in caplog.text
    assert seen["cmd"][1] == "rsync"


def test_run_local_command_fails_closed_without_whitelist(monkeypatch):
    """Negative counterexample: bare callers keep hard-failing on exit 24."""
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda cmd, **_kwargs: _completed(_VANISHED, stderr="file has vanished"),
    )
    service = _bare_service()

    with pytest.raises(BotBuildMigrationError, match="rsync migration failed"):
        service._run_local_command(
            cmd=["sudo", "rsync", "-av"],
            command_name="rsync",
            error_message="rsync migration failed",
        )


def test_run_local_command_generic_partial_transfer_not_whitelisted(monkeypatch):
    """Negative counterexample: rsync 23 (real I/O errors) still hard-fails."""
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda cmd, **_kwargs: _completed(23, stderr="some files/attrs were not transferred"),
    )
    service = _bare_service()

    with pytest.raises(BotBuildMigrationError, match="rsync migration failed"):
        service._run_local_command(
            cmd=["sudo", "rsync", "-av"],
            command_name="rsync",
            error_message="rsync migration failed",
            tolerated_returncodes=frozenset({_VANISHED}),
        )


def test_run_local_command_timeout_not_whitelisted(monkeypatch):
    """Negative counterexample: timeout is never buyable with the whitelist."""
    def fake_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, timeout=kwargs.get("timeout"))

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    service = _bare_service()

    with pytest.raises(BotBuildMigrationError, match="command timed out"):
        service._run_local_command(
            cmd=["sudo", "rsync", "-av"],
            command_name="rsync",
            error_message="rsync migration failed",
            timeout_seconds=1.0,
            tolerated_returncodes=frozenset({_VANISHED}),
        )


@pytest.fixture
def migration(monkeypatch, tmp_path):
    """``_migrate_bot_instance`` with the real ``_run_local_command`` wired."""
    source = tmp_path / "home/.openclaw"
    source.mkdir(parents=True)
    (source / "config.json").write_text("{}")
    target = tmp_path / "artifacts/3/openclaw"

    service = BotBuildService.__new__(BotBuildService)
    service._sync_extra_include_files = MagicMock()
    monkeypatch.setattr(module, "sync_local_bin_artifact", MagicMock())
    monkeypatch.setattr(module, "sync_agentclaw_artifact", MagicMock())

    def migrate(migrate_rsync: subprocess.CompletedProcess) -> bool:
        calls: list[list[str]] = []

        def fake_run(cmd, **_kwargs):
            calls.append(cmd)
            if cmd[1] == "rsync":
                return migrate_rsync
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        monkeypatch.setattr(module.subprocess, "run", fake_run)

        result = service._migrate_bot_instance(
            device_id="device-vanish-test",
            source_dir=source,
            target_dir=target,
            version_str="3",
            is_nas=True,
            nas_storage_id=source.parent,
            build_plan=None,
            provider=None,
            build_ignore_paths=(),
            include_runtime_artifacts=False,
        )
        assert any(cmd[1] == "rsync" for cmd in calls), "migration rsync not invoked"
        assert target.exists()
        return result

    return migrate


def test_migrate_survives_vanished_source_file(migration):
    """Old-red case: NFS vanish-during-copy no longer fails the whole build."""
    assert migration(
        _completed(
            _VANISHED, stderr='file has vanished: "/nas/bot/.openclaw/devices/.nfs0001"'
        )
    ) is True


def test_migrate_fails_on_real_rsync_error(migration):
    """Negative counterexample through the full migrate path: rc!=24 fails."""
    with pytest.raises(BotBuildMigrationError, match="rsync migration failed"):
        migration(_completed(23, stderr="rsync: read errors mapping the source tree"))
