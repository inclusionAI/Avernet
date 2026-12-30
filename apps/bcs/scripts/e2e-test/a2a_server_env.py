#!/usr/bin/env python3
"""Shared launch helpers for A2A stories against a live pre-release BCS."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import ssl
import subprocess
import sys
import time
from urllib.error import URLError
import uuid

from caller_execution_story import free_port
from provider_scope_story import Story

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from local_principal_env import isolated_principal_env  # noqa: E402


def peer_tls(root):
    ca, key, cert = (root / name for name in ("ca.pem", "peer.key", "peer.pem"))
    extensions = root / "tls.conf"
    extensions.write_text(
        "[req]\ndistinguished_name=dn\n[dn]\n"
        "[ca]\nbasicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign\n"
        "[peer]\nbasicConstraints=critical,CA:FALSE\n"
        "subjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth\n"
    )

    def openssl(*args):
        subprocess.run(["openssl", *args], cwd=root, check=True, capture_output=True)

    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=Singlebox A2A CA", "-config", str(extensions), "-extensions", "ca",
            "-keyout", "ca.key", "-out", str(ca))
    openssl("req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=127.0.0.1",
            "-config", str(extensions), "-keyout", str(key), "-out", "peer.csr")
    openssl("x509", "-req", "-in", "peer.csr", "-CA", str(ca), "-CAkey", "ca.key",
            "-CAcreateserial", "-days", "1", "-extfile", str(extensions), "-extensions", "peer",
            "-out", str(cert))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    return context


@contextmanager
def bcs_server(binary, story, root, config, env, *, extra_args=()):
    path = root / "bcs-config-pre.json"
    (root / "catalog-labels.toml").write_bytes((Path(__file__).resolve().parents[2] / "configs/catalog-labels.toml").read_bytes())
    path.write_text(json.dumps(config))
    log_path = root / "server.log"
    with log_path.open("w") as log:
        process = subprocess.Popen([binary, "-c", str(path), *extra_args], cwd=root, env=env,
                                   stdout=log, stderr=log)
        try:
            for _ in range(150):
                assert process.poll() is None, "A2A fixture BCS exited during startup"
                try:
                    story.request("GET", "/health")
                    break
                except (OSError, URLError):
                    time.sleep(0.1)
            else:
                raise AssertionError("A2A fixture BCS startup timed out")
            yield
        except Exception:
            print(log_path.read_text()[-3000:], flush=True)
            raise
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGTERM)
                try:
                    process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    raise AssertionError("A2A fixture BCS did not flush coverage")
        assert process.returncode == 0, "A2A fixture BCS exited abnormally"


def fixture_config(binary, root, owner):
    """A startable pre-release config on a free port, and its process env."""
    port = free_port()
    story = Story(f"http://127.0.0.1:{port}", owner)
    config = json.loads(subprocess.check_output([binary, "--print-config"]))
    config.update(bind="127.0.0.1", port=port, bcs_endpoint=story.base, store_messages=True,
                  strict_container_validation=False, a2a_allow_anonymous=True,
                  auth={"chain": ["local"], "allow_mock_headers": True, "mock_user_id": story.owner},
                  gateway_principal={"signing_key_env": "A2A_E2E_SIGNING_KEY"},
                  database={"type": "sqlite", "sqlite": {"path": str(root / "bcs.db")}},
                  security={"outbound_url": {"block_private_networks": True, "allow_loopback": True}},
                  secret={"provider": "env", "providers": {"env": {"prefix": "A2A_E2E_"}}},
                  llm={"type": "none"}, bcsfuse={"enabled": False}, bots_base_dir=str(root / "bots"))
    config["logging"].update(console=True, default_level="warn")
    config["logging"].setdefault("modules", {})["bcs_a2a_http::delivery"] = "info"
    config["session_files"]["backend"] = {"data_dir": str(root / "files")}
    config["collaboration"]["templates"]["base_dir"] = str(root / "templates")
    # The printed default has no api.auth (raw default, never a startable V1
    # server config); the live V1 chain must be explicit.
    config["api"] = {"auth": {
        "chain": ["gateway"],
        "gateway": {
            "issuers": ["gateway", "backend"], "audience": "bcs", "key_id": "bare",
            "signing_key_secret": "bcs-api-principal-signing-key",
        },
    }}
    principal_key = uuid.uuid4().hex
    env = dict(os.environ, SERVER_ENV="pre", BCS_DEBUG="false",
               A2A_E2E_BCN_GROUP_SESSION_WS_JWT=uuid.uuid4().hex)
    env = isolated_principal_env(env, key=principal_key, prefix="A2A_E2E_",
                                 legacy_key_env="A2A_E2E_SIGNING_KEY")
    return story, config, env
