"""Take Xiaoman's seat on a running Singlebox table for a game or a two-node exercise."""
import argparse
from contextlib import contextmanager
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit

from evidence.check_exclusive import DENIED, request_json, table_scope, valid_session
from evidence.check_result import manager_cli
from prepare_profile import prepare

HERE = Path(__file__).resolve().parent


@contextmanager
def practice_lock(directory, name=".practice.lock"):
    import fcntl

    # Keep the inode: another process can already be waiting on this path.
    with (directory / name).open("a") as lock:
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
def connected_worker(command, bot_id, log, *, env=None):
    with log.open("ab") as output, log.open(encoding="utf-8") as reader:
        reader.seek(0, os.SEEK_END)
        with subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT, env=env) as child:
            try:
                deadline = time.monotonic() + 75
                while time.monotonic() < deadline:
                    position = reader.tell()
                    line = reader.readline()
                    if not line.endswith("\n"):
                        if child.poll() is not None:
                            raise RuntimeError(f"SDK stopped before connecting. See {log}")
                        reader.seek(position)
                        time.sleep(0.2)
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if (isinstance(event, dict) and event.get("event") == "connected"
                            and event.get("protocol_version") == 3 and event.get("bot_id") == bot_id):
                        yield child
                        return
                raise RuntimeError(f"Timed out waiting for Xiaoman's V3 connection. See {log}")
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        child.kill()


def local_ollama_thinking_model(address, model):
    """Recognize the current model on a loopback Ollama OpenAI-compatible endpoint."""
    if address.hostname not in ("localhost", "127.0.0.1", "::1") or address.path.rstrip("/") != "/v1":
        return False
    try:
        metadata = request_json(address, "POST", "/api/show", body=json.dumps({"model": model}),
                                headers={"Content-Type": "application/json"}, timeout=2)
        return (isinstance(metadata, dict) and isinstance(metadata.get("model_info"), dict)
                and isinstance(metadata.get("capabilities"), list) and "thinking" in metadata["capabilities"])
    except (OSError, HTTPException, ValueError):
        return False


def table_model_settings(profile, environment):
    """Translate the active Xiaoman profile to its SDK endpoint, model and credential."""
    config = json.loads(profile.read_text(encoding="utf-8"))
    agents = config["agents"]
    main = next((agent for agent in agents.get("list", []) if agent.get("id") == "main"), {})
    selected = main.get("model") or agents["defaults"]["model"]
    primary = selected["primary"] if isinstance(selected, dict) else selected
    provider_id, _, model = primary.partition("/")
    provider = config["models"]["providers"].get(provider_id)
    if not model or not provider:
        raise ValueError("Xiaoman's primary model must name a configured provider and model")
    entry = next((item for item in provider.get("models", []) if item.get("id") == model), {})
    api = entry.get("api") or provider.get("api")
    modes = {"openai-responses": "responses", "openai-completions": "chat-completions", "ollama": "chat-completions"}
    if api not in modes:
        raise ValueError("Use an Ollama or OpenAI-compatible table model, or supply the SDK settings yourself")
    base = provider.get("baseUrl") or ""
    address = urlsplit(base)
    if (address.scheme not in ("http", "https") or not address.hostname or address.username is not None
            or address.password is not None or address.query or address.fragment):
        raise ValueError("The selected provider needs an explicit API base URL without embedded credentials")
    key = provider.get("apiKey")
    placeholder = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", key) if isinstance(key, str) else None
    if isinstance(key, dict):
        if key.get("source") != "env" or key.get("provider", "default") != "default":
            raise ValueError("This profile needs a custom secret provider. Supply the SDK settings yourself")
        key = environment.get(key["id"])
    if key == "OPENAI_API_KEY":
        key = environment.get("OPENAI_API_KEY")
    elif placeholder:
        key = environment.get(placeholder[1])
    if api == "ollama":
        base = base.rstrip("/")
        if not base.endswith("/v1"):
            base += "/v1"
        if "apiKey" not in provider:
            key = "ollama"
    if not isinstance(key, str) or not key.strip() or key.startswith("${"):
        raise ValueError("Load the selected table provider's credential in this terminal")
    settings = {"OPENAI_BASE_URL": base, "OPENAI_API_KEY": key, "OPENAI_MODEL": model, "OPENAI_MODEL_API": modes[api]}
    # Match the non-thinking table setting for short local speeches and ballots.
    if agents["defaults"].get("thinkingDefault") == "off" and (
            api == "ollama" or (api == "openai-completions" and local_ollama_thinking_model(address, model))):
        for name in ("OPENAI_SPEECH_REASONING", "OPENAI_VOTE_REASONING"):
            settings[name] = environment.get(name) or "none"
    return settings


def restart_environment(env, config, mixed):
    restart = dict(env, SINGLEBOX_MODEL_CONFIG_PREPARED="1", OPENCLAW_MODEL_CONFIG_SOURCE=str(config))
    if env.get("OPENCLAW_OPENAI_API_KEY") != "OPENAI_API_KEY":
        return restart
    # A manual profile stores a SecretRef. Let Singlebox resolve its literal alias
    # again after it sources .env.local, without rewriting the shared model config.
    provider_id = env.get("OPENCLAW_OPENAI_PROVIDER_ID") or "openai-compatible"
    original = json.loads(config.read_text(encoding="utf-8"))
    provider = original.get("models", {}).get("providers", {}).get(provider_id, {})
    primary = original.get("agents", {}).get("defaults", {}).get("model")
    ref = {"source": "env", "provider": "default", "id": "OPENCLAW_OPENAI_API_KEY"}
    if (provider.get("apiKey") == ref and provider.get("baseUrl") == env.get("OPENCLAW_OPENAI_BASE_URL")
            and primary == {"primary": f"{provider_id}/{env.get('OPENCLAW_OPENAI_MODEL_ID')}"}):
        restart.update(SINGLEBOX_MODEL_CONFIG_MODE="manual", SINGLEBOX_MODEL_CONFIG_PREPARED="0",
                       SINGLEBOX_MODEL_CONFIG_FILE=str(mixed / "manual-model.json"))
    return restart


def open_practice_session(call, group):
    details = call("session", "create", "--group", group, "--title", "小满接入练习",
                   "--group-context-delivery", "inject")
    session = details.get("session_id") or details.get("id")
    if not valid_session(session, group):
        raise ValueError("BCS did not return a practice session in the requested group")
    print(f"Practice session: {session}", file=sys.stderr, flush=True)
    return session


def practice(session, runtime, cli, *, table_model=False, group=None, trial=None):
    singlebox = Path.cwd() / "singlebox/singlebox.sh"
    profiles = runtime / "profiles"
    profile = profiles / "undercover-player-xiaoman/.bcs/session.json"
    if not singlebox.is_file() or not profile.is_file():
        raise ValueError("Run from the repo root with the original six-seat table and its runtime directory.")
    manager = profiles / "undercover-referee"
    env = dict(os.environ, STANDALONE_OPENCLAW_ROOT=str(runtime))
    call = manager_cli(cli, manager, timeout=25, env=env)
    config = profile.parents[1] / "openclaw.json"
    mixed = runtime / "undercover-openai-agents"
    mixed.mkdir(parents=True, exist_ok=True)
    with practice_lock(mixed):
        table = json.loads((HERE.parent / "bots.json").read_text(encoding="utf-8"))
        initial = table_scope(table, profiles)
        gid, identities, _ = initial
        bot_id = identities["undercover-player-xiaoman"]

        def recheck(phase=None):
            if trial and phase:
                trial.phase = phase
            if table_scope(table, profiles) != initial:
                raise ValueError(DENIED)

        if group is not None and group != gid and not (trial and group == ""):
            raise ValueError(DENIED)
        if session is not None:
            if not valid_session(session, gid):
                raise ValueError(DENIED)
            details = call("session", "get", session)
            if details.get("session_id", details.get("id")) != session or details.get("status") == "completed":
                raise ValueError("Use an open, dedicated practice session on this table.")
        if trial:
            trial.check_table(table, port_open, manager, identities.values(), gid, not group)
            trial.phase = "install"
        worker_env = {**env, **table_model_settings(config, env)} if table_model else env
        port = prepare(mixed, xiaoman_only=True, manifest=table)
        seat = mixed / "xiaoman-only"
        python = mixed / ".venv/bin/python"
        if not python.is_file():
            subprocess.run([sys.executable, "-m", "venv", mixed / ".venv"], check=True, stdout=sys.stderr)
        subprocess.run([python, "-m", "pip", "install", "-r", HERE / "requirements.txt", "-c", HERE / "constraints.txt"],
                       check=True, stdout=sys.stderr)
        worker = [python, "-u", HERE / "main.py", "--session-file", profile]
        recheck("preflight")
        subprocess.run([*worker, "--check-model"], check=True, stdout=sys.stderr, env=worker_env)
        # Session creation may wake the referee. Both exercise modes wait for preflight.
        if group is not None:
            recheck("create_session")
            session = open_practice_session(call, gid)
        worker.extend(["--scope", session or gid, "--expected-bot", bot_id])

        def switch(action):
            # Restart from the original model config even in a new shell.
            restart_env = restart_environment(env, config, mixed) if action == "start" else env
            subprocess.run([singlebox, action, "bots", "--profile-dir", seat], check=True, env=restart_env,
                           stdout=sys.stderr)
            recheck()  # Check immediately after release or restoration, including Ctrl-C.

        log = mixed / "xiaoman.log"
        print(f"Using the single-seat profile {seat}. SDK log: {log}", file=sys.stderr, flush=True)
        result = None
        recheck("handoff")
        try:
            with temporary_seat(switch, port), connected_worker(worker, bot_id, log, env=worker_env) as child:
                recheck("exercise")
                if session is None:
                    print("Xiaoman is online for games. Start a session in the workbench. Press Ctrl-C to restore the original seat.",
                          file=sys.stderr, flush=True)
                    code = child.wait()
                    raise RuntimeError(f"SDK stopped during play (exit {code}). See {log}")
                check = [sys.executable, HERE / "evidence/check_join.py", "--session", session,
                         "--runtime", runtime, "--cli", cli, "--worker-log", log, "--time-from-session"]
                result = subprocess.check_output(check, env=env, timeout=480)
                if trial:
                    trial.received(json.loads(result))
            if trial:
                run_id = trial.restored(port_open)
                trial.compare(json.loads(subprocess.check_output([*check, "--run", run_id], env=env, timeout=130)))
                return
        except (Exception, KeyboardInterrupt):
            if result is not None and not trial:
                # stdout signifies a full handoff. Keep the BCS receipt available if cleanup fails.
                print("BCS completed the exercise. Check the original seat before starting another run.",
                      file=sys.stderr)
                print(result.decode("utf-8").rstrip(), file=sys.stderr, flush=True)
            raise
        sys.stdout.buffer.write(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--group", help="Create a practice session in this group. The referee may also receive a turn.")
    mode.add_argument("--session", help="Full ID of a new practice session in your game group")
    mode.add_argument("--play", action="store_true", help="Keep Xiaoman at the table for real games until Ctrl-C")
    mode.add_argument("--first-use", action="store_true", help="Time a guided exercise and recheck it after restoration")
    parser.add_argument("--table-model", action="store_true", help="Use the model and provider of the original Xiaoman profile")
    parser.add_argument("--runtime", type=Path, default=os.getenv("STANDALONE_OPENCLAW_ROOT", ".standalone-openclaw"))
    parser.add_argument("--cli", default=shutil.which("bcs-cli") or "./apps/bcs/target/debug/bcs-cli")
    args = parser.parse_args()
    if os.name != "posix":
        parser.error("Run this Singlebox command in Linux, macOS, or WSL.")

    def interrupted(_signal, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, interrupted)
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    try:
        if args.first_use:
            from first_use import guided
            guided(practice, args.runtime.resolve(), args.cli)
        else:
            practice(args.session, args.runtime.resolve(), args.cli, table_model=args.table_model, group=args.group)
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (KeyError, TypeError, AttributeError):
        parser.exit(1, DENIED + "\n")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Practice failed: {error}\n")


if __name__ == "__main__":
    main()
