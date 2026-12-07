#!/usr/bin/env python3
"""Real Group A2A story: ordinary BCS, the Gateway, and the generic Fuse catalog.

The existing post-commit in-memory queue handles registration and withdrawal.
"""

from __future__ import annotations

import http.client
import json
import os
import secrets
import signal
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
BCS_DIR = REPO_ROOT / "apps" / "bcs"
GATEWAY_DIR = REPO_ROOT / "apps" / "gateway"
BCSFUSE_DIR = REPO_ROOT / "apps" / "bcsfuse"

sys.path.insert(0, str(BCS_DIR / "scripts"))
from local_principal_env import isolated_principal_env  # noqa: E402

U = (
    "https://github.com/inclusionAI/Avernet/blob/dev/apps/bcs/assets/group-a2a/"
    "group-caller.v1.md"
)
P = (
    "https://github.com/inclusionAI/Avernet/blob/dev/apps/bcs/assets/group-a2a/"
    "call-metadata.v1.md"
)

STORY_SDK_MARKER = "GROUP_PUBLICATION_STORY_SDK_LEG=PASS"
DOCUMENTATION_URL = "https://gateway.example.test/docs/group-a2a"


def reserve_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def free_env() -> dict[str, str]:
    env = dict(os.environ)
    for name in (
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
        "http_proxy", "https_proxy", "all_proxy",
    ):
        env.pop(name, None)
    return env


class StoryFailure(AssertionError):
    pass


class Step:
    """Counted assertions; any failure names its own message."""

    def __init__(self) -> None:
        self.checks = 0

    def that(self, condition: bool, message: str) -> None:
        self.checks += 1
        if not condition:
            raise StoryFailure(f"story failure after {self.checks} checks: {message}")


class Process:
    def __init__(self, name: str, command: list[str], cwd: Path, env: dict[str, str], log: Path):
        self.name = name
        self.command = command
        self.cwd = cwd
        self.env = env
        self.log_path = log
        self.process: subprocess.Popen | None = None

    def start(self) -> None:
        log = self.log_path.open("a")
        self.process = subprocess.Popen(self.command, cwd=self.cwd, env=self.env, stdout=log, stderr=log)

    def stop(self, timeout: int = 25) -> None:
        if self.process is None or self.process.poll() is not None:
            return
        self.process.send_signal(signal.SIGTERM)
        try:
            self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
            raise StoryFailure(f"{self.name} did not exit gracefully")

    def restart(self) -> None:
        self.stop()
        self.start()

    def tail(self, limit: int = 60) -> str:
        try:
            return "\n".join(self.log_path.read_text().splitlines()[-limit:])
        except OSError:
            return ""


def urllib_http(
    method: str,
    url: str,
    *,
    body=None,
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
):
    request = urllib.request.Request(
        url,
        method=method,
        headers=headers or {},
        data=None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode()),
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as failure:
        response = failure
    with response:
        status = response.code
        payload = response.read()
        response_headers = {key.lower(): value for key, value in response.headers.items()}
        # Vary is a list field; the host may append compression/CORS on a separate line.
        if vary := response.headers.get_all("Vary"):
            response_headers["vary"] = ",".join(vary)
    return status, response_headers, payload


def urllib_json(method: str, url: str, **kwargs):
    status, headers, payload = urllib_http(method, url, **kwargs)
    try:
        parsed = json.loads(payload) if payload else {}
    except json.JSONDecodeError as error:
        raise StoryFailure(f"{url} did not answer JSON ({payload[:200]!r}): {error}") from error
    return status, headers, parsed


def raw_http(
    method: str,
    host: str,
    port: int,
    path: str,
    raw_headers: list[tuple[str, str]],
    body: str | None = None,
    *,
    timeout: float = 15.0,
    context: ssl.SSLContext | None = None,
):
    """http.client so duplicate physical header lines stay duplicate."""
    connection = (
        http.client.HTTPSConnection(host, port, context=context, timeout=timeout)
        if context is not None
        else http.client.HTTPConnection(host, port, timeout=timeout)
    )
    try:
        payload_bytes = None if body is None else body.encode()
        connection.putrequest(method, path, skip_host=bool(
            any(name.lower() == "host" for name, _ in raw_headers)
        ))
        for name, value in raw_headers:
            connection.putheader(name, value)
        if payload_bytes is not None:
            connection.putheader("Content-Length", str(len(payload_bytes)))
        connection.endheaders(payload_bytes)
        response = connection.getresponse()
        payload = response.read()
        return response.status, dict((key.lower(), value) for key, value in response.getheaders()), payload
    finally:
        connection.close()


class GroupPublicationFixture:
    def __init__(self, binary: Path, keep: bool) -> None:
        self.binary = binary
        self.keep = keep
        self.step = Step()
        self.root = Path(tempfile.mkdtemp(prefix="group-a2a-story-"))
        self.fuse_port = reserve_port()
        self.gateway_port = reserve_port()
        self.tls_port = reserve_port()
        self.bcs_port = reserve_port()
        self.fuse_token = secrets.token_urlsafe(32)
        self.fuse_url = f"http://127.0.0.1:{self.fuse_port}"
        self.gateway_url = f"http://127.0.0.1:{self.gateway_port}"
        self.tls_url = f"https://127.0.0.1:{self.tls_port}"
        self.bcs_url = f"http://127.0.0.1:{self.bcs_port}"
        self.db_path = self.root / "bcs.db"
        self.request_log = self.root / "fuse-requests.jsonl"
        self.fuse_db = self.root / "fuse-cards.db"
        self.owner = "a2astory" + uuid.uuid4().hex[:8]
        self.bot = ""
        self.bot_token = ""
        self.processes: list[Process] = []
        self.signing_key = uuid.uuid4().hex
        self.group_session_key = uuid.uuid4().hex + uuid.uuid4().hex
        self.config_path: Path | None = None
        self.tls_directory: Path | None = None

    # ------------------------------------------------------------------
    # infrastructure
    # ------------------------------------------------------------------

    def spawn(self, process: Process) -> Process:
        process.start()
        self.processes.append(process)
        return process

    def stop_all(self) -> None:
        for process in reversed(self.processes):
            try:
                process.stop()
            except StoryFailure:
                pass
        self.processes.clear()

    def fuse_fixture_process(self) -> Process:
        return Process(
            "fuse-fixture",
            [
                "uv", "run", "python", "-I",
                str(BCS_DIR / "scripts/e2e-test/group_publication_fuse_fixture.py"),
                "--port", str(self.fuse_port),
                "--database", str(self.fuse_db),
                "--bearer-token", self.fuse_token,
                "--request-log", str(self.request_log),
            ],
            cwd=BCSFUSE_DIR,
            env=free_env(),
            log=self.root / "fuse-fixture.log",
        )

    def write_gateway_config(self) -> Path:
        config_dir = self.root / "gateway-configs"
        config_dir.mkdir()
        source = GATEWAY_DIR / "configs" / "application.yaml"
        text = source.read_text()
        self.step.that(
            "bcs_server_url: http://127.0.0.1:21000" in text,
            "the shipped gateway config carries the bcs_server_url variable",
        )
        text = text.replace(
            "bcs_server_url: http://127.0.0.1:21000",
            f"bcs_server_url: {self.bcs_url}",
        ).replace("port: 8888", f"port: {self.gateway_port}")
        (config_dir / "application.yaml").write_text(text)
        (config_dir / "schemas").symlink_to(GATEWAY_DIR / "configs" / "schemas")
        return config_dir / "application.yaml"

    def gateway_command(self, config_path: Path, *, tls: bool) -> list[str]:
        command = [
            "uv", "run", "python", "-m", "uvicorn",
            "gateway.community.adapters.web.app:app",
            "--host", "127.0.0.1", "--port", str(self.tls_port if tls else self.gateway_port),
        ]
        if tls:
            self.tls_directory = self.tls_directory or self.generate_tls_material()
            command += [
                "--ssl-certfile", str(self.tls_directory / "gateway.crt"),
                "--ssl-keyfile", str(self.tls_directory / "gateway.key"),
            ]
        return command

    def start_gateway(self, config_path: Path, *, tls: bool) -> Process:
        env = isolated_principal_env(free_env(), key=self.signing_key)
        env["GATEWAY_CONFIG_PATH"] = str(config_path)
        return self.spawn(
            Process(
                "gateway-tls" if tls else "gateway",
                self.gateway_command(config_path, tls=tls),
                GATEWAY_DIR,
                env,
                self.root / ("gateway-tls.log" if tls else "gateway.log"),
            )
        )

    def write_bcs_config(self, base_url: str) -> Path:
        config = tomllib.loads((BCS_DIR / "configs/bcs-config-local.toml").read_text())
        config.update(
            {
                "bind": "127.0.0.1",
                "port": self.bcs_port,
                "bcs_endpoint": self.bcs_url,
                "strict_container_validation": False,
                "auth": {"chain": ["local"], "allow_mock_headers": True},
                "database": {"type": "sqlite", "sqlite": {"path": str(self.db_path)}},
                "llm": {"type": "none"},
                "bots_base_dir": str(self.root / "bots"),
                "session_files": {"backend": {"data_dir": str(self.root / "files")}},
                "collaboration": {"templates": {"base_dir": str(self.root / "templates")}},
                "manifest": {"bundles": []},
                "secret": {"provider": "env", "providers": {"env": {"prefix": "BCS_SECRET_"}}},
                "metrics": {"enabled": False},
                "group_publication": {
                    "enabled": True,
                    "public_base_url": base_url,
                    "documentation_url": DOCUMENTATION_URL,
                },
                "bcsfuse": {
                    "enabled": True,
                    "api_version": "v2",
                    "url": self.fuse_url,
                    "authorization_ref": "bcsfuse_writer",
                    "sync_retry_base_ms": 200,
                },
            }
        )
        (self.root / "catalog-labels.toml").write_bytes(
            (BCS_DIR / "configs/catalog-labels.toml").read_bytes()
        )
        path = self.root / "bcs-config-story.json"
        path.write_text(json.dumps(config))
        return path

    def bcs_env(self) -> dict[str, str]:
        env = isolated_principal_env(free_env(), key=self.signing_key)
        env.update(
            {
                "SERVER_ENV": "local",
                "BCS_SECRET_BCSFUSE_WRITER": self.fuse_token,
                "BCS_SECRET_BCN_GROUP_SESSION_WS_JWT": self.group_session_key,
            }
        )
        return env

    def start_bcs(self, config_path: Path) -> Process:
        process = Process(
            "bcs",
            [str(self.binary), "-c", str(config_path)],
            self.root,
            self.bcs_env(),
            self.root / "bcs.log",
        )
        try:
            self.spawn(process)
            for _ in range(450):
                if process.process is not None and process.process.poll() is not None:
                    raise StoryFailure(f"Bcs exited during startup:\n{process.tail(120)}")
                try:
                    urllib_http("GET", f"{self.bcs_url}/health", timeout=2)
                    break
                except (OSError, urllib.error.URLError):
                    time.sleep(0.3)
            else:
                raise StoryFailure(f"BCS never became healthy:\n{process.tail(120)}")
        except BaseException:
            process.stop()
            raise
        return process

    def stop_bcs(self) -> None:
        for process in list(self.processes):
            if process.name == "bcs":
                process.stop()
                self.processes.remove(process)

    def wait_http(self, url: str, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        error = None
        while time.monotonic() < deadline:
            try:
                status, _, _ = urllib_http("GET", url, timeout=2)
                if status < 500:
                    return
                error = status
            except (OSError, urllib.error.URLError) as caught:
                error = caught
            time.sleep(0.3)
        raise StoryFailure(f"{url} never answered (last: {error})")

    # ------------------------------------------------------------------
    # surfaces
    # ------------------------------------------------------------------

    def bcs_request(self, method: str, path: str, body=None, *, status: int = 200) -> dict:
        headers = {
            "Content-Type": "application/json",
            "X-Mock-User-Id": self.owner,
            "X-Mock-Nick-Name": "Group A2A Story",
        }
        if self.bot_token:
            headers["X-BCS-Bot-Token"] = self.bot_token
        code, _, payload = urllib_json(
            method, f"{self.bcs_url}{path}", body=body, headers=headers
        )
        detail = payload.get("error", "") if code != status else ""
        self.step.that(
            code == status,
            f"{method} {path.split('?', 1)[0]}: HTTP {code}, expected {status}: {detail or payload}",
        )
        return payload

    def group_path(self, group_id: str, suffix: str = "") -> str:
        return f"/api/v1/collaboration/a2a/groups/{urllib.parse.quote(group_id, safe='')}{suffix}"

    def card_url(self, group_id: str) -> str:
        return self.gateway_url + self.group_path(group_id, "/agent-card.json")

    def assert_public_card(self, card: dict, group_id: str, base: str | None = None) -> None:
        expected_interface = {
            "url": (base or self.gateway_url) + self.group_path(group_id),
            "protocolBinding": "HTTP+JSON",
            "protocolVersion": "1.0",
        }
        self.step.that(
            card.get("supportedInterfaces") == [expected_interface],
            f"the card binds one HTTP+JSON interface at the Gateway base + G: {card.get('supportedInterfaces')}",
        )
        uris = [extension.get("uri") for extension in card["capabilities"]["extensions"]]
        self.step.that(uris == [U, P], f"the card declares U then P: {uris}")
        required = [extension.get("required") for extension in card["capabilities"]["extensions"]]
        self.step.that(required == [True, False], f"U required, P optional: {required}")
        text = json.dumps(card)
        self.step.that(
            "securitySchemes" not in text and "securityRequirements" not in text,
            "the public card declares no credentials",
        )

    def call_send(
        self,
        group_id: str,
        operation: str,
        *,
        caller: str = "order-service",
        name: str | None = "order服务",
        progress: bool | None = None,
        context_id: str | None = None,
        message_id: str | None = None,
        base: str | None = None,
    ) -> tuple[int, dict, dict]:
        caller_object = {"id": caller}
        if name is not None:
            caller_object["name"] = name
        metadata: dict = {U: {"caller": caller_object}}
        if progress is not None:
            metadata["includeProgress"] = progress
        message: dict = {
            "messageId": message_id or f"story-{uuid.uuid4().hex[:8]}",
            "role": "ROLE_USER",
            "parts": [{"text": "订购"}],
        }
        if context_id is not None:
            message["contextId"] = context_id
        base = base or self.gateway_url
        status, headers, payload = urllib_json(
            "POST",
            base + self.group_path(group_id, operation),
            headers={
                "content-type": "application/json",
                "a2a-version": "1.0",
                "a2a-extensions": U if progress is None else f"{U}, {P}",
            },
            body={"message": message, "metadata": metadata},
        )
        return status, headers, payload

    def call_send_expect(
        self, group_id: str, operation: str, status: int, reason: str, **kwargs
    ) -> tuple[int, dict, dict]:
        status_code, headers, payload = self.call_send(group_id, operation, **kwargs)
        self.step.that(
            status_code == status,
            f"send on {group_id}: HTTP {status_code}, expected {status}: {payload}",
        )
        if status >= 400:
            self.assert_error_contract(payload, status, reason)
        return status_code, headers, payload

    def call_with_header_params(
        self,
        group_id: str,
        operation: str,
        method: str,
        *,
        caller: str = "order-service",
        query: str = "",
        body: dict | None = None,
        raw_headers: list[tuple[str, str]] | None = None,
        header_carrier: bool = True,
    ) -> tuple[int, dict, bytes]:
        """The REST ops whose caller rides the single header carrier. Cancel
        passes header_carrier=False: its caller rides request-level
        metadata, and a header copy is refused as a duplicate carrier."""
        path = self.group_path(group_id, operation) + query
        if raw_headers is not None:
            headers = list(raw_headers)
        else:
            headers = [
                ("Host", f"127.0.0.1:{self.gateway_port}"),
                ("a2a-version", "1.0"),
                ("a2a-extensions", U),
            ]
            if header_carrier:
                headers.append(
                    ("bcs-group-caller-params",
                     json.dumps({"caller": {"id": caller}}, ensure_ascii=False))
                )
        if body is not None:
            headers.append(("content-type", "application/json"))
        return raw_http(
            method,
            "127.0.0.1",
            self.gateway_port,
            path,
            headers,
            body=json.dumps(body) if body is not None else None,
        )

    STANDARD_REASONS = {
        "EXTENSION_SUPPORT_REQUIRED", "VERSION_NOT_SUPPORTED",
        "CONTENT_TYPE_NOT_SUPPORTED", "PUSH_NOTIFICATION_NOT_SUPPORTED",
        "UNSUPPORTED_OPERATION", "TASK_NOT_FOUND", "TASK_NOT_CANCELABLE",
    }

    def assert_error_contract(self, payload: dict, status: int, reason: str) -> None:
        error = payload.get("error", {})
        details = error.get("details", [])
        reasons = [detail.get("reason") for detail in details]
        self.step.that(
            error.get("code") == status and reasons == [reason],
            f"typed A2A error body expected reason {reason}: {error}",
        )
        error_info = details[0]
        expected_domain = (
            "a2a-protocol.org" if reason in self.STANDARD_REASONS else "bcs.avernet.com"
        )
        self.step.that(
            error_info.get("@type") == "type.googleapis.com/google.rpc.ErrorInfo"
            and error_info.get("domain") == expected_domain,
            f"the ErrorInfo carries the {expected_domain} domain: {error_info}",
        )

    def fuse_admin(self, method: str, group_id: str, body: dict | None = None) -> tuple[int, dict]:
        path_id = urllib.parse.quote(group_id, safe="")
        headers = {"Authorization": f"Bearer {self.fuse_token}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        status, _, payload = urllib_json(
            method,
            f"{self.fuse_url}/api/v2/agent-cards/{path_id}",
            headers=headers,
            body=body,
        )
        return status, payload

    def fuse_requests(self, group_id: str) -> list[dict]:
        target = f"/api/v2/agent-cards/{group_id}"
        records = []
        if not self.request_log.exists():
            return records
        for line in self.request_log.read_text().splitlines():
            record = json.loads(line)
            # Never hide a 5xx from the zero-write probes: a forbidden write
            # answered 5xx still counts as the write it attempted.
            if record["path"] == target:
                records.append(record)
        return records

    def fuse_methods(self, group_id: str) -> list[str]:
        return [record["method"] for record in self.fuse_requests(group_id)]

    def wait_for_catalog_card(
        self, group_id: str, timeout: float = 40.0,
        predicate=None,
    ) -> dict:
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            code, catalog = self.fuse_admin("GET", group_id)
            if code == 200 and (predicate is None or predicate(catalog)):
                return catalog
            last = code
            time.sleep(0.4)
        raise StoryFailure(
            f"card for {group_id} never reached the expected shape (last HTTP {last})"
        )

    def wait_card_gone(self, group_id: str, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            code, _ = self.fuse_admin("GET", group_id)
            if code == 404:
                return
            time.sleep(0.4)
        raise StoryFailure(f"card for {group_id} never left the catalog")

    # ------------------------------------------------------------------
    # sqlite observers
    # ------------------------------------------------------------------

    def query(self, sql: str, parameters: tuple = ()) -> list:
        connection = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=15)
        try:
            return connection.execute(sql, parameters).fetchall()
        except sqlite3.OperationalError as error:
            raise StoryFailure(f"sqlite observer failed ({sql}): {error}") from error
        finally:
            connection.close()

    def sqlite_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for (table,) in self.query(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ):
            try:
                counts[table] = self.query(f"SELECT COUNT(*) FROM {table}")[0][0]
            except StoryFailure:
                continue
        return counts

    def ensure_identity(self) -> None:
        self.bcs_request("POST", "/me/ensure-human", {})
        payload = self.bcs_request("GET", "/register/token")
        query = urllib.parse.urlencode({"token": payload["token"], "bot-name": "Group A2A Story"})
        registered = self.bcs_request("POST", f"/register?{query}", {})
        self.bot = registered["bot_uuid"]
        self.bot_token = registered["bot_token"]
        self.bcs_request(
            "POST", "/bots/onboard",
            {"name": "Group A2A Story", "summary": "group A2A publication story driver"},
        )
        # Visibility of participants gates turning a Group public (T2 rules
        # the story must traverse on the real entry).
        self.bcs_request("PUT", f"/bots/{self.bot}/visibility", {"visibility": "public"})

    def create_group(
        self,
        group_id: str,
        *,
        visibility: str = "private",
        strategy: str = "chat",
        label: str | None = None,
        definition_yaml: str | None = None,
    ) -> None:
        body: dict = {
            "id": group_id,
            "driver_bot": self.bot,
            "participants": [{"bot_uuid": self.bot}],
            "group_strategy": strategy,
            "visibility": visibility,
        }
        if strategy == "manager_worker":
            body["participants"][0]["role"] = "manager"
        if label is not None:
            body["label"] = label
        if definition_yaml is not None:
            body["collaboration_definition_yaml"] = definition_yaml
        created = self.bcs_request("POST", "/groups", body)
        self.step.that(
            created.get("id") == group_id,
            f"the explicit group id is honored: {created.get('id')}",
        )

    def patch_group(self, group_id: str, patch: dict, *, status: int = 200) -> dict:
        return self.bcs_request("PATCH", f"/groups/{group_id}", patch, status=status)
