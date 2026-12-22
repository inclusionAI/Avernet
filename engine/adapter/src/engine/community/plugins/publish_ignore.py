"""Fixed-file publish exclusions; no request can select a filesystem destination.

Backend authorizes Bot managers; transport authentication uses the existing
runtime ingress. Engine checks the target identity before changing the file.
"""
from __future__ import annotations

from fnmatch import fnmatchcase
import fcntl
import hashlib
import json
import os
import stat
import tempfile
import time
from pathlib import Path

from engine.community.shared.credentials import get_credentials_service
from engine.community.core.publish_ignore.models import DraftPathsQuery, ExpectedTarget, PublishSymlinkQuery, PublishIgnoreQuery, PublishIgnoreRequest, PublishIgnoreError

HOME = Path("/home/admin")
IGNORE_FILE = Path("/home/admin/.service_bot_publish_ignore")
MAX_BYTES = 1024 * 1024


def normalize_path(value: str) -> str:
    """Match literal source-root paths understood by service_bot_transition.sh."""
    # COSEC: forbid line injection and glob semantics in the installer manifest.
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise PublishIgnoreError(422, "INVALID_IGNORE_PATH")
    while value.startswith("./"):
        value = value[2:]
    value = value.rstrip("/")
    if (not value or value.startswith(("/", "#", "!"))
            or any(char in value for char in "*?[]\\")
            or any(part in ("", ".", "..") for part in value.split("/"))):
        raise PublishIgnoreError(422, "INVALID_IGNORE_PATH")
    return value


def verify_identity(target: ExpectedTarget) -> None:
    """Reload the Bot/entity/stage identity of the selected runtime."""
    service = get_credentials_service()
    service.reload()
    creds = service.get_all()
    # COSEC: require actual bot/entity/stage, with no request/env fallback.
    if (creds.bot_id != target.bot_id or creds.entity_id != target.entity_id
            or creds.stage != target.stage):
        raise PublishIgnoreError(409, "RUNTIME_IDENTITY_MISMATCH")


def _open_regular(path: Path, flags: int) -> int:
    # COSEC: no symlink following; nonblocking open also avoids FIFO hangs.
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise PublishIgnoreError(409, "UNSAFE_IGNORE_FILE")
    return fd


def _read(path: Path) -> bytes:
    try:
        fd = _open_regular(path, os.O_RDONLY)
    except FileNotFoundError:
        return b""
    with os.fdopen(fd, "rb") as stream:
        content = stream.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise PublishIgnoreError(409, "IGNORE_FILE_TOO_LARGE")
    return content


def _replace(path: Path, data: bytes) -> None:
    fd, temp_name = tempfile.mkstemp(prefix=".publish-ignore-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def _consume_request(request: PublishIgnoreRequest) -> None:
    """Deduplicate requests for 300 seconds under the mutation lock."""
    path = IGNORE_FILE.with_name(IGNORE_FILE.name + ".requests")
    try:
        journal = json.loads(_read(path) or b"{}")
        if not isinstance(journal, dict) or any(not isinstance(value, (int, float)) for value in journal.values()):
            raise ValueError("invalid journal")
    except (ValueError, UnicodeError) as exc:
        raise PublishIgnoreError(409, "INVALID_REQUEST_JOURNAL") from exc
    now = time.time()
    journal = {key: expiry for key, expiry in journal.items() if expiry >= now}
    if request.request_id in journal:
        raise PublishIgnoreError(409, "REQUEST_ALREADY_CONSUMED")
    if len(journal) >= 4096:
        raise PublishIgnoreError(409, "REQUEST_JOURNAL_FULL")
    journal[request.request_id] = now + 300
    _replace(path, json.dumps(journal, sort_keys=True).encode())


def change(request: PublishIgnoreRequest) -> dict:
    """Serialize updates, preserve unrelated bytes, atomically install new rules.

    The fixed sibling lock survives replacements. Lock acquisition is bounded;
    successful updates affect the next installation, not an in-progress copy.
    """
    normalized = normalize_path(request.path)
    lock_fd = _open_regular(IGNORE_FILE.with_name(IGNORE_FILE.name + ".lock"), os.O_CREAT | os.O_RDWR)
    try:
        deadline = time.monotonic() + 5
        while True:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise PublishIgnoreError(409, "IGNORE_LOCK_BUSY")
                time.sleep(0.05)
        verify_identity(request.expected_target)
        original = _read(IGNORE_FILE)
        text = original.decode("utf-8")
        # The shell reader splits only LF, not Unicode line separators.
        chunks = text.split("\n")
        lines = [chunk + "\n" for chunk in chunks[:-1]]
        if chunks[-1]:
            lines.append(chunks[-1])
        matches = []
        entries = 0
        for index, line in enumerate(lines):
            rule = line.rstrip("\r\n")
            if rule and not rule.startswith("#"):
                entries += 1
                if normalize_path(rule) == normalized:
                    matches.append(index)
        updated = original
        if request.operation == "add" and not matches:
            updated = original + (b"\n" if original and not original.endswith(b"\n") else b"") + normalized.encode() + b"\n"
            entries += 1
        elif request.operation == "remove" and matches:
            updated = "".join(line for index, line in enumerate(lines) if index not in matches).encode()
            entries -= len(matches)
        if len(updated) > MAX_BYTES:
            raise PublishIgnoreError(409, "IGNORE_FILE_TOO_LARGE")
        # Consume once under the lock; runtime identity was checked after acquisition.
        _consume_request(request)
        if updated != original:
            verify_identity(request.expected_target)
            _replace(IGNORE_FILE, updated)
        return {"changed": updated != original, "entry_count": entries,
                "revision": hashlib.sha256(updated).hexdigest(), "path": normalized}
    finally:
        os.close(lock_fd)


class FilePublishIgnoreService:
    """Production implementation of fixed-file mutations and snapshots."""
    def change(self, request: PublishIgnoreRequest) -> dict:
        return change(request)

    def query(self, request: PublishIgnoreQuery) -> dict:
        # COSEC: validate the actual runtime before accessing its fixed file.
        verify_identity(request.expected_target)
        original = _read(IGNORE_FILE)
        paths = []
        # Match mutation and shell LF-only splitting, including CRLF handling.
        for line in original.decode("utf-8").split("\n"):
            rule = line.rstrip("\r\n")
            if rule and not rule.startswith("#"):
                paths.append(normalize_path(rule))
        return {"paths": paths, "entry_count": len(paths),
                "revision": hashlib.sha256(original).hexdigest()}

    def draft_paths(self, request: DraftPathsQuery) -> dict:
        if request.expected_target.stage != "draft":
            raise PublishIgnoreError(409, "DRAFT_REQUIRED")
        verify_identity(request.expected_target)
        return _draft_paths(request)

    def symlinks(self, request: PublishSymlinkQuery) -> dict:
        ignored = set(self.query(request)["paths"])
        conflicts = set()
        # replace_service_skill_roots validates these before applying ignore
        # rules, even if the frozen version has no corresponding Skill slice.
        required = {"workspace/skills", "workspace/skills-pool"}
        if request.engine == "claude_code":
            required.add("claude/skills")
        main_paths = [*required, *(path for path in request.paths if path not in required)]
        for i_path, path in enumerate(main_paths + request.cli_paths):
            parts = path.split("/")
            # COSEC: only literal descendants of fixed installer roots are allowed.
            if any(part in ("", ".", "..") for part in parts):
                raise PublishIgnoreError(422, "INVALID_ARTIFACT_PATH")
            if i_path >= len(main_paths):
                if not path.startswith(".local/bin/"):
                    raise PublishIgnoreError(422, "INVALID_CLI_PATH")
                root = None
            elif request.engine == "claude_code" and parts[0] == "claude":
                root, parts = ".claude", parts[1:]
            else:
                root = "." + request.engine
            if path not in required and any(
                "/".join(parts[:i]) in ignored for i in range(1, len(parts) + 1)
            ):
                continue
            # Never traverse a link, including a parent swapped during a scan.
            fd = os.open(HOME, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                components = [root, *parts] if root else parts
                for i, part in enumerate(components):
                    try:
                        info = os.stat(part, dir_fd=fd, follow_symlinks=False)
                    except FileNotFoundError:
                        break
                    if stat.S_ISLNK(info.st_mode):
                        if root and i == 0:
                            raise PublishIgnoreError(409, "UNSAFE_INSTALL_ROOT")
                        conflicts.add(path.rsplit("/", len(components) - i - 1)[0])
                        break
                    if i + 1 < len(components):
                        if not stat.S_ISDIR(info.st_mode):
                            break
                        child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                        os.close(fd)
                        fd = child
            finally:
                os.close(fd)
        return {"conflicts": sorted(conflicts)}


def _draft_paths(request: DraftPathsQuery) -> dict:
    """Project relative installer paths without opening file contents or following links."""
    ignored = {normalize_path(path) for path in request.ignored}
    ignored.update({"workspace/config/mcporter.json", "cli"})
    # Current build plans use basename, source-root and segment wildcard exclusions.
    basenames, patterns = set(), []
    for rule in request.excludes:
        if len(rule) > 4096:
            raise PublishIgnoreError(422, "INVALID_EXCLUDE")
        value = rule.strip("/")
        if "/" not in rule.rstrip("/") and "*" not in rule:
            basenames.add((value, rule.endswith("/")))
        else:
            patterns.append((value.split("/"), rule.endswith("/"), rule.startswith("/")))
    paths, cli_paths = [], []
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    deadline = time.monotonic() + 15
    size = 0

    def excluded(relative, directory):
        parts = relative.split("/")
        if (parts[-1], False) in basenames or (directory and (parts[-1], True) in basenames):
            return True
        for pattern, only_dir, anchored in patterns:
            if only_dir and not directory:
                continue
            if len(parts) < len(pattern) or (anchored and len(parts) != len(pattern)):
                continue
            if all(fnmatchcase(part, glob) for part, glob in zip(parts[-len(pattern):], pattern)):
                return True
        return False

    def visit(fd, prefix="", relative="", cli=False):
        nonlocal size
        before = os.fstat(fd)
        with os.scandir(fd) as entries:
            for entry in entries:
                if time.monotonic() > deadline:
                    raise PublishIgnoreError(408, "SCAN_TIMEOUT")
                path, local = prefix + entry.name, relative + entry.name
                if path in ignored:
                    continue
                mode = entry.stat(follow_symlinks=False).st_mode
                directory = stat.S_ISDIR(mode)
                if cli:
                    if stat.S_ISLNK(mode) or local in {"cfuse", "cfuse-claude", "cfuse-codex"}:
                        continue
                elif excluded(local, directory):
                    continue
                size += len(path.encode())
                if len(path) > 4096 or len(paths) + len(cli_paths) >= 50000 or size > 4 * 1024 * 1024:
                    raise PublishIgnoreError(413, "ARTIFACT_TOO_LARGE")
                (cli_paths if cli else paths).append(path)
                if directory and path not in {"workspace/skills", "workspace/skills-pool", "claude/skills"}:
                    child = os.open(entry.name, flags, dir_fd=fd)
                    try:
                        visit(child, path + "/", local + "/", cli)
                    finally:
                        os.close(child)
        after = os.fstat(fd)
        if before.st_ctime_ns != after.st_ctime_ns:
            raise PublishIgnoreError(409, "DRAFT_CHANGED")

    # COSEC: all roots are fixed by the engine type. Open each component without following links.
    home = os.open(HOME, flags)
    try:
        root = os.open("." + request.engine, flags, dir_fd=home)
        try:
            visit(root)
        finally:
            os.close(root)
        if request.engine == "claude_code" and "claude" not in ignored:
            try:
                extra = os.open(".claude", flags, dir_fd=home)
            except FileNotFoundError:
                pass
            else:
                try:
                    visit(extra, "claude/")
                finally:
                    os.close(extra)
        if request.include_runtime_artifacts and not ignored.intersection({".local", ".local/bin"}):
            try:
                local = os.open(".local", flags, dir_fd=home)
                try:
                    binary = os.open("bin", flags, dir_fd=local)
                finally:
                    os.close(local)
            except FileNotFoundError:
                pass
            else:
                try:
                    visit(binary, ".local/bin/", cli=True)
                finally:
                    os.close(binary)
    finally:
        os.close(home)
    return {"paths": paths, "cli_paths": cli_paths}
