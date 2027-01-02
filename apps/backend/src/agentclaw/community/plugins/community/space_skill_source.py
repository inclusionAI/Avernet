"""Production adapter for immutable external Space Skill source bytes."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import selectors
import signal
import socket
import subprocess
import time
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import requests

from agentclaw.community.core.skill_center.git_snapshot import (
    normalize_skill_source_subdir,
    select_skill_source_subdir,
)
from agentclaw.community.core.skill_center.skill_package import (
    MAX_COMPRESSED_BYTES,
    MAX_EXPANDED_BYTES,
    MAX_FILE_BYTES,
    MAX_FILES,
)
from agentclaw.community.plugin_api.impl_registry import Mode, plugin_impl
from agentclaw.community.plugin_api.space_skill_source import (
    ExactSkillPackageFetchError,
    GitSkillSnapshot,
    GitSnapshotError,
    GitSnapshotInvalidError,
    SpaceSkillSourcePlugin,
)


MAX_GIT_ACQUISITION_BYTES = 2 * MAX_EXPANDED_BYTES + MAX_COMPRESSED_BYTES
MAX_LS_TREE_OUTPUT_BYTES = MAX_EXPANDED_BYTES
MAX_GIT_COMMAND_STDOUT_BYTES = 1024 * 1024
GIT_SNAPSHOT_TIMEOUT_SECONDS = 45.0
_STDOUT_READ_CHUNK_BYTES = 64 * 1024
_WATCHDOG_POLL_INTERVAL_SECONDS = 0.1
_KILL_WAIT_TIMEOUT_SECONDS = 5.0
_REGULAR_GIT_FILE_MODES = frozenset({"100644", "100755"})


@plugin_impl(mode=Mode.PROD, rationale="credential-free Git and exact HTTPS reads")
class CommunitySpaceSkillSource(SpaceSkillSourcePlugin):
    """Clone without ambient credentials and freeze one selected Skill tree."""

    def fetch_git_snapshot(
        self, *, git_url: str, branch: str | None, subdir: str | None
    ) -> GitSkillSnapshot:
        url, curl_resolve = self._validated_url(git_url)
        branch = self._validated_branch(branch)
        requested_subdir = (
            normalize_skill_source_subdir(subdir) if subdir is not None else None
        )
        deadline = time.monotonic() + GIT_SNAPSHOT_TIMEOUT_SECONDS
        with TemporaryDirectory(prefix="space-skill-git-") as temp:
            checkout = Path(temp) / "repo"
            environment = {
                "HOME": temp,
                "PATH": os.defpath,
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_ASKPASS": "",
            }
            network_args = [
                "-c",
                "credential.helper=",
                "-c",
                "http.followRedirects=false",
                "-c",
                f"http.curloptResolve={curl_resolve}",
            ]
            # Fetch only commit/tree metadata first so importing a Skill subdir
            # from a large monorepo never downloads unrelated blobs.
            command = [
                "git",
                *network_args,
                "clone",
                "--depth",
                "1",
                "--single-branch",
                "--filter=blob:none",
                "--no-checkout",
            ]
            if branch is not None:
                command.extend(("--branch", branch))
            command.extend(("--", url, str(checkout)))
            self._run(
                command,
                cwd=None,
                environment=environment,
                resource_root=checkout,
                max_bytes=MAX_GIT_ACQUISITION_BYTES,
                deadline=deadline,
            )
            resolved_branch = self._run(
                ["git", "branch", "--show-current"],
                cwd=checkout,
                environment=environment,
                deadline=deadline,
            ).strip()
            if not resolved_branch:
                resolved_branch = branch or "HEAD"
            commit_sha = self._run(
                ["git", "rev-parse", "HEAD"],
                cwd=checkout,
                environment=environment,
                deadline=deadline,
            ).strip()
            ls_tree_command = [
                "git",
                "--literal-pathspecs",
                "ls-tree",
                "-r",
                "-z",
                "HEAD",
            ]
            if requested_subdir:
                ls_tree_command.extend(("--", requested_subdir))
            entries = self._parse_ls_tree(
                self._run(
                    ls_tree_command,
                    cwd=checkout,
                    environment=environment,
                    max_stdout_bytes=MAX_LS_TREE_OUTPUT_BYTES,
                    deadline=deadline,
                )
            )
            manifests = tuple(
                path
                for _mode, path in entries
                if (path == "SKILL.md" or path.endswith("/SKILL.md"))
                and ".git" not in PurePosixPath(path).parts
            )
            selected = select_skill_source_subdir(manifests, requested_subdir=subdir)
            self._validate_selected_tree_entries(entries, selected=selected)
            self._run(
                [
                    "git",
                    "--literal-pathspecs",
                    *network_args,
                    "-c",
                    "core.symlinks=false",
                    "checkout",
                    "HEAD",
                    "--",
                    selected or ".",
                ],
                cwd=checkout,
                environment=environment,
                resource_root=checkout,
                max_bytes=MAX_GIT_ACQUISITION_BYTES,
                deadline=deadline,
            )
            root = checkout / selected if selected else checkout
            return GitSkillSnapshot(
                repo_url=url,
                resolved_branch=resolved_branch,
                commit_sha=commit_sha,
                source_subdir=selected,
                files=self._read_tree(root),
            )

    def fetch_exact_package(self, *, url: str, expected_sha256: str) -> bytes:
        try:
            with requests.get(url, timeout=60, stream=True) as response:
                response.raise_for_status()
                declared = response.headers.get("Content-Length")
                if declared is not None:
                    try:
                        if int(declared) > MAX_COMPRESSED_BYTES:
                            raise ExactSkillPackageFetchError(
                                "exact Skill package is too large"
                            )
                    except ValueError:
                        pass
                content = bytearray()
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    if len(content) + len(chunk) > MAX_COMPRESSED_BYTES:
                        raise ExactSkillPackageFetchError(
                            "exact Skill package is too large"
                        )
                    content.extend(chunk)
        except requests.RequestException as exc:
            raise ExactSkillPackageFetchError(
                "exact Skill package download failed"
            ) from exc
        package = bytes(content)
        if hashlib.sha256(package).hexdigest().lower() != expected_sha256.lower():
            raise ExactSkillPackageFetchError("exact Skill package checksum mismatch")
        return package

    def _validated_url(self, value: str) -> tuple[str, str]:
        if not isinstance(value, str) or any(
            ord(character) < 32 or ord(character) == 127 for character in value
        ):
            raise GitSnapshotInvalidError("Git URL must be a credential-free HTTPS URL")
        normalized = value.strip()
        if not normalized or any(character.isspace() for character in normalized):
            raise GitSnapshotInvalidError("Git URL must be a credential-free HTTPS URL")
        parsed = urlsplit(normalized)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.hostname.lower() in {"localhost", "localhost.localdomain"}
        ):
            raise GitSnapshotInvalidError("Git URL must be a credential-free HTTPS URL")
        try:
            port = parsed.port or 443
        except ValueError as exc:
            raise GitSnapshotInvalidError("Git URL port is invalid") from exc
        addresses = self._resolved_addresses(parsed.hostname)
        if not addresses or any(
            not ipaddress.ip_address(address).is_global for address in addresses
        ):
            raise GitSnapshotInvalidError("Git URL must resolve only to public hosts")
        pinned = min(
            addresses,
            key=lambda address: (ipaddress.ip_address(address).version != 4, address),
        )
        if ipaddress.ip_address(pinned).version == 6:
            pinned = f"[{pinned}]"
        return normalized, f"{parsed.hostname}:{port}:{pinned}"

    @staticmethod
    def _parse_ls_tree(output: str) -> tuple[tuple[str, str], ...]:
        entries: list[tuple[str, str]] = []
        for record in output.split("\0"):
            if not record:
                continue
            header, sep, path = record.partition("\t")
            if not sep or not path:
                raise GitSnapshotError("Git tree listing is malformed")
            mode = header.split(" ", 1)[0]
            entries.append((mode, path))
        return tuple(entries)

    @staticmethod
    def _validate_selected_tree_entries(
        entries: tuple[tuple[str, str], ...], *, selected: str
    ) -> None:
        if selected:
            prefix = f"{selected}/"
            selected_entries = [
                (mode, path)
                for mode, path in entries
                if path == selected or path.startswith(prefix)
            ]
        else:
            selected_entries = list(entries)
        if len(selected_entries) > MAX_FILES:
            raise GitSnapshotInvalidError("Git Skill tree exceeds package limits")
        for mode, _path in selected_entries:
            if mode not in _REGULAR_GIT_FILE_MODES:
                raise GitSnapshotInvalidError("Git Skill tree contains a special file")

    @staticmethod
    def _resolved_addresses(hostname: str) -> tuple[str, ...]:
        try:
            resolved = socket.getaddrinfo(
                hostname,
                443,
                type=socket.SOCK_STREAM,
            )
        except socket.gaierror as exc:
            raise GitSnapshotInvalidError("Git URL host cannot be resolved") from exc
        return tuple(sorted({entry[4][0] for entry in resolved}))

    @staticmethod
    def _validated_branch(value: str | None) -> str | None:
        if value is None:
            return None
        branch = value.strip()
        if (
            not branch
            or len(branch) > 512
            or branch.startswith("-")
            or ".." in branch
            or any(character.isspace() or ord(character) < 32 for character in branch)
        ):
            raise GitSnapshotInvalidError("Git branch is invalid")
        return branch

    @staticmethod
    def _run(
        command: list[str],
        *,
        cwd: Path | None,
        environment: dict[str, str],
        resource_root: Path | None = None,
        max_bytes: int | None = None,
        max_stdout_bytes: int | None = MAX_GIT_COMMAND_STDOUT_BYTES,
        deadline: float | None = None,
    ) -> str:
        effective_deadline = (
            deadline
            if deadline is not None
            else time.monotonic() + GIT_SNAPSHOT_TIMEOUT_SECONDS
        )
        if effective_deadline - time.monotonic() <= 0:
            raise GitSnapshotError("Git snapshot command timed out")
        try:
            process = subprocess.Popen(
                command,
                cwd=cwd,
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            raise GitSnapshotError("Git snapshot command failed") from exc
        output = bytearray()
        completed = False
        stdout_stream = process.stdout
        if stdout_stream is None:
            CommunitySpaceSkillSource._kill(process)
            raise GitSnapshotError("Git snapshot command failed")
        try:
            stdout_fd = stdout_stream.fileno()
            os.set_blocking(stdout_fd, False)
            next_disk_check = time.monotonic() + _WATCHDOG_POLL_INTERVAL_SECONDS
            with selectors.DefaultSelector() as selector:
                selector.register(stdout_fd, selectors.EVENT_READ)
                while True:
                    now = time.monotonic()
                    remaining = effective_deadline - now
                    if remaining <= 0:
                        raise GitSnapshotError("Git snapshot command timed out")
                    events = selector.select(
                        timeout=min(_WATCHDOG_POLL_INTERVAL_SECONDS, remaining)
                    )
                    if events:
                        if max_stdout_bytes is not None:
                            read_size = min(
                                _STDOUT_READ_CHUNK_BYTES,
                                max(1, (max_stdout_bytes - len(output)) + 1),
                            )
                        else:
                            read_size = _STDOUT_READ_CHUNK_BYTES
                        try:
                            chunk = os.read(stdout_fd, read_size)
                        except BlockingIOError:
                            chunk = None
                        except OSError as exc:
                            raise GitSnapshotError(
                                "Git snapshot command failed"
                            ) from exc
                        if chunk == b"":
                            break
                        if chunk:
                            output.extend(chunk)
                            if (
                                max_stdout_bytes is not None
                                and len(output) > max_stdout_bytes
                            ):
                                raise GitSnapshotInvalidError(
                                    "Git repository exceeds acquisition limit"
                                )
                    now = time.monotonic()
                    if (
                        resource_root is not None
                        and max_bytes is not None
                        and (not events or now >= next_disk_check)
                    ):
                        next_disk_check = now + _WATCHDOG_POLL_INTERVAL_SECONDS
                        if (
                            CommunitySpaceSkillSource._tree_size(resource_root)
                            > max_bytes
                        ):
                            raise GitSnapshotInvalidError(
                                "Git repository exceeds acquisition limit"
                            )
            try:
                stdout_stream.close()
            except OSError:
                pass
            while True:
                remaining = effective_deadline - time.monotonic()
                if remaining <= 0:
                    raise GitSnapshotError("Git snapshot command timed out")
                try:
                    process.wait(
                        timeout=min(_WATCHDOG_POLL_INTERVAL_SECONDS, remaining)
                    )
                    completed = True
                    break
                except subprocess.TimeoutExpired:
                    if (
                        resource_root is not None
                        and max_bytes is not None
                        and CommunitySpaceSkillSource._tree_size(resource_root)
                        > max_bytes
                    ):
                        raise GitSnapshotInvalidError(
                            "Git repository exceeds acquisition limit"
                        )
        finally:
            if not completed:
                CommunitySpaceSkillSource._kill(process)
        if (
            resource_root is not None
            and max_bytes is not None
            and CommunitySpaceSkillSource._tree_size(resource_root) > max_bytes
        ):
            raise GitSnapshotInvalidError("Git repository exceeds acquisition limit")
        if process.returncode != 0:
            raise GitSnapshotError("Git snapshot command failed")
        try:
            return bytes(output).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GitSnapshotInvalidError(
                "Git repository contains unsupported path encoding"
            ) from exc

    @staticmethod
    def _tree_size(root: Path) -> int:
        total = 0
        pending = [root]
        try:
            while pending:
                current = pending.pop()
                try:
                    with os.scandir(current) as entries:
                        for entry in entries:
                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    pending.append(Path(entry.path))
                                elif entry.is_file(follow_symlinks=False):
                                    total += entry.stat(follow_symlinks=False).st_size
                            except FileNotFoundError:
                                # Git transiently removes or renames files/dirs during clone/checkout.
                                continue
                except FileNotFoundError:
                    continue
        except OSError as exc:
            raise GitSnapshotError("Git acquisition size cannot be measured") from exc
        return total

    @staticmethod
    def _kill(process: subprocess.Popen[bytes]) -> None:
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError:
                try:
                    process.kill()
                except (ProcessLookupError, OSError):
                    pass
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is None:
                continue
            try:
                stream.close()
            except OSError:
                pass
        try:
            process.wait(timeout=_KILL_WAIT_TIMEOUT_SECONDS)
        except (subprocess.TimeoutExpired, OSError):
            pass

    @staticmethod
    def _read_tree(root: Path) -> tuple[tuple[str, bytes], ...]:
        entries: list[tuple[str, bytes]] = []
        total = 0
        for path in sorted(root.rglob("*"), key=lambda item: item.as_posix().encode()):
            relative = path.relative_to(root)
            if ".git" in relative.parts:
                continue
            if path.is_dir():
                continue
            if path.is_symlink() or not path.is_file():
                raise GitSnapshotInvalidError("Git Skill tree contains a special file")
            size = path.stat().st_size
            total += size
            if size > MAX_FILE_BYTES or total > MAX_EXPANDED_BYTES:
                raise GitSnapshotInvalidError("Git Skill tree exceeds package limits")
            entries.append((relative.as_posix(), path.read_bytes()))
            if len(entries) > MAX_FILES:
                raise GitSnapshotInvalidError("Git Skill tree exceeds package limits")
        return tuple(entries)
