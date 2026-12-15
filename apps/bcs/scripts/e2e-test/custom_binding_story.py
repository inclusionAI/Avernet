#!/usr/bin/env python3
"""Live custom binding delivery; no direct core or DB mutations."""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from a2a_story import A2aStory, Peer  # noqa: E402
from caller_execution_story import free_port  # noqa: E402
from local_principal_env import isolated_principal_env  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", required=True)
    parser.add_argument("--diagnostics-dir", type=Path)
    args = parser.parse_args()
    binary = str(Path(args.binary).resolve())
    label = "Custom binding"
    peer = Peer("HTTP+JSON")
    peer.start()
    peer.card["supportedInterfaces"] = [{"protocolBinding": "LOCAL_EXAMPLE", "protocolVersion": "1.0", "target": "echo"}]
    try:
        with tempfile.TemporaryDirectory(prefix="bcs-custom-binding-e2e-") as directory:
            root = Path(directory)
            log_dir = args.diagnostics_dir.resolve() if args.diagnostics_dir else root
            log_dir.mkdir(parents=True, exist_ok=True)
            for name in ("server.log", "peer-state.json"):
                (log_dir / name).unlink(missing_ok=True)
            if args.diagnostics_dir:
                print(f"{label} diagnostics: {log_dir}", flush=True)
            base = f"http://127.0.0.1:{free_port()}"
            config = json.loads(subprocess.check_output([binary, "--print-config"]))
            config.update(bind="127.0.0.1", port=int(base.rsplit(":", 1)[1]), bcs_endpoint=base,
                store_messages=True, strict_container_validation=False, a2a_allow_anonymous=True,
                auth={"chain": ["local"], "allow_mock_headers": True, "mock_user_id": "custombindingowner"},
                gateway_principal={"signing_key_env": "CUSTOM_E2E_SIGNING_KEY"},
                database={"type": "sqlite", "sqlite": {"path": str(root / "bcs.db")}},
                security={"outbound_url": {"block_private_networks": True, "allow_loopback": True}},
                llm={"type": "none"}, bcsfuse={"enabled": False}, bots_base_dir=str(root / "bots"))
            config["logging"].update(console=True, default_level="warn")
            config["secret"] = {"provider": "env", "providers": {"env": {"prefix": "CUSTOM_E2E_"}}}
            config["session_files"]["backend"] = {"data_dir": str(root / "files")}
            config["collaboration"]["templates"]["base_dir"] = str(root / "templates")
            server_args = ["--a2a-peer-url", peer.base + "/a2a"]
            # The printed default has no api.auth; the live V1 chain is explicit.
            config["api"] = {"auth": {
                "chain": ["gateway"],
                "gateway": {
                    "issuers": ["gateway", "backend"], "audience": "bcs", "key_id": "bare",
                    "signing_key_secret": "bcs-api-principal-signing-key",
                },
            }}
            path = root / "config.json"
            (root / "catalog-labels.toml").write_bytes((Path(__file__).resolve().parents[2] / "configs/catalog-labels.toml").read_bytes())
            path.write_text(json.dumps(config))
            principal_key = uuid.uuid4().hex
            env = dict(os.environ, SERVER_ENV="local",
                       CUSTOM_E2E_BCN_GROUP_SESSION_WS_JWT=uuid.uuid4().hex)
            env = isolated_principal_env(env, key=principal_key, prefix="CUSTOM_E2E_",
                                         legacy_key_env="CUSTOM_E2E_SIGNING_KEY")
            story = A2aStory(base, "custombindingowner", peer, cancel_via_workbench=False)
            with (log_dir / "server.log").open("w") as log:
                process = subprocess.Popen([binary, "-c", str(path), *server_args],
                                           cwd=root, env=env, stdout=log, stderr=log)
                try:
                    for _ in range(150):
                        assert process.poll() is None, label + " BCS startup failed"
                        try:
                            story.request("GET", "/health")
                            break
                        except (OSError, urllib.error.URLError):
                            time.sleep(0.1)
                    else:
                        raise AssertionError(label + " BCS startup timed out")
                    story.run()
                    assert peer.requests and peer.cancels, label + " never received send/cancel"
                    assert peer.card_reads > 0, "URL Card registration/refresh not exercised"
                    assert peer.legacy_requests == 0, label + " fell back to webhook"
                    print(f"{label} E2E: {story.checks} HTTP checks; streaming, polling, recovery and cancel passed")
                finally:
                    try:
                        # Capture before cleanup can cancel/delete outstanding work.
                        # Whitelist protocol identities/state; never persist request
                        # bodies, Provider tokens, headers or the generated config.
                        with peer.lock:
                            snapshot = {"mode": peer.mode, "rpc_methods": sorted(peer.rpc_methods),
                                "cancels": list(peer.cancels), "request_count": len(peer.requests),
                                "queried_tasks": sorted(peer.observed_task_queries),
                                "poll_queries": dict(peer.poll_queries),
                                "tasks": {key: value["status"]["state"] for key, value in peer.tasks.items()}}
                        (log_dir / "peer-state.json").write_text(json.dumps(snapshot, indent=2) + "\n")
                        if process.poll() is None:
                            story.cleanup()
                    finally:
                        if process.poll() is None:
                            process.send_signal(signal.SIGTERM)
                            try:
                                process.wait(timeout=30)
                            except subprocess.TimeoutExpired:
                                process.kill()
                                process.wait()
                                raise AssertionError(label + " server did not flush coverage on shutdown")
                    assert process.returncode == 0, label + " server exited abnormally"
    finally:
        peer.close()


if __name__ == "__main__":
    main()
