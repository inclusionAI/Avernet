"""Single-flight host for offline RSI. Platform and control credentials never enter a plugin."""

import base64
import json
import math
import os
import re
import ssl
import sys
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from avernet_evolution.image_identity import pinned_image
from avernet_evolution.smoke_profiles import MEETING

from .model_relay import open_relay
from .model_turn import Turn

INSTANCES = "/arca/openapi/v1/sandbox/instances"
COMMAND = "/opt/venv/bin/python -m avernet_evolution.plugins.offline_step"
ASYNC_COMMAND = f"nohup {COMMAND} >/tmp/rsi_step.out 2>/tmp/rsi_step.err </dev/null &"
_OVERLAY_BOOTSTRAP = (
    "import hmac,os,sys;"
    "from pathlib import Path;"
    "from avernet_evolution.plugins.plugin_bundle import compute_bundle_sha256;"
    "d=Path(os.environ['RSI_RUNTIME_DIR']).resolve();"
    "e=os.environ['RSI_RUNTIME_SHA256'];"
    "assert (d/'avernet_evolution'/'__init__.py').is_file(),'missing runtime package';"
    "assert hmac.compare_digest(compute_bundle_sha256(d),e),'runtime sha256 mismatch';"
    "p=os.environ.get('PYTHONPATH','');"
    "os.environ['PYTHONPATH']=f'{d}:{p}' if p else str(d);"
    "os.execv(sys.executable,[sys.executable,'-B','-m','avernet_evolution.plugins.offline_step'])"
)
ASYNC_OVERLAY_COMMAND = (
    f'nohup /opt/venv/bin/python -B -c "{_OVERLAY_BOOTSTRAP}" '
    ">/tmp/rsi_step.out 2>/tmp/rsi_step.err </dev/null &"
)
MAX_ASYNC_TTL_MINUTES = 720
_ALLOWED_MOUNT_ENV_KEYS = frozenset(
    {
        "RSI_LLM_ENDPOINT",
        "RSI_LLM_MODEL",
        "RSI_LLM_API_KEY",
        "RSI_CA_BUNDLE",
        "SSL_CERT_FILE",
    }
)
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_RUNTIME_PATH_RE = re.compile(r"^/[a-zA-Z0-9_./-]+$")
_ALLOWED_OUTBOUND_ACTIONS = frozenset({"set", "replace"})
_LAUNCH_COLD_START_RETRIES = 5
_LAUNCH_COLD_START_BACKOFF_S = 2.0

_PERM_MAP = {
    "ro": "ro",
    "read_only": "ro",
    "readonly": "ro",
    "rw": "rw",
    "read_write": "rw",
    "readwrite": "rw",
}


@dataclass(frozen=True)
class MountSpec:
    """Explicit ARCA OSS mount specification verified both at create and read-back."""

    id: str
    remote_dir: str
    local_dir: str
    permission: str

    def __post_init__(self) -> None:
        norm = _PERM_MAP.get(self.permission.strip().lower())
        if norm is None:
            raise ValueError(f"unsupported mount permission: {self.permission!r}")
        if not self.id.strip() or not self.remote_dir.startswith("/") or not self.local_dir.startswith("/"):
            raise ValueError("mount id, remote_dir and local_dir must be non-empty absolute paths")
        if ".." in self.remote_dir.split("/") or ".." in self.local_dir.split("/"):
            raise ValueError("mount path must not contain '..'")
        object.__setattr__(self, "permission", norm)

    def to_arca_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "remote_dir": self.remote_dir,
            "local_dir": self.local_dir,
            "permission": "READ_ONLY" if self.permission == "ro" else "READ_WRITE",
        }


def _normalize_mount_entry(entry: dict) -> tuple[str | None, str, str, str]:
    if not isinstance(entry, dict):
        raise TypeError("invalid mount entry in sandbox info")
    mount_id = entry.get("id")
    if mount_id is not None and not isinstance(mount_id, str):
        raise ValueError("invalid mount id in sandbox info")
    remote = entry.get("remote_dir") if "remote_dir" in entry else entry.get("remoteDir")
    local = entry.get("local_dir") if "local_dir" in entry else entry.get("localDir")
    perm_raw = str(entry.get("permission", "")).strip().lower()
    perm = _PERM_MAP.get(perm_raw)
    if not isinstance(remote, str) or not isinstance(local, str) or perm is None:
        raise ValueError("incomplete or invalid mount entry in sandbox info")
    return (mount_id, remote.rstrip("/") or "/", local.rstrip("/") or "/", perm)


def _is_platform_sandbox_id_rule(rule: dict) -> bool:
    """Return True for ARCA's non-secret platform traceability header rule."""

    return (
        rule.get("header_name") == "x-arca-sandbox-id"
        and rule.get("action") == "set"
        and not rule.get("placeholder")
    )


def _verify_mounts_and_outbound(
    info: dict,
    expected_mounts: tuple[MountSpec, ...] = (),
    allowed_outbound_domains: tuple[str, ...] = (),
) -> None:
    """Fail closed if sandbox mounts or outbound credential rules deviate from the frozen claim."""

    if any(info.get(k) for k in ("volumeMounts", "storage", "storages")):
        raise ValueError("unexpected sandbox storage or volume mount")
    actual_raw = info.get("mountPoints") or []
    if not expected_mounts:
        if actual_raw or (info.get("outbound_operation_rule") or {}).get("header_operation_rules"):
            raise ValueError("offline profile requires a clean template")
        return
    if not isinstance(actual_raw, list) or len(actual_raw) != len(expected_mounts):
        raise ValueError("sandbox mount count does not match assignment")
    normalized_actual = [_normalize_mount_entry(item) for item in actual_raw]
    expected_by_path = {
        (m.remote_dir.rstrip("/") or "/", m.local_dir.rstrip("/") or "/", m.permission): m.id
        for m in expected_mounts
    }
    actual_by_path: set[tuple[str, str, str]] = set()
    for mount_id, remote, local, perm in normalized_actual:
        key = (remote, local, perm)
        expected_id = expected_by_path.get(key)
        if expected_id is None:
            raise ValueError("sandbox mountPoints do not match assigned allowlist")
        if mount_id is not None and mount_id != expected_id:
            raise ValueError("sandbox mountPoint id does not match assigned allowlist")
        actual_by_path.add(key)
    if actual_by_path != set(expected_by_path):
        raise ValueError("sandbox mountPoints do not match assigned allowlist")

    rules = (info.get("outbound_operation_rule") or {}).get("header_operation_rules") or []
    allowed = set(allowed_outbound_domains)
    for rule in rules:
        if isinstance(rule, dict) and _is_platform_sandbox_id_rule(rule):
            continue
        domains = rule.get("domains") if isinstance(rule, dict) else None
        if not isinstance(domains, list) or not domains or any(d not in allowed for d in domains):
            raise ValueError("sandbox outbound header rule targets unapproved domain")


def _validate_claim_outbound_rule(
    outbound_rule: object,
    allowed_outbound_domains: tuple[str, ...],
) -> dict:
    """Validate claim-supplied ARCA ``outbound_operation_rule`` against ``allowed_outbound_domains``."""

    if not isinstance(outbound_rule, dict):
        raise TypeError("claim outbound_operation_rule must be a mapping")
    raw_rules = outbound_rule.get("header_operation_rules")
    if not isinstance(raw_rules, list) or not raw_rules:
        raise ValueError("outbound_operation_rule must declare non-empty header_operation_rules")
    allowed = {d.strip() for d in allowed_outbound_domains if isinstance(d, str) and d.strip()}
    if not allowed:
        raise ValueError("outbound_operation_rule requires non-empty allowed_outbound_domains")
    normalized: list[dict] = []
    for entry in raw_rules:
        if not isinstance(entry, dict):
            raise TypeError("outbound header rule entry must be a mapping")
        domains = entry.get("domains")
        if (
            not isinstance(domains, list)
            or not domains
            or any(not isinstance(d, str) or d.strip() not in allowed for d in domains)
        ):
            raise ValueError("outbound header rule targets unapproved domain")
        action = str(entry.get("action") or "").strip().lower()
        if action not in _ALLOWED_OUTBOUND_ACTIONS:
            raise ValueError(f"unsupported outbound header rule action: {action!r}")
        header_name = entry.get("header_name")
        value = entry.get("value")
        if not isinstance(header_name, str) or not header_name.strip():
            raise ValueError("outbound header rule requires non-empty header_name")
        if not isinstance(value, str) or not value:
            raise ValueError("outbound header rule requires non-empty value")
        rule_dict: dict = {
            "domains": [d.strip() for d in domains],
            "action": action,
            "header_name": header_name.strip(),
            "value": value,
        }
        placeholder = entry.get("placeholder")
        if action == "replace":
            if not isinstance(placeholder, str) or not placeholder.strip():
                raise ValueError("replace outbound header rule requires non-empty placeholder")
            rule_dict["placeholder"] = placeholder
        elif placeholder is not None:
            if not isinstance(placeholder, str):
                raise ValueError("outbound header rule placeholder must be a string")
            rule_dict["placeholder"] = placeholder
        if entry.get("separator") is not None:
            if not isinstance(entry["separator"], str):
                raise ValueError("outbound header rule separator must be a string")
            rule_dict["separator"] = entry["separator"]
        normalized.append(rule_dict)
    return {"header_operation_rules": normalized}


def _validate_runtime_overlay(overlay: object, mounts: tuple[MountSpec, ...]) -> tuple[str, str]:
    """Validate optional verified OSS runtime overlay resides under a read-only mount."""

    if not isinstance(overlay, dict):
        raise TypeError("claim runtime_overlay must be a mapping")
    runtime_dir = overlay.get("dir")
    runtime_sha256 = overlay.get("sha256")
    if (
        not isinstance(runtime_dir, str)
        or not _RUNTIME_PATH_RE.fullmatch(runtime_dir)
        or ".." in runtime_dir.split("/")
    ):
        raise ValueError(f"invalid runtime_overlay dir: {runtime_dir!r}")
    if not isinstance(runtime_sha256, str) or not _SHA256_RE.fullmatch(runtime_sha256):
        raise ValueError(f"invalid runtime_overlay sha256: {runtime_sha256!r}")
    norm_dir = runtime_dir.rstrip("/") or "/"
    ro_roots = [m.local_dir.rstrip("/") or "/" for m in mounts if m.permission == "ro"]
    if not any(norm_dir == root or norm_dir.startswith(root + "/") for root in ro_roots):
        raise ValueError("runtime_overlay dir must reside inside a read-only mount")
    return norm_dir, runtime_sha256


def origin(value):
    url = urlsplit(value)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
        or url.path not in ("", "/")
    ):
        raise ValueError("HTTPS service origin required, not a console URL")
    return value.rstrip("/")


def tls_verify():
    """Optional deployment-owned CA bundle, never disable peer verification."""
    cafile = os.environ.get("RSI_CA_BUNDLE")
    return ssl.create_default_context(cafile=cafile) if cafile else True


def unique(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("duplicate output field")
    return result


class SandboxIdentityMismatch(ValueError):
    """The platform returned someone else's instance; do not mutate it."""


class Arca:
    def __init__(self, client, tenant, template, version, relay=None):
        if not tenant.strip() or not template.strip() or version < 1:
            raise ValueError("missing ARCA tenant or pinned template")
        self.relay = relay
        self.client, self.tenant, self.template, self.version = client, tenant, template, version

    def request(self, method, path, *, sid=None, timeout=5, **kwargs):
        headers = {"x-agent-sandbox-id": sid} if sid else {"x-agent-sandbox-template-id": self.template}
        with self.client.stream(method, path, headers=headers, timeout=timeout, **kwargs) as response:
            response.raise_for_status()
            raw = bytearray()
            for chunk in response.iter_bytes(chunk_size=8192):
                if len(raw) + len(chunk) > 131072:
                    raise ValueError("oversized platform response")
                raw.extend(chunk)
        envelope = json.loads(raw, object_pairs_hook=unique)
        if envelope.get("success") is not True:
            detail = str(envelope.get("message") or envelope.get("code") or "").strip()[:200]
            raise ValueError(
                f"platform request not confirmed: {detail}" if detail else "platform request not confirmed"
            )
        return envelope["data"]

    def info(self, sid, ownership):
        info = self.request("GET", f"{INSTANCES}/{sid}", sid=sid)
        if (info.get("sandbox_id"), info.get("tenantIdentity")) != (sid, self.tenant):
            raise SandboxIdentityMismatch("wrong sandbox identity")
        metadata = info.get("metadata")
        if not isinstance(metadata, dict) or any(metadata.get(k) != v for k, v in ownership.items()):
            raise SandboxIdentityMismatch("wrong sandbox assignment")
        return info

    def destroy(self, sid, ownership):
        self.request("DELETE", f"{INSTANCES}/{sid}", sid=sid)
        for _ in range(10):
            if self.info(sid, ownership)["status"] == "DESTROYED":
                return
            time.sleep(1)
        raise ValueError("sandbox destruction unconfirmed")

    def terminal(self, sid, raw, deadline):
        seconds = int(min(60, deadline - time.time()))
        if seconds < 1:
            raise ValueError("expired assignment")
        result = self.request(
            "POST",
            f"/arca/api/v1/sandbox/{sid}/terminal/exec_command",
            sid=sid,
            timeout=seconds + 5,
            json={
                "command": COMMAND,
                "env_vars": {"RSI_INPUT": base64.b64encode(raw).decode("ascii")},
                "timeout_in_millis": seconds * 1000,
                "stream": False,
                "output_line_count_limit": 2,
            },
        )
        outputs = result.get("outputs", [])
        if (
            result.get("status") != "completed"
            or type(result.get("exit_code")) is not int
            or result["exit_code"] != 0
            or len(outputs) != 1
            or outputs[0].get("output_type") != "stdout"
            or result.get("output_line_count", 1) != 1
        ):
            raise ValueError("incomplete or invalid plugin output")
        text = outputs[0]["text"]
        if len(text.encode()) > 60000:
            raise ValueError("oversized plugin output")
        record = json.loads(text, object_pairs_hook=unique)
        if not isinstance(record, dict):
            raise TypeError("invalid plugin result")
        return record

    def execute(self, claim):
        remaining = int(claim["deadline"] - time.time())
        if remaining < 3:
            raise ValueError("expired assignment")
        job = claim["job"]
        meeting = job.get("profile") == MEETING
        if meeting:
            if self.relay is None:
                raise ValueError("model relay not enabled")
            self.relay.authorize(claim)
        image = pinned_image(claim["image"])
        raw = json.dumps(job, ensure_ascii=False).encode()
        if len(raw) > 65536 or job["stage"] not in {"parent", "candidate", "strategy"}:
            raise ValueError("invalid assignment")
        ready = min(60, remaining)
        ownership = {"rsi_run": claim["run"], "rsi_stage": job["stage"], "rsi_assignment": uuid4().hex}
        # Create may succeed even if the response is lost. Never log the claim fence or job data.
        print(
            f"RSI allocating run={claim['run']} stage={job['stage']} assignment={ownership['rsi_assignment']}",
            file=sys.stderr,
            flush=True,
        )
        created = self.request(
            "POST",
            INSTANCES,
            timeout=ready + 5,
            json={
                "template_id": self.template,
                "template_version": self.version,
                "image": image,
                "ready_timeout_in_seconds": ready,
                "ttl_in_minutes": math.ceil(min(remaining, 180) / 60),
                "metadata": ownership,
            },
        )
        sid = created.get("sandbox_id")
        if not isinstance(sid, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", sid):
            raise ValueError("invalid created sandbox id")
        cleanup = False
        try:
            try:
                info = self.info(sid, ownership)
                cleanup = True
            except Exception:
                print(
                    f"RSI ownership unconfirmed run={claim['run']} stage={job['stage']} sandbox={sid}; reconcile by run metadata",
                    file=sys.stderr,
                    flush=True,
                )
                raise
            if (info.get("status"), info.get("template_id"), info.get("image")) != (
                "RUNNING",
                self.template,
                image,
            ):
                raise ValueError("platform did not confirm ready template and digest")
            if any(
                str(info[k]) != str(self.version)
                for k in ("template_version", "templateVersion")
                if k in info
            ):
                raise ValueError("wrong template version")
            _verify_mounts_and_outbound(info)
            record = self.terminal(sid, raw, claim["deadline"])
            if set(record) == {"model_request"}:
                if not meeting:
                    raise ValueError("model not admitted")
                reply = self.relay.complete(
                    Turn.model_validate(record["model_request"]),
                    claim["deadline"],
                    seed=None if job["stage"] == "strategy" else job["evaluation"]["seed"],
                )
                raw = json.dumps(job | {"model_reply": reply}, ensure_ascii=False).encode()
                if len(raw) > 65536:
                    raise ValueError("oversized continuation")
                record = self.terminal(sid, raw, claim["deadline"])
                if "model_request" in record:
                    raise ValueError("second model call refused")
            elif meeting and (job["stage"] != "strategy" or record != {"patch": None}):
                raise ValueError("model-backed result required")
        finally:
            try:
                if cleanup:
                    self.destroy(sid, ownership)
            except Exception:
                print(
                    f"RSI cleanup unconfirmed run={claim['run']} stage={job['stage']} sandbox={sid}",
                    file=sys.stderr,
                    flush=True,
                )
                raise
        return {"sandbox": sid, "result": record}

    def start(self, claim: dict) -> dict:
        """Start an asynchronous long-running ``mount_v1`` sandbox without blocking until completion."""

        remaining = int(claim["deadline"] - time.time())
        if remaining < 10:
            raise ValueError("expired assignment")
        job = claim["job"]
        if job.get("io_mode") != "mount_v1" or job.get("stage") not in {"strategy", "evaluate"}:
            raise ValueError("async start requires a mount_v1 strategy or evaluate job")
        raw_image = str(claim.get("image") or "").strip()
        image = pinned_image(raw_image) if raw_image else None
        raw = json.dumps(job, ensure_ascii=False).encode()
        if len(raw) > 65536:
            raise ValueError("invalid assignment")
        mounts = tuple(m if isinstance(m, MountSpec) else MountSpec(**m) for m in (claim.get("mounts") or ()))
        if not mounts:
            raise ValueError("mount_v1 assignment requires explicit MountSpec allowlist")
        allowed_domains = tuple(claim.get("allowed_outbound_domains") or ())
        extra_env = claim.get("env_vars") or {}
        if not isinstance(extra_env, dict):
            raise TypeError("claim env_vars must be a mapping")
        for k, v in extra_env.items():
            if k not in _ALLOWED_MOUNT_ENV_KEYS or not isinstance(v, str):
                raise ValueError(f"disallowed mount_v1 env var: {k!r}")
        validated_outbound = (
            _validate_claim_outbound_rule(claim["outbound_operation_rule"], allowed_domains)
            if claim.get("outbound_operation_rule") is not None
            else None
        )
        runtime_overlay = (
            _validate_runtime_overlay(claim["runtime_overlay"], mounts)
            if claim.get("runtime_overlay") is not None
            else None
        )

        ready = min(60, remaining)
        ttl_minutes = max(1, min(MAX_ASYNC_TTL_MINUTES, math.ceil(remaining / 60)))
        ownership = {"rsi_run": claim["run"], "rsi_stage": job["stage"], "rsi_assignment": uuid4().hex}
        body: dict = {
            "template_id": self.template,
            "template_version": self.version,
            "ready_timeout_in_seconds": ready,
            "ttl_in_minutes": ttl_minutes,
            "metadata": ownership,
            "mount_points": [m.to_arca_dict() for m in mounts],
        }
        if image is not None:
            body["image"] = image
        if validated_outbound is not None:
            body["outbound_operation_rule"] = validated_outbound
        if claim.get("resource_spec"):
            body["resource_spec"] = dict(claim["resource_spec"])

        created = self.request("POST", INSTANCES, timeout=ready + 5, json=body)
        sid = created.get("sandbox_id")
        if not isinstance(sid, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", sid):
            raise ValueError("invalid created sandbox id")
        cleanup = False
        try:
            info = self.info(sid, ownership)
            cleanup = True
            if (info.get("status"), info.get("template_id")) != ("RUNNING", self.template) or (
                image is not None and info.get("image") != image
            ):
                raise ValueError("platform did not confirm ready template and digest")
            if any(
                str(info[k]) != str(self.version)
                for k in ("template_version", "templateVersion")
                if k in info
            ):
                raise ValueError("wrong template version")
            _verify_mounts_and_outbound(info, mounts, allowed_domains)
            env_vars = {"RSI_INPUT": base64.b64encode(raw).decode("ascii")} | extra_env
            launch_cmd = ASYNC_COMMAND
            if runtime_overlay is not None:
                runtime_dir, runtime_sha256 = runtime_overlay
                env_vars["RSI_RUNTIME_DIR"] = runtime_dir
                env_vars["RSI_RUNTIME_SHA256"] = runtime_sha256
                launch_cmd = ASYNC_OVERLAY_COMMAND

            launch = None
            for attempt_idx in range(_LAUNCH_COLD_START_RETRIES):
                try:
                    launch = self.request(
                        "POST",
                        f"/arca/api/v1/sandbox/{sid}/terminal/exec_command",
                        sid=sid,
                        timeout=35,
                        json={
                            "command": launch_cmd,
                            "env_vars": env_vars,
                            "timeout_in_millis": 30000,
                            "stream": False,
                            "output_line_count_limit": 2,
                        },
                    )
                    break
                except httpx.HTTPStatusError as exc:
                    if (
                        exc.response.status_code in (502, 503)
                        and attempt_idx + 1 < _LAUNCH_COLD_START_RETRIES
                    ):
                        time.sleep(_LAUNCH_COLD_START_BACKOFF_S)
                        continue
                    raise
            if (
                not isinstance(launch, dict)
                or launch.get("status") != "completed"
                or launch.get("exit_code") != 0
            ):
                raise ValueError("failed to launch background mount_v1 step")
            return {"sandbox": sid, "ownership": ownership, "status": "running"}
        except Exception:
            if cleanup:
                self.destroy(sid, ownership)
            raise

    def poll(self, sid: str, ownership: dict[str, str]) -> dict:
        """Check liveness and ownership of an asynchronous sandbox across host restarts."""

        info = self.info(sid, ownership)
        return {"sandbox": sid, "status": info.get("status")}

    def collect_and_destroy(self, sid: str, ownership: dict[str, str]) -> dict:
        """Confirm sandbox destruction before Backend reads ``/mnt/rsi-output`` from object storage."""

        self.destroy(sid, ownership)
        return {"sandbox": sid, "cleanup": "destroyed"}


@contextmanager
def open_arca(*, meeting_model: str = ""):
    """Trusted control-plane client. No control credentials are sent to a sandbox."""
    platform = origin(os.environ["ARCA_BASE_URL"])
    tenant, api_key = os.environ["ARCA_TENANT_ID"], os.environ["ARCA_API_KEY"]
    if not api_key.strip():
        raise ValueError("ARCA API credential required")
    verify = tls_verify()
    with ExitStack() as stack:
        client = stack.enter_context(
            httpx.Client(
                base_url=platform,
                verify=verify,
                trust_env=False,
                follow_redirects=False,
                headers={"x-agent-sandbox-api-key": api_key, "x-agent-sandbox-tenant-id": tenant},
            )
        )
        relay = open_relay(stack, origin, verify, (platform,), (api_key,)) if meeting_model else None
        if meeting_model and (not relay or relay.model != meeting_model):
            raise ValueError("meeting profile requires a matching model relay")
        yield Arca(
            client, tenant, os.environ["RSI_TEMPLATE_ID"], int(os.environ["RSI_TEMPLATE_VERSION"]), relay
        )
