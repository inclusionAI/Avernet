"""Temporarily replace Xiaoman on a running Singlebox table and verify both practice nodes."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time

from prepare_profile import prepare

HERE = Path(__file__).resolve().parent


@contextmanager
def practice_lock(directory):
    import fcntl

    # Keep the inode: another process can already be waiting on this path.
    with (directory / ".practice.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another practice is using this table.") from None
        yield


def port_open(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except ConnectionRefusedError:
        return False


@contextmanager
def temporary_seat(switch, port):
    if not port_open(port):
        raise RuntimeError("Start the original Xiaoman on this table before running the exercise.")
    released = False
    try:
        switch("stop")
        if port_open(port):
            raise RuntimeError("Singlebox did not release Xiaoman's port. Check the original profile.")
        released = True
        yield
    finally:
        # Singlebox may have stopped the gateway even if its command was interrupted.
        if released or not port_open(port):
            switch("start")
        if not port_open(port):
            raise RuntimeError("The original Xiaoman did not restart. Check the Singlebox gateway log.")


@contextmanager
def connected_worker(command, bot_id, log):
    with log.open("ab") as output, log.open(encoding="utf-8") as reader:
        reader.seek(0, os.SEEK_END)
        child = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 75
            while time.monotonic() < deadline:
                position = reader.tell()
                line = reader.readline()
                if line.endswith("\n"):
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if (isinstance(event, dict) and event.get("event") == "connected"
                            and event.get("protocol_version") == 3 and event.get("bot_id") == bot_id):
                        break
                    continue
                reader.seek(position)
                if child.poll() is not None:
                    raise RuntimeError(f"SDK stopped before connecting. See {log}")
                time.sleep(0.2)
            else:
                raise RuntimeError(f"Timed out waiting for Xiaoman's V3 connection. See {log}")
            yield child
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


def practice(session, runtime, cli):
    singlebox = Path.cwd() / "singlebox/singlebox.sh"
    profile = runtime / "profiles/undercover-player-xiaoman/.bcs/session.json"
    if not singlebox.is_file() or not profile.is_file():
        raise ValueError("Run from the repo root with the original six-seat table and its runtime directory.")
    bot_id = json.loads(profile.read_text(encoding="utf-8"))["bot_uuid"]
    manager = str(runtime / "profiles/undercover-referee")
    env = dict(os.environ, STANDALONE_OPENCLAW_ROOT=str(runtime))
    session_info = subprocess.check_output([cli, "--json", "session", "get", session], timeout=25,
                                           env=dict(env, BOT_DATA_DIR=manager, OPENCLAW_DATA_DIR=manager))
    details = json.loads(session_info)
    if details.get("session_id", details.get("id")) != session or details.get("status") == "completed":
        raise ValueError("Use the full ID of an open, dedicated practice session on this table.")

    mixed = runtime / "undercover-openai-agents"
    mixed.mkdir(parents=True, exist_ok=True)
    with practice_lock(mixed):
        prepare(mixed, xiaoman_only=True)
        seat = mixed / "xiaoman-only"
        port = json.loads((seat / "bots.json").read_text(encoding="utf-8"))["port_start"]
        python = mixed / ".venv/bin/python"
        if not python.is_file():
            subprocess.run([sys.executable, "-m", "venv", mixed / ".venv"], check=True, stdout=sys.stderr)
        subprocess.run([python, "-m", "pip", "install", "-r", HERE / "requirements.txt", "-c", HERE / "constraints.txt"],
                       check=True, stdout=sys.stderr)
        worker = [python, "-u", HERE / "main.py", "--session-file", profile]
        subprocess.run([*worker, "--check-model"], check=True, stdout=sys.stderr)

        def switch(action):
            subprocess.run([singlebox, action, "bots", "--profile-dir", seat], check=True, env=env,
                           stdout=sys.stderr)

        log = mixed / "xiaoman.log"
        print(f"Using the single-seat profile {seat}. SDK log: {log}", file=sys.stderr, flush=True)
        with temporary_seat(switch, port), connected_worker(worker, bot_id, log):
            # Publish the receipt on stdout only once the original gateway has been restored.
            result = subprocess.check_output([sys.executable, HERE / "evidence/check_join.py", "--session", session,
                                              "--runtime", runtime, "--cli", cli, "--worker-log", log,
                                              "--time-from-session"], env=env, timeout=480)
        if json.loads(profile.read_text(encoding="utf-8"))["bot_uuid"] != bot_id:
            raise RuntimeError("The restored profile has a different Bot identity.")
        sys.stdout.buffer.write(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True, help="Full ID of a new practice session in your game group")
    parser.add_argument("--runtime", type=Path, default=os.getenv("STANDALONE_OPENCLAW_ROOT", ".standalone-openclaw"))
    parser.add_argument("--cli", default=shutil.which("bcs-cli") or "./apps/bcs/target/debug/bcs-cli")
    args = parser.parse_args()
    if os.name != "posix":
        parser.error("Run this Singlebox command in Linux, macOS, or WSL.")

    def interrupted(_signal, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    try:
        practice(args.session, args.runtime.resolve(), args.cli)
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Practice failed: {error}\n")


if __name__ == "__main__":
    main()
