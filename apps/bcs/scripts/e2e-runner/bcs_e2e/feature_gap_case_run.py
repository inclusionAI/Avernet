"""Read-only feature-gap probes for the C-wave preprod backlog.

Each C-wave parent requires either a new public API face, a live session
fixture, WebSocket transport, or direct station storage/introspection.  This
executor deliberately does not fabricate a passing product step.  It performs
only bounded, read-only admission/route probes, records every probe as JSONL
observability, and fail-closes with a named gap so coverage accounting can
distinguish ``route present but full story blocked`` from ``route absent``.

No credential value is stored in a report, binding, or observability row.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener

from .inventory import executor_digest
from .profile import ConfigError, identifier, object_keys, origin, parsed_origin
from .run_state import RunStateError, write
from .transport import tls_context

COMMAND = "dual-feature-gap-run"
SCHEMA_VERSION = 1
PROFILE_CONTRACT = "dual-feature-gap-profile-v1"
REPORT_CONTRACT = "dual-feature-gap-case-run-v1"
COOKIE_ENV = "BCS_E2E_HUMAN_COOKIE"
DRIVER_ENV = "BCS_E2E_DRIVER_TOKEN"
_ENV_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,100}$")
_PRESENT = frozenset({200, 400, 401, 403, 405, 409, 422})
_ABSENT = 404
_PROBE_ID = "__bcs_e2e_feature_gap_probe__"

# Key => parent test function, read-only presence probe.  A GET to a write/lifecycle
# route answers 405 when mounted; 404 means the face is absent on this origin.
GAPS = {
    "caller-identity-guarded-dispatch": (
        "story_caller_identity_guarded_dispatch",
        "GET",
        "/openapi/v1/collaboration/messages/" + _PROBE_ID,
    ),
    "chat-final-coordination-claim": (
        "story_chat_final_coordination_claim",
        "GET",
        "/openapi/v1/collaboration/messages/" + _PROBE_ID,
    ),
    "owner-mode-master-relay": (
        "story_owner_mode_master_relay",
        "GET",
        "/openapi/v1/collaboration/messages/" + _PROBE_ID,
    ),
    "caller-delegation-chain-send": (
        "story_caller_delegation_chain_send",
        "GET",
        "/openapi/v1/collaboration/messages/" + _PROBE_ID + "/deliveries",
    ),
    "caller-delegation-chain-inject": (
        "story_caller_delegation_chain_inject",
        "GET",
        "/openapi/v1/collaboration/messages/" + _PROBE_ID + "/deliveries",
    ),
    "native-task-caller-delegation": (
        "story_native_task_caller_delegation",
        "GET",
        "/openapi/v1/collaboration/task-handles/" + _PROBE_ID,
    ),
    "late-caller-manager-protected-result": (
        "story_late_caller_manager_protected_result",
        "GET",
        "/openapi/v1/collaboration/messages/" + _PROBE_ID + "/deliveries",
    ),
    "user-cancels-queued-messages": (
        "story_user_cancels_queued_messages",
        "GET",
        "/openapi/v1/collaboration/messages/" + _PROBE_ID
        + "/deliveries/target/" + _PROBE_ID + "/cancel",
    ),
    "queued-target-failures": (
        "story_queued_target_failures",
        "GET",
        "/openapi/v1/collaboration/sessions/" + _PROBE_ID
        + "/message-deliveries/query",
    ),
    "manager-worker-task-handles": (
        "story_manager_worker_task_handles",
        "GET",
        "/openapi/v1/collaboration/task-handles/" + _PROBE_ID,
    ),
    "group-card-persistence": (
        "story_group_card_persistence",
        "GET",
        "/openapi/v1/collaboration/groups",
    ),
    "fuse-cards": (
        "story_fuse_cards",
        "GET",
        "/openapi/v1/collaboration/public-groups",
    ),
    "delivery-fault-isolation": (
        "story_delivery_fault_isolation",
        "GET",
        "/health",
    ),
    "v1-http-tracing": (
        "story_v1_http_tracing",
        "GET",
        "/collaboration/user/me",
    ),
    "log-rotation": (
        "story_log_rotation",
        "GET",
        "/health",
    ),
    "caller-config-storage": (
        "story_caller_config_storage",
        "GET",
        "/health",
    ),
}
CASE_KEYS = tuple(GAPS)
BASELINE_ONLY = frozenset({
    "log-rotation",
    "caller-config-storage",
})


def _env(value: object, where: str) -> str:
    if not isinstance(value, str) or _ENV_PATTERN.fullmatch(value) is None:
        raise ConfigError(where + ": expected an uppercase environment reference")
    return value


def validate_feature_gap_profile(raw: object) -> dict:
    """Validate one C-wave preprod profile without resolving credentials."""
    if not isinstance(raw, dict):
        raise ConfigError("feature-gap profile must be an object")
    profile = object_keys(
        raw,
        {"schema_version", "contract", "environment", "entrypoint", "human",
         "actors", "auth", "policy"},
        "feature-gap profile",
    )
    if type(profile["schema_version"]) is not int or profile["schema_version"] != 1:
        raise ConfigError("feature-gap profile: unsupported schema version")
    if profile["contract"] != PROFILE_CONTRACT:
        raise ConfigError("feature-gap profile: unsupported contract")
    environment = object_keys(
        profile["environment"], {"tier", "id", "expected_bcs_env"},
        "feature-gap environment",
    )
    if environment["tier"] != "preprod" or environment["expected_bcs_env"] != "pre":
        raise ConfigError("feature-gap environment: only preprod/pre is admitted")
    identifier(environment["id"], "feature-gap environment.id")
    entrypoint = object_keys(
        profile["entrypoint"], {"kind", "origin", "api_face", "manifest_face"},
        "feature-gap entrypoint",
    )
    if entrypoint["kind"] not in {"gateway", "bcs-direct"}:
        raise ConfigError("feature-gap entrypoint: only gateway/bcs-direct is admitted")
    if parsed_origin(entrypoint["origin"], "preprod").scheme != "https":
        raise ConfigError("feature-gap entrypoint: HTTPS is required")
    if entrypoint["api_face"] not in {"public-v1", "legacy"}:
        raise ConfigError("feature-gap entrypoint: unknown API face")
    if entrypoint["manifest_face"] not in {"legacy", "internal-v1"}:
        raise ConfigError("feature-gap entrypoint: unknown manifest face")
    human = object_keys(profile["human"], {"user_id"}, "feature-gap human")
    identifier(human["user_id"], "feature-gap human.user_id")
    actors = object_keys(profile["actors"], {"driver"}, "feature-gap actors")
    driver = object_keys(actors["driver"], {"bot_id", "owner_id", "dedicated"},
                         "feature-gap actors.driver")
    if driver["owner_id"] != human["user_id"] or driver["dedicated"] is not True:
        raise ConfigError("feature-gap actors.driver: must be dedicated and owned")
    identifier(driver["bot_id"], "feature-gap actors.driver.bot_id")
    auth = object_keys(profile["auth"], {"kind", "header_env"}, "feature-gap auth")
    if auth["kind"] != "preprod-human-cookie-and-driver-token":
        raise ConfigError("feature-gap auth: requires the human cookie and driver token references")
    headers = object_keys(auth["header_env"], {"Authorization", "Cookie"},
                          "feature-gap auth.header_env")
    if (_env(headers["Authorization"], "auth.header_env.Authorization") != DRIVER_ENV
            or _env(headers["Cookie"], "auth.header_env.Cookie") != COOKIE_ENV):
        raise ConfigError(
            "feature-gap auth.header_env must reference BCS_E2E_DRIVER_TOKEN and BCS_E2E_HUMAN_COOKIE"
        )
    policy = object_keys(
        profile["policy"],
        {"fixture_pool", "exclusive_use_confirmed", "timeout_seconds",
         "max_response_bytes", "failure_retention_hours"},
        "feature-gap policy",
    )
    identifier(policy["fixture_pool"], "feature-gap policy.fixture_pool")
    if policy["exclusive_use_confirmed"] is not True:
        raise ConfigError("feature-gap policy requires exclusive fixture use")
    for name, maximum in (("timeout_seconds", 60), ("max_response_bytes", 65536),
                          ("failure_retention_hours", 168)):
        if type(policy[name]) is not int or not 1 <= policy[name] <= maximum:
            raise ConfigError(f"feature-gap policy.{name} is outside its contract")
    return json.loads(json.dumps(profile, allow_nan=False))


def load_feature_gap_profile(path: Path) -> dict:
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ConfigError("feature-gap profile must be a regular file")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ConfigError("feature-gap profile is unreadable JSON") from None
    return validate_feature_gap_profile(raw)


class FeatureGapProbeClient:
    """Bounded read-only HTTP client; it never stores credential values."""

    def __init__(self, profile: dict):
        self.profile = profile
        self.base = origin(profile["entrypoint"]["origin"], "preprod").rstrip("/")
        self.cookie = os.environ.get(profile["auth"]["header_env"]["Cookie"], "")
        self.authorization_material = os.environ.get(profile["auth"]["header_env"]["Authorization"], "")
        self.timeout = profile["policy"]["timeout_seconds"]
        self.max_bytes = profile["policy"]["max_response_bytes"]
        self.evidence: list[dict] = []
        self.opener = build_opener(
            ProxyHandler({}), HTTPSHandler(context=tls_context())
        )

    def probe(self, *, method: str, path: str, operation: str) -> dict:
        if method != "GET":
            raise ConfigError("feature-gap probe only admits read-only GET")
        if self.cookie:
            headers = {"Cookie": self.cookie}
            if self.authorization_material:
                headers["Authorization"] = "Bearer " + self.authorization_material
        else:
            headers = {}
        request = Request(self.base + path, method="GET", headers=headers)
        started = time.monotonic()
        try:
            try:
                response = self.opener.open(request, timeout=self.timeout)
            except HTTPError as error:
                response = error
            with response:
                status = response.code
                raw = response.read(self.max_bytes + 1)
                if len(raw) > self.max_bytes:
                    raise RunStateError("feature-gap probe response exceeded its byte budget")
                response_bytes = len(raw)
                content_type = response.headers.get("Content-Type", "")
                trace_id = response.headers.get("Trace-Id", "")
        except (OSError, URLError, ValueError, RunStateError) as error:
            row = {
                "operation": operation,
                "method": "GET",
                "path": path,
                "http_status": None,
                "transport_error": type(error).__name__,
                "response_bytes": 0,
                "content_type": None,
                "trace_id": None,
                "duration_seconds": round(time.monotonic() - started, 3),
            }
            self.evidence.append(row)
            return row
        row = {
            "operation": operation,
            "method": "GET",
            "path": path,
            "http_status": status,
            "transport_error": None,
            "response_bytes": response_bytes,
            "content_type": content_type[:80],
            "trace_id": trace_id[:128],
            "duration_seconds": round(time.monotonic() - started, 3),
        }
        self.evidence.append(row)
        return row


def _classification(case_key: str, health: dict, route: dict) -> tuple[str, str | None]:
    if health.get("http_status") != 200:
        return "BLOCKED", "PREPROD_FEATURE_GAP_HEALTH_BLOCKED"
    status = route.get("http_status")
    if route.get("transport_error") is not None or status is None:
        return "BLOCKED", "PREPROD_FEATURE_GAP_TRANSPORT_BLOCKED"
    if case_key in BASELINE_ONLY:
        return "BLOCKED", "PREPROD_BASELINE_ONLY_NOT_PORTABLE"
    if status == _ABSENT:
        return "BLOCKED", "PREPROD_FEATURE_GAP_ROUTE_ABSENT"
    if status in _PRESENT:
        return "BLOCKED", "PREPROD_FEATURE_GAP_FULL_STORY_BLOCKED"
    return "BLOCKED", "PREPROD_FEATURE_GAP_UNEXPECTED_STATUS"


def _append_observation(path: Path, kind: str, event: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(
            {"kind": kind, **event},
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ) + "\n")


def dual_feature_gap_case_run(
    *,
    profile_path: Path,
    case_key: str,
    state_dir: Path,
    run_id: str,
    allow_write: bool,
    confirm_run_id: str,
) -> dict:
    """Probe one C-wave feature gap and return an honest gap receipt."""
    if case_key not in CASE_KEYS:
        raise ConfigError("feature-gap case is unsupported")
    if allow_write is not True or confirm_run_id != run_id:
        raise ConfigError("feature-gap requires explicit write permission and exact run confirmation")
    parent_id, method, path = GAPS[case_key]

    def _id(value: str) -> str:
        if not isinstance(value, str) or len(value) > 128 or re.search(r"[^a-zA-Z0-9_.:@-]", value):
            raise ConfigError("feature-gap run id is invalid")
        return value
    _id(run_id)

    profile = load_feature_gap_profile(Path(profile_path))
    digest = json.dumps(profile, sort_keys=True, ensure_ascii=False)
    import hashlib
    profile_digest = hashlib.sha256(digest.encode("utf-8")).hexdigest()

    requested = Path(state_dir)
    if (not requested.is_absolute() or requested.is_symlink() or requested.exists()
            or not requested.parent.is_dir()):
        raise ConfigError("feature-gap requires a fresh private state directory")
    requested.mkdir(mode=0o700, parents=False)
    state_dir = requested

    obs_path = state_dir / "feature-gap-observability.jsonl"
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    _append_observation(obs_path, "feature_gap_start", {
        "run_id": run_id,
        "case": case_key,
        "parent_id": parent_id,
        "parent_case_function": parent_id,
    })

    write(state_dir / "feature-gap-profile.json", profile)
    write(state_dir / "feature-gap-binding.json", {
        "schema_version": SCHEMA_VERSION,
        "contract": REPORT_CONTRACT,
        "run_id": run_id,
        "case": case_key,
        "parent_id": parent_id,
        "profile_digest": profile_digest,
        "executor_digest": executor_digest(),
        "read_only": True,
        "observability_file": str(obs_path),
    })
    try:
        client = FeatureGapProbeClient(profile)
        health = client.probe(method="GET", path="/health",
                              operation="feature_gap.health")
        _append_observation(obs_path, "feature_gap_probe", {
            "run_id": run_id,
            "case": case_key,
            "operation": "feature_gap.health",
            "http_status": health.get("http_status"),
            "transport_error": health.get("transport_error"),
        })
        route = client.probe(method=method, path=path, operation="feature_gap.route")
        _append_observation(obs_path, "feature_gap_probe", {
            "run_id": run_id,
            "case": case_key,
            "operation": "feature_gap.route",
            "path": route.get("path"),
            "http_status": route.get("http_status"),
            "transport_error": route.get("transport_error"),
        })
        completed_count = sum(row.get("http_status") is not None for row in (health, route))
        status, error_type = _classification(case_key, health, route)
    except (ConfigError, OSError, ValueError) as error:
        status, error_type, completed_count = "BLOCKED", type(error).__name__, 0
        health, route = {}, {}
        _append_observation(obs_path, "feature_gap_error", {
            "run_id": run_id,
            "case": case_key,
            "error_type": error_type,
        })

    finished = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    _append_observation(obs_path, "feature_gap_end", {
        "run_id": run_id,
        "case": case_key,
        "parent_id": parent_id,
        "status": status,
        "error_type": error_type,
        "completed_count": completed_count,
        "total_count": 2,
        "health_status": health.get("http_status"),
        "route_status": route.get("http_status"),
    })

    report = {
        "schema_version": SCHEMA_VERSION,
        "contract": REPORT_CONTRACT,
        "parent_id": parent_id,
        "case": case_key,
        "run_id": run_id,
        "status": status,
        "profile_digest": profile_digest,
        "executor_digest": executor_digest(),
        "started_at": started,
        "finished_at": finished,
        "case": {
            "case_id": case_key,
            "parent_id": parent_id,
            "status": status,
            "completed_count": completed_count,
            "total_count": 2,
            "ready_to_execute": False,
            "error_type": error_type,
            "error_detail": None,
            "steps": [],
        },
        "probes": [health, route],
        "read_only": True,
        "credential_values_stored": False,
        "observability": {
            "event_file": str(obs_path),
            "events": ["feature_gap_start", "feature_gap_probe", "feature_gap_end"],
        },
        "remote_validation": "NOT_RUN",
        "grants_release_credit": False,
    }
    report["case"]["steps"] = [
        {
            "requirement_id": "feature_gap.health",
            "method": "feature_gap_health",
            "status": "PASS" if health.get("http_status") == 200 else "NOT_RUN",
            "evidence": health,
            "error_type": None if health.get("http_status") == 200 else "PREPROD_FEATURE_GAP_HEALTH_BLOCKED",
        },
        {
            "requirement_id": "feature_gap.route",
            "method": "feature_gap_route",
            "status": "NOT_RUN",
            "evidence": route,
            "error_type": error_type,
        },
    ]
    write(state_dir / "feature-gap-run.json", report)
    return report
