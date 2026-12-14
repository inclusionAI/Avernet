"""Test OSS upload retry behaviour in _sync_upload_skills_repo_to_oss."""
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from agentclaw.community.core.skill_center.services.git_sync import GitSyncService
from agentclaw.community.core.skill_center.services import git_sync_storage


def test_oss_upload_retries_on_transient_failure(tmp_path, monkeypatch):
    """put_file returning False (transient OSS error) triggers retry with backoff."""
    monkeypatch.setenv("HOME", str(tmp_path))

    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "SKILL.md").write_text("test")

    service = GitSyncService.__new__(GitSyncService)
    service.config = SimpleNamespace(
        oss_archive_path="aidesktop/aidesktop_test/bolt_shared/aiworkbench.tar.gz",
    )
    service._oss_storage = MagicMock()
    # Fail twice, succeed on third attempt
    service._oss_storage.put_file.side_effect = [False, False, True]

    sleeps: list[float] = []
    with patch.object(time, "sleep", side_effect=sleeps.append):
        service._sync_upload_skills_repo_to_oss(source_dir)

    assert service._oss_storage.put_file.call_count == 3
    # Backoff: 2^1=2, 2^2=4 seconds
    assert sleeps == pytest.approx([2.0, 4.0], abs=0.01)


def test_oss_upload_raises_after_all_retries_exhausted(tmp_path, monkeypatch):
    """After _OSS_PUT_MAX_RETRIES+1 failures, RuntimeError is raised."""
    monkeypatch.setenv("HOME", str(tmp_path))

    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "SKILL.md").write_text("test")

    service = GitSyncService.__new__(GitSyncService)
    service.config = SimpleNamespace(
        oss_archive_path="aidesktop/aidesktop_test/bolt_shared/aiworkbench.tar.gz",
    )
    service._oss_storage = MagicMock()
    total_attempts = 1 + git_sync_storage._OSS_PUT_MAX_RETRIES
    service._oss_storage.put_file.return_value = False

    sleeps: list[float] = []
    with patch.object(time, "sleep", side_effect=sleeps.append):
        with pytest.raises(RuntimeError, match="OSS upload failed after"):
            service._sync_upload_skills_repo_to_oss(source_dir)

    assert service._oss_storage.put_file.call_count == total_attempts
    # Backoff: 2, 4, 8
    assert sleeps == pytest.approx([2.0, 4.0, 8.0], abs=0.01)


def test_oss_upload_succeeds_first_attempt_no_sleep(tmp_path, monkeypatch):
    """Happy path: put_file returns True immediately, no retry/sleep."""
    monkeypatch.setenv("HOME", str(tmp_path))

    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "SKILL.md").write_text("test")

    service = GitSyncService.__new__(GitSyncService)
    service.config = SimpleNamespace(
        oss_archive_path="aidesktop/aidesktop_test/bolt_shared/aiworkbench.tar.gz",
    )
    service._oss_storage = MagicMock()
    service._oss_storage.put_file.return_value = True

    sleeps: list[float] = []
    with patch.object(time, "sleep", side_effect=sleeps.append):
        service._sync_upload_skills_repo_to_oss(source_dir)

    assert service._oss_storage.put_file.call_count == 1
    assert sleeps == []


def test_retry_constants_present():
    """Retry constants are defined with expected values."""
    assert git_sync_storage._OSS_PUT_MAX_RETRIES == 3
    assert git_sync_storage._OSS_PUT_BACKOFF_BASE == 2.0
