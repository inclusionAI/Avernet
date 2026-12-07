"""Container commands for packing and transferring CLI bundles.

The command transport carries a fixed Python program and quoted arguments.
The PUT credential travels separately in the command environment.
"""

from __future__ import annotations

import shlex
from typing import Protocol

from agentclaw.community.kernel.device_dto import CommandResult

MAX_BUNDLE_BYTES = 500 * 1024 * 1024
PUT_TTL_SECONDS = 300
BUNDLE_ROOT = "/opt/agentclaw"
BUNDLE_LOCK = "/tmp/agentclaw-cli.lock"


class CliBundleCommandPort(Protocol):
    """Run commands on the same stage runtime without logging env values."""

    def execute_command(
        self,
        bot_uuid: str,
        command: str,
        *,
        affinity: str,
        timeout_seconds: int,
        env: dict[str, str] | None = None,
    ) -> CommandResult: ...


def python_command(script: str, *args: str) -> str:
    return shlex.join(("python3", "-c", script, *args))


PACK_BUNDLE = """
import base64
from collections import deque
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import sys
import tarfile

root, lock, workdir = map(Path, sys.argv[1:4])
max_size = int(sys.argv[4])
pid = os.getpid()
archive = workdir / f"cli-bundle.{pid}.tar.gz"


class UnsafeSource(Exception):
    pass


def add_tree(bundle, directory, prefix, links):
    # Open each entry relative to its already-open parent. A concurrent rename
    # of a parent or replacement with a symlink cannot redirect a file read.
    for name in sorted(os.listdir(directory)):
        path = prefix / name
        snapshot = os.stat(name, dir_fd=directory, follow_symlinks=False)
        info = tarfile.TarInfo(path.as_posix())
        info.mode = stat.S_IMODE(snapshot.st_mode)
        info.uid, info.gid, info.mtime = snapshot.st_uid, snapshot.st_gid, snapshot.st_mtime
        if stat.S_ISDIR(snapshot.st_mode):
            child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=directory)
            try:
                if not os.path.samestat(snapshot, os.fstat(child)):
                    raise UnsafeSource
                info.type = tarfile.DIRTYPE
                bundle.addfile(info)
                add_tree(bundle, child, path, links)
            finally:
                os.close(child)
        elif stat.S_ISREG(snapshot.st_mode):
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                current = os.fstat(stream.fileno())
                if not stat.S_ISREG(current.st_mode) or not os.path.samestat(snapshot, current):
                    raise UnsafeSource
                info.size = current.st_size
                bundle.addfile(info, stream)
        elif stat.S_ISLNK(snapshot.st_mode):
            info.type = tarfile.SYMTYPE
            info.linkname = os.readlink(name, dir_fd=directory)
            link = PurePosixPath(info.linkname)
            if link.is_absolute():
                raise UnsafeSource
            links[path.parts] = link.parts
            bundle.addfile(info)
        else:
            raise UnsafeSource


def check_links(links):
    # Verify the captured link graph rather than re-reading live symlinks.
    for path, target in links.items():
        pending = deque(target)
        resolved = list(path[:-1])
        hops = 0
        while pending:
            component = pending.popleft()
            if component == "..":
                if not resolved:
                    raise UnsafeSource
                resolved.pop()
                continue
            resolved.append(component)
            destination = links.get(tuple(resolved))
            if destination is not None:
                hops += 1
                if hops > 40:
                    raise UnsafeSource
                resolved.pop()
                pending.extendleft(reversed(destination))


def pack_root(root_fd):
    workdir.mkdir(mode=0o700)
    keep_archive = False
    try:
        links = {}
        with archive.open("xb") as output:
            with gzip.GzipFile(fileobj=output, filename="", mtime=0) as compressed:
                with tarfile.open(fileobj=compressed, mode="w|") as bundle:
                    add_tree(bundle, root_fd, PurePosixPath(), links)
                    check_links(links)
        size_bytes = archive.stat().st_size
        if size_bytes > max_size:
            return {"status": "oversized"}

        sha256 = hashlib.sha256()
        md5 = hashlib.md5(usedforsecurity=False)
        with archive.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                sha256.update(block)
                md5.update(block)
        keep_archive = True
        return {
            "status": "packed", "pid": pid, "size_bytes": size_bytes,
            "sha256": sha256.hexdigest(),
            "md5_base64": base64.b64encode(md5.digest()).decode("ascii"),
        }
    except UnsafeSource:
        return {"status": "unsafe_source"}
    finally:
        if not keep_archive:
            shutil.rmtree(workdir)


def pack():
    if root.is_symlink():
        return {"status": "unsafe_source"}
    if not root.is_dir():
        return {"status": "missing_source"}
    root_fd = os.open(root, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        return pack_root(root_fd)
    finally:
        os.close(root_fd)


def open_lock(path):
    # BaaS exec and the CLI runner may use different UIDs. A read-only
    # descriptor can hold flock; O_CREAT on an existing /tmp file cannot.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        return os.open(path, flags)
    except FileNotFoundError:
        try:
            return os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            return os.open(path, flags)


with os.fdopen(open_lock(lock), "rb") as handle:
    if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
        raise ValueError("invalid market CLI lock")
    fcntl.flock(handle, fcntl.LOCK_EX)
    print(json.dumps(pack()))
"""

UPLOAD_BUNDLE = """
import os
from pathlib import Path
import shutil
import subprocess
import sys

workdir = Path(sys.argv[1])
archive = workdir / sys.argv[2]
try:
    result = subprocess.run(
        ["curl", "--disable", "--globoff", "--proto", "=https,http",
         "--max-time", "285", "-fsS", "-X", "PUT", "-T", str(archive),
         "-H", "Content-MD5: " + sys.argv[3], "-H", "Content-Type: application/gzip",
         "-H", "x-oss-forbid-overwrite: true", "--url", os.environ.pop("CLI_BUNDLE_PUT_URL")],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    )
finally:
    shutil.rmtree(workdir)
print("uploaded" if result.returncode == 0 else "upload_failed")
"""

CLEANUP_BUNDLE = """
from pathlib import Path
import shutil
import sys

workdir = Path(sys.argv[1])
if workdir.exists():
    shutil.rmtree(workdir)
"""
