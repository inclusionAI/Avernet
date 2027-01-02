"""Tests for the production external Space Skill source adapter."""

import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from agentclaw.community.core.skill_center.skill_package import SkillPathInvalidError
from agentclaw.community.plugin_api.space_skill_source import (
    ExactSkillPackageFetchError,
    GitSnapshotError,
    GitSnapshotInvalidError,
)
from agentclaw.community.plugins.community.space_skill_source import (
    CommunitySpaceSkillSource,
    GIT_SNAPSHOT_TIMEOUT_SECONDS,
)


def _init_bare_repo(
    tmp_path: Path,
    files: dict[str, bytes],
    *,
    allow_filter: bool = True,
    branch: str = "main",
) -> Path:
    bare = tmp_path / f"bare-{branch}-{allow_filter}.git"
    work = tmp_path / f"work-{branch}-{allow_filter}"
    subprocess.run(["git", "init", "--bare", "-b", branch, str(bare)], check=True)
    subprocess.run(
        [
            "git",
            "config",
            "uploadpack.allowFilter",
            "true" if allow_filter else "false",
        ],
        cwd=bare,
        check=True,
    )
    subprocess.run(["git", "init", "-b", branch, str(work)], check=True)
    for rel_path, content in files.items():
        target = work / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    subprocess.run(["git", "add", "."], cwd=work, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-m",
            "seed",
        ],
        cwd=work,
        check=True,
    )
    subprocess.run(["git", "remote", "add", "origin", str(bare)], cwd=work, check=True)
    subprocess.run(["git", "push", "origin", branch], cwd=work, check=True)
    return bare


def test_git_root_selection_preserves_nested_skill_documents(monkeypatch) -> None:
    source = CommunitySpaceSkillSource()
    monkeypatch.setattr(source, "_resolved_addresses", lambda _host: ("8.8.8.8",))
    seen_deadlines: list[float] = []
    checkout_dir: dict[str, Path] = {}

    def fake_run(command, *, cwd, environment, **limits):
        assert set(environment) == {
            "HOME",
            "PATH",
            "GIT_TERMINAL_PROMPT",
            "GIT_CONFIG_NOSYSTEM",
            "GIT_CONFIG_GLOBAL",
            "GIT_ASKPASS",
        }
        seen_deadlines.append(limits["deadline"])
        if "clone" in command:
            assert limits["max_bytes"] > 0
            assert "--depth" in command
            assert "--single-branch" in command
            assert "--filter=blob:none" in command
            assert "--no-checkout" in command
            assert "credential.helper=" in command
            assert "http.followRedirects=false" in command
            assert "http.curloptResolve=example.com:443:8.8.8.8" in command
            checkout = Path(command[-1])
            checkout.mkdir()
            checkout_dir["path"] = checkout
            return ""
        if command[-2:] == ["branch", "--show-current"]:
            return "main\n"
        if command[-2:] == ["rev-parse", "HEAD"]:
            return "a" * 40 + "\n"
        if "ls-tree" in command:
            assert "--literal-pathspecs" in command
            return (
                f"100644 blob {'1' * 40}\tSKILL.md\0"
                f"100644 blob {'2' * 40}\tnested/SKILL.md\0"
                f"100644 blob {'3' * 40}\tnested/reference.txt\0"
            )
        if "checkout" in command:
            assert limits["max_bytes"] > 0
            assert "--literal-pathspecs" in command
            assert "credential.helper=" in command
            assert "http.followRedirects=false" in command
            assert "http.curloptResolve=example.com:443:8.8.8.8" in command
            assert "core.symlinks=false" in command
            assert command[-2:] == ["--", "."]
            checkout = checkout_dir["path"]
            (checkout / "SKILL.md").write_text(
                "---\nname: root-skill\ndescription: root\n---\n"
            )
            nested = checkout / "nested"
            nested.mkdir()
            (nested / "SKILL.md").write_text(
                "---\nname: nested-skill\ndescription: nested\n---\n"
            )
            (nested / "reference.txt").write_text("part of root package")
            return ""
        raise AssertionError(f"unexpected git command: {command}")

    monkeypatch.setattr(source, "_run", fake_run)

    snapshot = source.fetch_git_snapshot(
        git_url="https://example.com/repo.git", branch=None, subdir=None
    )

    assert len(set(seen_deadlines)) == 1
    assert snapshot.source_subdir == ""
    assert [path for path, _content in snapshot.files] == [
        "SKILL.md",
        "nested/SKILL.md",
        "nested/reference.txt",
    ]


def test_git_subdir_partial_clone_skips_unrelated_large_blobs(
    monkeypatch, tmp_path: Path
) -> None:
    bare = _init_bare_repo(
        tmp_path,
        {
            "skills/demo/SKILL.md": b"---\nname: demo\ndescription: tiny skill\n---\n",
            "assets/unrelated.bin": b"x" * (2 * 1024 * 1024),
        },
        allow_filter=True,
    )
    source = CommunitySpaceSkillSource()
    monkeypatch.setattr(
        source,
        "_validated_url",
        lambda _url: (f"file://{bare}", "example.com:443:8.8.8.8"),
    )
    monkeypatch.setattr(
        "agentclaw.community.plugins.community.space_skill_source.MAX_GIT_ACQUISITION_BYTES",
        512 * 1024,
    )

    snapshot = source.fetch_git_snapshot(
        git_url="https://example.com/monorepo.git",
        branch="main",
        subdir="./skills/demo/",
    )

    assert snapshot.resolved_branch == "main"
    assert snapshot.source_subdir == "skills/demo"
    assert snapshot.files == (
        ("SKILL.md", b"---\nname: demo\ndescription: tiny skill\n---\n"),
    )


def test_git_partial_clone_falls_back_when_server_disables_filter(
    monkeypatch, tmp_path: Path
) -> None:
    bare = _init_bare_repo(
        tmp_path,
        {
            "skills/demo/SKILL.md": b"---\nname: demo\ndescription: fallback\n---\n",
            "README.md": b"repo readme\n",
        },
        allow_filter=False,
    )
    source = CommunitySpaceSkillSource()
    monkeypatch.setattr(
        source,
        "_validated_url",
        lambda _url: (f"file://{bare}", "example.com:443:8.8.8.8"),
    )

    snapshot = source.fetch_git_snapshot(
        git_url="https://example.com/repo.git",
        branch="main",
        subdir="skills/demo",
    )

    assert snapshot.source_subdir == "skills/demo"
    assert [path for path, _content in snapshot.files] == ["SKILL.md"]


def test_git_root_partial_clone_checks_out_root_skill_from_bare_repo(
    monkeypatch, tmp_path: Path
) -> None:
    bare = _init_bare_repo(
        tmp_path,
        {
            "SKILL.md": b"---\nname: root-demo\ndescription: root skill\n---\n",
            "nested/SKILL.md": b"---\nname: nested-demo\ndescription: nested\n---\n",
            "nested/reference.txt": b"reference body\n",
        },
        allow_filter=True,
    )
    source = CommunitySpaceSkillSource()
    monkeypatch.setattr(
        source,
        "_validated_url",
        lambda _url: (f"file://{bare}", "example.com:443:8.8.8.8"),
    )

    snapshot = source.fetch_git_snapshot(
        git_url="https://example.com/root-repo.git",
        branch="main",
        subdir=None,
    )

    assert snapshot.resolved_branch == "main"
    assert len(snapshot.commit_sha) == 40
    assert snapshot.source_subdir == ""
    assert snapshot.files == (
        ("SKILL.md", b"---\nname: root-demo\ndescription: root skill\n---\n"),
        ("nested/SKILL.md", b"---\nname: nested-demo\ndescription: nested\n---\n"),
        ("nested/reference.txt", b"reference body\n"),
    )


@pytest.mark.parametrize("unsafe_subdir", ["../escape", "skills/\x00demo"])
def test_git_snapshot_rejects_unsafe_subdir_before_running_git(
    monkeypatch, unsafe_subdir: str
) -> None:
    source = CommunitySpaceSkillSource()
    monkeypatch.setattr(source, "_resolved_addresses", lambda _host: ("8.8.8.8",))
    source._run = lambda *_args, **_kwargs: pytest.fail("git must not run")

    with pytest.raises(SkillPathInvalidError, match="unsafe_file_path"):
        source.fetch_git_snapshot(
            git_url="https://example.com/repo.git",
            branch="main",
            subdir=unsafe_subdir,
        )


@pytest.mark.parametrize("special_mode", ["120000", "160000"])
def test_git_snapshot_rejects_special_entries_before_checkout(
    monkeypatch, special_mode: str
) -> None:
    source = CommunitySpaceSkillSource()
    monkeypatch.setattr(source, "_resolved_addresses", lambda _host: ("8.8.8.8",))

    def fake_run(command, *, cwd, environment, **limits):
        if "clone" in command:
            Path(command[-1]).mkdir()
            return ""
        if command[-2:] == ["branch", "--show-current"]:
            return "main\n"
        if command[-2:] == ["rev-parse", "HEAD"]:
            return "a" * 40 + "\n"
        if "ls-tree" in command:
            return (
                f"100644 blob {'1' * 40}\tskills/demo/SKILL.md\0"
                f"{special_mode} blob {'2' * 40}\tskills/demo/link\0"
            )
        if "checkout" in command:
            pytest.fail("checkout must not run for special tree entries")
        raise AssertionError(f"unexpected git command: {command}")

    monkeypatch.setattr(source, "_run", fake_run)

    with pytest.raises(GitSnapshotInvalidError, match="special file"):
        source.fetch_git_snapshot(
            git_url="https://example.com/repo.git",
            branch="main",
            subdir="skills/demo",
        )


def test_git_snapshot_rejects_too_many_files_before_checkout(monkeypatch) -> None:
    source = CommunitySpaceSkillSource()
    monkeypatch.setattr(source, "_resolved_addresses", lambda _host: ("8.8.8.8",))
    monkeypatch.setattr(
        "agentclaw.community.plugins.community.space_skill_source.MAX_FILES",
        2,
    )

    def fake_run(command, *, cwd, environment, **limits):
        if "clone" in command:
            Path(command[-1]).mkdir()
            return ""
        if command[-2:] == ["branch", "--show-current"]:
            return "main\n"
        if command[-2:] == ["rev-parse", "HEAD"]:
            return "a" * 40 + "\n"
        if "ls-tree" in command:
            return (
                f"100644 blob {'1' * 40}\tSKILL.md\0"
                f"100644 blob {'2' * 40}\ta.txt\0"
                f"100644 blob {'3' * 40}\tb.txt\0"
            )
        if "checkout" in command:
            pytest.fail("checkout must not run when file count exceeds MAX_FILES")
        raise AssertionError(f"unexpected git command: {command}")

    monkeypatch.setattr(source, "_run", fake_run)

    with pytest.raises(GitSnapshotInvalidError, match="package limits"):
        source.fetch_git_snapshot(
            git_url="https://example.com/repo.git", branch="main", subdir=None
        )


def test_git_snapshot_prefers_ipv4_when_dual_stack_addresses_are_public(
    monkeypatch,
) -> None:
    source = CommunitySpaceSkillSource()
    monkeypatch.setattr(
        source,
        "_resolved_addresses",
        lambda _host: ("2606:4700::1", "47.236.23.57"),
    )

    normalized, curl_resolve = source._validated_url("https://example.com/repo.git")

    assert normalized == "https://example.com/repo.git"
    assert curl_resolve == "example.com:443:47.236.23.57"


def test_git_snapshot_timeout_budget_fits_within_client_timeout() -> None:
    assert 0 < GIT_SNAPSHOT_TIMEOUT_SECONDS < 60.0


def test_git_run_rejects_already_expired_shared_deadline(monkeypatch) -> None:
    source = CommunitySpaceSkillSource()
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda *_args, **_kwargs: pytest.fail("subprocess must not start after deadline"),
    )

    with pytest.raises(GitSnapshotError, match="timed out"):
        source._run(
            ["git", "rev-parse", "HEAD"],
            cwd=None,
            environment={},
            deadline=time.monotonic() - 1.0,
        )


def test_git_run_rejects_non_utf8_subprocess_output_without_killing_exited_pid(
    monkeypatch,
) -> None:
    source = CommunitySpaceSkillSource()
    killed: list[tuple[int, int]] = []
    real_killpg = os.killpg

    def spy_killpg(pgid: int, sig: int) -> None:
        killed.append((pgid, sig))
        real_killpg(pgid, sig)

    monkeypatch.setattr("os.killpg", spy_killpg)

    with pytest.raises(GitSnapshotInvalidError, match="unsupported path encoding"):
        source._run(
            [
                sys.executable,
                "-c",
                "import sys; sys.stdout.buffer.write(b'\\xff\\xfe')",
            ],
            cwd=None,
            environment={},
        )

    assert killed == []


def test_git_run_kills_and_reaps_subprocess_on_mid_run_timeout(monkeypatch) -> None:
    source = CommunitySpaceSkillSource()
    spawned: list[subprocess.Popen[bytes]] = []
    real_popen = subprocess.Popen

    def tracking_popen(*args, **kwargs):
        proc = real_popen(*args, **kwargs)
        spawned.append(proc)
        return proc

    monkeypatch.setattr(subprocess, "Popen", tracking_popen)

    with pytest.raises(GitSnapshotError, match="timed out"):
        source._run(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=None,
            environment={},
            deadline=time.monotonic() + 0.15,
        )

    assert len(spawned) == 1
    proc = spawned[0]
    assert proc.poll() is not None
    assert proc.returncode == -signal.SIGKILL
    assert proc.stdout is not None and proc.stdout.closed


def test_git_run_finally_cleans_up_live_subprocess_on_unexpected_error(
    monkeypatch, tmp_path: Path
) -> None:
    source = CommunitySpaceSkillSource()
    spawned: list[subprocess.Popen[bytes]] = []
    real_popen = subprocess.Popen

    def tracking_popen(*args, **kwargs):
        proc = real_popen(*args, **kwargs)
        spawned.append(proc)
        return proc

    monkeypatch.setattr(subprocess, "Popen", tracking_popen)
    monkeypatch.setattr(
        CommunitySpaceSkillSource,
        "_tree_size",
        staticmethod(lambda _root: (_ for _ in ()).throw(RuntimeError("boom"))),
    )

    with pytest.raises(RuntimeError, match="boom"):
        source._run(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=None,
            environment={},
            resource_root=tmp_path,
            max_bytes=1024,
        )

    assert len(spawned) == 1
    proc = spawned[0]
    assert proc.poll() is not None
    assert proc.returncode == -signal.SIGKILL
    assert proc.stdout is not None and proc.stdout.closed


def test_tree_size_ignores_transient_disappearing_files_and_directories(
    monkeypatch, tmp_path: Path
) -> None:
    stable_dir = tmp_path / "stable"
    stable_dir.mkdir()
    (stable_dir / "stable.bin").write_bytes(b"abcd")
    vanishing_dir = tmp_path / "incoming-tmp"
    vanishing_dir.mkdir()
    (vanishing_dir / "pack.tmp").write_bytes(b"123456")

    class _VanishedFileEntry:
        path = str(tmp_path / "tmp_pack_gone")

        @staticmethod
        def is_dir(*, follow_symlinks=False):
            return False

        @staticmethod
        def is_file(*, follow_symlinks=False):
            return True

        @staticmethod
        def stat(*, follow_symlinks=False):
            raise FileNotFoundError("vanished during stat")

    real_scandir = os.scandir

    class _ScandirWithVanishingEntries:
        def __init__(self, target: Path):
            self._target = Path(target)
            self._ctx = real_scandir(target)

        def __enter__(self):
            entries = list(self._ctx.__enter__())
            if self._target == tmp_path:
                entries.append(_VanishedFileEntry())
            return entries

        def __exit__(self, *args):
            return self._ctx.__exit__(*args)

    def flaky_scandir(target):
        if Path(target) == vanishing_dir:
            raise FileNotFoundError("directory removed concurrently")
        return _ScandirWithVanishingEntries(target)

    monkeypatch.setattr(os, "scandir", flaky_scandir)

    assert CommunitySpaceSkillSource._tree_size(tmp_path) == 4


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "fc00::1"],
)
def test_git_snapshot_rejects_every_non_public_resolved_address(
    monkeypatch, address: str
) -> None:
    source = CommunitySpaceSkillSource()
    monkeypatch.setattr(source, "_resolved_addresses", lambda _host: (address,))
    source._run = lambda *_args, **_kwargs: pytest.fail("git must not run")

    with pytest.raises(GitSnapshotInvalidError):
        source.fetch_git_snapshot(
            git_url="https://git.example/repo.git", branch=None, subdir=None
        )


def test_git_clone_watchdog_kills_acquisition_that_exceeds_disk_budget(
    monkeypatch, tmp_path: Path
) -> None:
    source = CommunitySpaceSkillSource()
    (tmp_path / "oversized.pack").write_bytes(b"xx")

    class RunningClone:
        pid = 123
        returncode = None
        stdin = None
        stdout = None
        stderr = None
        waited = False

        @classmethod
        def poll(cls):
            return cls.returncode

        @classmethod
        def wait(cls):
            cls.waited = True
            cls.returncode = -signal.SIGKILL
            return cls.returncode

        @staticmethod
        def communicate(timeout=None):
            if timeout is not None:
                raise subprocess.TimeoutExpired(["git", "clone"], timeout)
            return b"", b""

    monkeypatch.setattr(subprocess, "Popen", lambda *_args, **_kwargs: RunningClone())
    killed = []
    monkeypatch.setattr("os.killpg", lambda pid, sig: killed.append((pid, sig)))

    with pytest.raises(GitSnapshotInvalidError, match="acquisition limit"):
        source._run(
            ["git", "clone"],
            cwd=None,
            environment={},
            resource_root=tmp_path,
            max_bytes=1,
        )

    assert killed == [(123, signal.SIGKILL)]
    assert RunningClone.waited is True


def test_exact_package_download_stops_before_buffering_oversized_response(
    monkeypatch,
) -> None:
    source = CommunitySpaceSkillSource()
    exited = []

    class StreamingResponse:
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            exited.append(True)

        @staticmethod
        def raise_for_status():
            return None

        @staticmethod
        def iter_content(*, chunk_size):
            assert chunk_size > 0
            yield b"aa"
            yield b"bb"

    def fake_get(url, *, timeout, stream):
        assert url == "https://download.example/exact.zip"
        assert timeout == 60
        assert stream is True
        return StreamingResponse()

    monkeypatch.setattr(
        "agentclaw.community.plugins.community.space_skill_source.MAX_COMPRESSED_BYTES",
        3,
    )
    monkeypatch.setattr(
        "agentclaw.community.plugins.community.space_skill_source.requests.get",
        fake_get,
    )

    with pytest.raises(ExactSkillPackageFetchError, match="too large"):
        source.fetch_exact_package(
            url="https://download.example/exact.zip", expected_sha256="a" * 64
        )

    assert exited == [True]
