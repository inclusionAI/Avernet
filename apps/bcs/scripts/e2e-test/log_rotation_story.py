#!/usr/bin/env python3
"""Stale active logs roll to their content-day archive at writer creation.

This story boots an isolated production BCS process, strands warning content
with a two-day-old mtime (the crash-loop shape seen on sparse log outputs),
and boots a second instance beside an already-existing archive for the same
day. The second boot must roll the stale file to a collision-free uuid
archive, recreate the active file, and leave current-period files unrolled.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from local_principal_env import isolated_principal_env  # noqa: E402

STALE_DAYS = 2
STALE_MARKER = b"stranded stale-day warning content\n"


def request(base_url: str, timeout: float = 2.0) -> None:
    with urllib.request.urlopen(f"{base_url}/health", timeout=timeout) as response:
        assert response.status == 200, f"health returned {response.status}"


def wait_healthy(base_url: str, process: subprocess.Popen, log_path: Path) -> None:
    for _ in range(150):
        if process.poll() is not None:
            raise RuntimeError("BCS exited during log rotation story startup\n" + log_tail(log_path))
        try:
            request(base_url)
            return
        except (OSError, urllib.error.URLError, AssertionError):
            time.sleep(0.2)
    raise RuntimeError("BCS startup timed out\n" + log_tail(log_path))


def log_tail(log_path: Path) -> str:
    return log_path.read_text(errors="replace")[-4000:] if log_path.exists() else ""


def stop(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        raise RuntimeError(f"BCS exited early with status {process.returncode}")
    process.send_signal(signal.SIGTERM)
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        raise RuntimeError("BCS did not exit gracefully; coverage may be incomplete")


def spawn(binary: str, config_path: Path, root: Path, env: dict, log_file) -> subprocess.Popen:
    # Retain LLVM_PROFILE_FILE so both real processes contribute to the
    # Singlebox E2E profile pool. Do not execute any Rust unit-test binary.
    return subprocess.Popen([binary, "-c", str(config_path)], cwd=root,
                            env=env, stdout=log_file, stderr=log_file)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True)
    args = parser.parse_args()
    binary = str(Path(args.binary).resolve())
    with tempfile.TemporaryDirectory(prefix="bcs-log-rotation-") as directory:
        root = Path(directory)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        base_url = f"http://127.0.0.1:{port}"
        config_file = Path(__file__).resolve().parents[2] / "configs/bcs-config-local.toml"
        config = tomllib.loads(config_file.read_text())
        config.update({"bind": "127.0.0.1", "port": port, "bcs_endpoint": base_url,
                       "strict_container_validation": False,
                       "auth": {"chain": ["local"], "allow_mock_headers": True},
                       "database": {"type": "sqlite", "sqlite": {"path": str(root / "bcs.db")}},
                       "llm": {"type": "none"}, "bcsfuse": {"enabled": False}})
        config["manifest"]["bundles"] = []
        config["secret"] = {"provider": "env", "providers": {"env": {"prefix": "BCS_SECRET_"}}}
        config["bots_base_dir"] = str(root / "bots")
        config["session_files"]["backend"] = {"data_dir": str(root / "files")}
        config["collaboration"]["templates"]["base_dir"] = str(root / "templates")
        config_path = root / "bcs-config-local.json"
        (root / "catalog-labels.toml").write_bytes((Path(__file__).resolve().parents[2] / "configs/catalog-labels.toml").read_bytes())
        config_path.write_text(json.dumps(config))
        principal_key = uuid.uuid4().hex
        env = dict(os.environ, SERVER_ENV="local",
                   BCS_SECRET_BCN_GROUP_SESSION_WS_JWT=uuid.uuid4().hex)
        env = isolated_principal_env(env, key=principal_key)
        log_path = root / "server.log"

        with log_path.open("w") as log:
            process = spawn(binary, config_path, root, env, log)
            try:
                wait_healthy(base_url, process, log_path)
                stop(process)
            except BaseException:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                raise

        log_dir = root / "logs"
        warning_path = log_dir / "bcs-warning.log"
        warm_path = log_dir / "common-error.log"
        assert warning_path.is_file(), \
            f"bcs-warning.log was not created at boot; files={sorted(p.name for p in log_dir.glob('*'))}"
        assert warm_path.is_file(), "common-error.log was not created at boot"

        # Simulate the crash-loop shape: warning content stranded from several
        # days ago plus an archive that an earlier incarnation already wrote.
        warning_path.write_bytes(warning_path.read_bytes() + STALE_MARKER)
        stale = datetime.now() - timedelta(days=STALE_DAYS)
        stale_epoch = time.mktime(stale.timetuple())
        os.utime(warning_path, (stale_epoch, stale_epoch))
        stale_key = stale.strftime("%Y-%m-%d")
        collision_path = log_dir / f"bcs-warning.log.{stale_key}"
        collision_content = "existing archive from the earlier incarnation\n"
        collision_path.write_text(collision_content)

        with log_path.open("w") as log:
            process = spawn(binary, config_path, root, env, log)
            try:
                wait_healthy(base_url, process, log_path)
                # The warmed file must still exist and must not have been rolled.
                assert warm_path.is_file(), "current-period file disappeared at boot"
                assert not list(log_dir.glob("common-error.log.*")), "current-period file was rolled"
                # Active warning file is recreated for the current period.
                assert warning_path.is_file(), "recreated active warning log is missing"
                assert warning_path.read_bytes() == b"", \
                    "recreated active warning log is not empty for the current period"
                # The stale file moved to a collision-free uuid archive and its
                # stranded content survived; the pre-existing archive is intact.
                rolled = sorted(log_dir.glob(f"bcs-warning.log.{stale_key}.*"))
                assert len(rolled) == 1, \
                    f"expected exactly one rolled archive, found {[p.name for p in rolled]}"
                assert STALE_MARKER in rolled[0].read_bytes(), \
                    "rolled archive does not preserve stranded warning content"
                assert collision_path.read_text() == collision_content, \
                    "pre-existing same-day archive was overwritten"
                stop(process)
            except BaseException:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                print(f"log rotation story failed\nfiles={sorted(p.name for p in log_dir.glob('*'))}\n{log_tail(log_path)}",
                      flush=True)
                raise

    print("Log rotation story: stale creation roll, uuid collision and warm append checks passed", flush=True)


if __name__ == "__main__":
    main()
