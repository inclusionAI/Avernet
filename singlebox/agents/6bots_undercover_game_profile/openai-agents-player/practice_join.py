"""Take Xiaoman's seat on a running Singlebox table for a game or a two-node exercise."""
import argparse
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit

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
        child = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT, env=env)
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


def local_ollama_thinking_model(address, model):
    """Recognize the current model on a loopback Ollama OpenAI-compatible endpoint."""
    if address.hostname not in ("localhost", "127.0.0.1", "::1") or address.path.rstrip("/") != "/v1":
        return False
    client = HTTPSConnection if address.scheme == "https" else HTTPConnection
    connection = client(address.hostname, address.port, timeout=2)
    try:
        # Ollama's local metadata endpoint needs no SDK credential and does not run inference.
        connection.request("POST", "/api/show", json.dumps({"model": model}), {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            return False
        metadata = json.loads(response.read(512 * 1024))
        return (isinstance(metadata, dict) and isinstance(metadata.get("model_info"), dict)
                and isinstance(metadata.get("capabilities"), list) and "thinking" in metadata["capabilities"])
    except (OSError, HTTPException, ValueError):
        return False
    finally:
        connection.close()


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
    if isinstance(key, dict):
        if key.get("source") != "env" or key.get("provider", "default") != "default":
            raise ValueError("This profile needs a custom secret provider. Supply the SDK settings yourself")
        key = environment.get(key["id"])
    if key == "OPENAI_API_KEY":
        key = environment.get("OPENAI_API_KEY")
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


def open_practice_session(cli, group, env):
    if not group or ":" in group:
        raise ValueError("Use the group ID before the colon in a table session ID")
    output = subprocess.check_output(
        [cli, "--json", "session", "create", "--group", group, "--title", "小满接入练习",
         "--group-context-delivery", "inject"], env=env, timeout=25)
    details = json.loads(output)
    session = details.get("session_id") or details.get("id")
    if not isinstance(session, str) or not session.startswith(group + ":") or not session.partition(":")[2]:
        raise ValueError("BCS did not return a practice session in the requested group")
    print(f"Practice session: {session}", file=sys.stderr, flush=True)
    return session


def practice(session, runtime, cli, *, table_model=False, group=None, trial=None):
    singlebox = Path.cwd() / "singlebox/singlebox.sh"
    profile = runtime / "profiles/undercover-player-xiaoman/.bcs/session.json"
    if not singlebox.is_file() or not profile.is_file():
        raise ValueError("Run from the repo root with the original six-seat table and its runtime directory.")
    bot_id = json.loads(profile.read_text(encoding="utf-8"))["bot_uuid"]
    manager = str(runtime / "profiles/undercover-referee")
    env = dict(os.environ, STANDALONE_OPENCLAW_ROOT=str(runtime))
    config = profile.parents[1] / "openclaw.json"
    worker_env = env
    if table_model:
        worker_env = {**env, **table_model_settings(config, env)}
    manager_env = dict(env, BOT_DATA_DIR=manager, OPENCLAW_DATA_DIR=manager)
    if session is not None:
        session_info = subprocess.check_output([cli, "--json", "session", "get", session], timeout=25,
                                               env=manager_env)
        details = json.loads(session_info)
        if details.get("session_id", details.get("id")) != session or details.get("status") == "completed":
            raise ValueError("Use the full ID of an open, dedicated practice session on this table.")

    mixed = runtime / "undercover-openai-agents"
    mixed.mkdir(parents=True, exist_ok=True)
    with practice_lock(mixed):
        if trial:
            group = trial.check_table(HERE.parent / "bots.json", port_open, cli, manager_env, group)
            trial.phase = "install"
        elif group is not None:
            session = open_practice_session(cli, group, manager_env)
        prepare(mixed, xiaoman_only=True)
        seat = mixed / "xiaoman-only"
        port = json.loads((seat / "bots.json").read_text(encoding="utf-8"))["port_start"]
        python = mixed / ".venv/bin/python"
        if not python.is_file():
            subprocess.run([sys.executable, "-m", "venv", mixed / ".venv"], check=True, stdout=sys.stderr)
        subprocess.run([python, "-m", "pip", "install", "-r", HERE / "requirements.txt", "-c", HERE / "constraints.txt"],
                       check=True, stdout=sys.stderr)
        worker = [python, "-u", HERE / "main.py", "--session-file", profile]
        if trial:
            trial.phase = "preflight"
        subprocess.run([*worker, "--check-model"], check=True, stdout=sys.stderr, env=worker_env)
        if trial:
            # The guided path already verified membership. A failed download or model
            # check must not create an empty BCS session on the user's table.
            trial.phase = "create_session"
            session = open_practice_session(cli, group, manager_env)

        def switch(action):
            # A new terminal may have no Singlebox model selection. Restart from
            # the already-running seat's profile without regenerating the table configuration.
            restart_env = restart_environment(env, config, mixed) if action == "start" else env
            subprocess.run([singlebox, action, "bots", "--profile-dir", seat], check=True, env=restart_env,
                           stdout=sys.stderr)
            if action == "start" and json.loads(profile.read_text(encoding="utf-8"))["bot_uuid"] != bot_id:
                raise RuntimeError("The restored profile has a different Bot identity.")

        log = mixed / "xiaoman.log"
        print(f"Using the single-seat profile {seat}. SDK log: {log}", file=sys.stderr, flush=True)
        result = None
        if trial:
            trial.phase = "handoff"
        try:
            with temporary_seat(switch, port), connected_worker(worker, bot_id, log, env=worker_env) as child:
                if session is None:
                    print("Xiaoman is online for games. Start a session in the workbench. Press Ctrl-C to restore the original seat.",
                          file=sys.stderr, flush=True)
                    code = child.wait()
                    raise RuntimeError(f"SDK stopped during play (exit {code}). See {log}")
                check = [sys.executable, HERE / "evidence/check_join.py", "--session", session,
                         "--runtime", runtime, "--cli", cli, "--worker-log", log, "--time-from-session"]
                if trial:
                    trial.phase = "exercise"
                result = subprocess.check_output(check, env=env, timeout=480)
                if trial:
                    trial.received(json.loads(result))
            if trial:
                trial.restored(port_open)
                repeat = subprocess.check_output([*check, "--run", trial.run], env=env, timeout=130)
                trial.compare(json.loads(repeat))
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
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Practice failed: {error}\n")


if __name__ == "__main__":
    main()
