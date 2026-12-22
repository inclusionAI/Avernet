"""Receipt lifecycle for the nine reviewed Edge friend-mutation cases."""
from __future__ import annotations

from pathlib import Path

from .case_executor import execute_case
from .edge_friend_mutation_case import CASE_IDS, edge_friend_mutation_case_plan
from .inventory import executor_digest
from .profile import ConfigError, fingerprint, identifier, load
from .remote_edge_friend_mutation_adapter import RemoteEdgeFriendMutationAdapter
from .run_state import RunStateError, write
from .write_transport_friend import CLEANUP_FAILURE_PHASES

SCHEMA_VERSION = 1
REPORT_CONTRACT = "dual-edge-friend-mutation-case-run-v1"
CREDENTIAL_KIND = "human_cookie+registered_bot_token_presence"
MUTATION_RELATIONSHIP = "bounded-owned-bot-mutations"
_FAILURE_DISPOSITION = "UNKNOWN_OWNED_BOT_MUTATIONS"

_CLEANUP_COUNT_FIELDS = (
    "attempted_count",
    "pending_decisions",
    "deleted_count",
    "verified_count",
    "failure_count",
)
_CLEANUP_DISPOSITIONS = frozenset({
    "REGISTERED_BOTS_DELETED_404_VERIFIED",
    "REGISTERED_BOTS_CLEANUP_UNCONFIRMED",
    "NOT_REQUIRED",
})
_CLEANUP_STATUSES = frozenset({"PASS", "BLOCKED", "FAILED", "NOT_RUN"})
_CLEANUP_PHASE_ORDER = CLEANUP_FAILURE_PHASES
_CLEANUP_ERROR_DETAIL = "edge_friend_cleanup_unconfirmed"
_CLEANUP_FAILED_DETAIL = "cleanup_registered_bots failed"

_CASE_KEY_BY_ID = {
    case_id.removeprefix("LOCAL-EDGE-").removesuffix("-01").lower(): case_id
    for case_id in CASE_IDS
}
CASE_KEYS = tuple(_CASE_KEY_BY_ID)

_PUBLIC_OPERATIONS = {
    "friend-accept-reject-cancel": (
        "friend_connection_mutation.create",
        "friend_connection_mutation.accept",
        "friend_connection_mutation.reject",
        "friend_connection_mutation.cancel",
        "friend_connection_mutation.requests_sent.read",
        "friend_connection_mutation.requests_received.read",
        "friend_connection_mutation.connections.read",
        "friend_connection_mutation.bot_detail.read",
        "friend_connection_mutation.visibility.write",
        "friend_connection_mutation.register_token.read",
        "friend_connection_mutation.register_bot.create",
        "friend_connection_mutation.station_admission.read",
    ),
    "friend-revoke": (
        "friend_connection_mutation.create",
        "friend_connection_mutation.accept",
        "friend_connection_mutation.requests_sent.read",
        "friend_connection_mutation.requests_received.read",
        "friend_connection_mutation.connections.read",
        "friend_connection_mutation.bot_detail.read",
        "friend_connection_mutation.visibility.write",
        "friend_connection_mutation.revoke",
        "friend_connection_mutation.register_token.read",
        "friend_connection_mutation.register_bot.create",
        "friend_connection_mutation.legacy_revoke",
        "friend_connection_mutation.station_admission.read",
    ),
    "friend-full-lifecycle": (
        "friend_connection_mutation.create",
        "friend_connection_mutation.accept",
        "friend_connection_mutation.requests_sent.read",
        "friend_connection_mutation.requests_received.read",
        "friend_connection_mutation.requests_all.read",
        "friend_connection_mutation.connections.read",
        "friend_connection_mutation.bot_detail.read",
        "friend_connection_mutation.visibility.write",
        "friend_connection_mutation.register_token.read",
        "friend_connection_mutation.register_bot.create",
        "friend_connection_mutation.legacy_revoke",
        "friend_connection_mutation.station_admission.read",
    ),
    "friend-mutual-auto-approve": (
        "friend_connection_mutation.create",
        "friend_connection_mutation.accept",
        "friend_connection_mutation.requests_sent.read",
        "friend_connection_mutation.requests_received.read",
        "friend_connection_mutation.connections.read",
        "friend_connection_mutation.bot_detail.read",
        "friend_connection_mutation.visibility.write",
        "friend_connection_mutation.register_token.read",
        "friend_connection_mutation.register_bot.create",
        "friend_connection_mutation.station_admission.read",
    ),
    "error-admission-branches": (
        "friend_connection_mutation.create",
        "friend_connection_mutation.accept",
        "friend_connection_mutation.requests_sent.read",
        "friend_connection_mutation.bot_detail.read",
        "friend_connection_mutation.visibility.write",
        "friend_connection_mutation.register_token.read",
        "friend_connection_mutation.register_bot.create",
        "friend_connection_mutation.station_admission.read",
    ),
    "connect-private-discover": (
        "friend_connection_mutation.create",
        "friend_connection_mutation.bot_detail.read",
        "friend_connection_mutation.visibility.write",
        "friend_connection_mutation.discover_denied.read",
        "friend_connection_mutation.register_token.read",
        "friend_connection_mutation.register_bot.create",
        "friend_connection_mutation.station_admission.read",
        "friend_connection_mutation.station_discover_collaborate.read",
        "friend_connection_mutation.station_discover_role_no_org.read",
        "friend_connection_mutation.station_discover_org_no_requester.read",
    ),
    "ensure-bot": (),
    "tc-friend-auth-sync": (),
    "dept-scope-friend-ext": () ,
}

_RESOURCE_DISPOSITIONS = {
    "friend-accept-reject-cancel": "REGISTERED_BOTS_RETAINED",
    "friend-revoke": "REGISTERED_BOT_RETAINED;EDGES_REVOKED;FRESH_MUTUAL_PENDING_RETAINED",
    "friend-full-lifecycle": "REGISTERED_BOT_RETAINED;VISIBILITY_RESTORED_PUBLIC;FRESH_MUTUAL_PENDING_RETAINED",
    "friend-mutual-auto-approve": "REGISTERED_BOT_RETAINED;BOTH_EDGES_RETAINED",
    "error-admission-branches": "REGISTERED_BOT_RETAINED",
    "connect-private-discover": "REGISTERED_BOT_RETAINED;PRIVATE_MEMBER_RESTORED_PUBLIC",
    "ensure-bot": "PREPROD_SERVICE_SCOPE_GAP",
    "tc-friend-auth-sync": "PREPROD_SERVICE_SCOPE_GAP",
    "dept-scope-friend-ext": "PREPROD_SERVICE_SCOPE_GAP",
}

PRODUCT_DEFECTS = {
    "PD-PRIVATE-CREATE-500": {
        "observed": "Gateway private-target create previously returned HTTP 500 code 50000 data.error_code=internal_error.",
        "current_closure": "Gateway now returns the reviewed HTTP 403 code 40300 data.error_code=forbidden denial.",
    },
    "PD-GATEWAY-REVOKE-ASYMMETRY": {
        "observed": "Gateway DELETE uses caller_default_actor, ignores act-as, and returns deleted=false.",
        "station_closure": "Station legacy DELETE with Human Cookie plus owned-Bot Bearer can revoke both edges.",
    },
    "PD-DISCOVER-BRANCH-DRIFT": {
        "role_no_org": "Real station returns 400 invalid_operation with params.message=role_requires_organization_code.",
        "organization_no_requester": "Real station returns 403 forbidden with error=organization discovery requires a bot caller.",
    },
}

DOCUMENTED_GAPS = {
    "GATEWAY_HUMAN_DISCOVER_401": "Gateway human-Cookie bot discovery was historically rejected (401/422); current preprod serves the station /bots/discovery route as a bounded 200 JSON directory, and the case now validates that live directory shape.",
    "PREPROD_SERVICE_SCOPE_GAP": "ensure-bot, TC friend-auth sync, and department-scope extensions need a user-credential/mock-Provider batch unavailable in preprod.",
}


def load_edge_friend_mutation_case_profile(path: Path) -> dict:
    profile = load(path)
    entrypoint = profile.get("entrypoint", {})
    environment = profile.get("environment", {})
    gateway_admitted = (
        entrypoint.get("kind") == "gateway" and environment.get("tier") == "preprod"
    ) or (
        entrypoint.get("kind") == "singlebox" and environment.get("tier") == "local"
    )
    if not gateway_admitted or entrypoint.get("api_face") != "public-v1":
        raise ConfigError(
            "Edge friend-mutation gateway profile must be public-v1 preprod Gateway or local Singlebox")
    if profile.get("relationships", {}).get("friendship") != MUTATION_RELATIONSHIP:
        raise ConfigError(
            "Edge friend-mutation gateway profile requires bounded-owned-bot-mutations admission")
    if not profile.get("browser_origin"):
        raise ConfigError("Edge friend-mutation gateway profile requires browser_origin")
    headers = profile.get("auth", {}).get("header_env", {})
    if "Cookie" not in headers or "Authorization" in headers:
        raise ConfigError(
            "Edge friend-mutation gateway profile must bind only the Human Cookie")
    if not isinstance(profile.get("actors"), dict) or not {"driver", "member"} <= set(profile["actors"]):
        raise ConfigError("Edge friend-mutation gateway profile requires its dedicated actors")
    return profile


def _load_station_profile(path: Path, gateway_profile: dict) -> dict:
    profile = load(path)
    entrypoint = profile.get("entrypoint", {})
    if entrypoint.get("kind") != "bcs-direct":
        raise ConfigError("Edge friend-mutation station profile must use bcs-direct")
    if profile.get("relationships", {}).get("friendship") != MUTATION_RELATIONSHIP:
        raise ConfigError(
            "Edge friend-mutation station profile requires bounded-owned-bot-mutations admission")
    headers = profile.get("auth", {}).get("header_env", {})
    if "Cookie" not in headers or "Authorization" not in headers:
        raise ConfigError(
            "Edge friend-mutation station profile requires Human Cookie and owned-Bot Authorization references")
    if profile.get("actors") != gateway_profile.get("actors"):
        raise ConfigError("Edge friend-mutation profiles must declare identical actors")
    return profile


def _singlebox_closure_gap(execution: object) -> bool:
    """True when every blocking step is a reviewed singlebox-closure gap."""
    gap_steps = [step for step in execution.steps if step.error_gap]
    return bool(gap_steps) and all(
        isinstance(step.error_gap, dict) and step.error_gap.get("singlebox_closure") is True
        for step in gap_steps
    )


def normalize_edge_friend_mutation_case_key(value: str) -> str:
    if value in _CASE_KEY_BY_ID:
        return value
    lowered = value.lower()
    if lowered in _CASE_KEY_BY_ID:
        return lowered
    if value.upper() in CASE_IDS:
        return next(
            key for key, case_id in _CASE_KEY_BY_ID.items() if case_id == value.upper()
        )
    raise ConfigError("Edge friend-mutation case must select one of the nine reviewed cases")


def _environment_slice(profile: dict) -> dict:
    return {
        "tier": profile["environment"]["tier"],
        "id": profile["environment"]["id"],
        "entrypoint_kind": profile["entrypoint"]["kind"],
        "api_face": profile["entrypoint"]["api_face"],
    }


def _fresh_state_dir(path: Path) -> Path:
    requested = Path(path)
    if (
        not requested.is_absolute()
        or requested.is_symlink()
        or requested.exists()
        or not requested.parent.is_dir()
        or requested.parent.is_symlink()
    ):
        raise ConfigError("Edge friend-mutation case requires a fresh private state directory")
    state_dir = requested.resolve()
    if state_dir.is_symlink() or state_dir.exists():
        raise ConfigError("Edge friend-mutation case requires a fresh private state directory")
    state_dir.mkdir(mode=0o700, parents=False)
    return state_dir


def _bounded_error_detail(error: BaseException) -> str | None:
    detail = str(error) or None
    if detail is not None and len(detail) > 800:
        detail = detail[:797] + "..."
    return detail


def _cleanup_counts(raw: dict, expected: int | None = None) -> dict | None:
    """Project strict integer cleanup counters and reject contradictory claims."""
    counts = {}
    for key in _CLEANUP_COUNT_FIELDS:
        if key not in raw:
            continue
        value = raw[key]
        if type(value) is not int or value < 0:
            return None
        counts[key] = value
    attempted = counts.get("attempted_count")
    deleted = counts.get("deleted_count")
    verified = counts.get("verified_count")
    failed = counts.get("failure_count")
    if expected is not None and attempted is not None and attempted != expected:
        return None
    if attempted is not None and deleted is not None and deleted > attempted:
        return None
    if attempted is not None and verified is not None and verified > attempted:
        return None
    if deleted is not None and verified is not None and verified > deleted:
        return None
    if attempted is not None and failed is not None and failed > attempted:
        return None
    return counts


def _cleanup_phases(raw: dict) -> list[str]:
    """Accept only the reviewed constant cleanup-stage labels."""
    value = raw.get("failure_phases")
    if not isinstance(value, (list, tuple)):
        return []
    observed = {item for item in value if isinstance(item, str) and item in _CLEANUP_PHASE_ORDER}
    return [phase for phase in _CLEANUP_PHASE_ORDER if phase in observed]


def _cleanup_blocked_receipt(detail: str, *, counts: dict | None = None,
                             phases: list[str] | None = None,
                             error_type: str = "RunStateError") -> dict:
    receipt = {
        "status": "BLOCKED",
        "operation": "cleanup_registered_bots",
        "disposition": "REGISTERED_BOTS_CLEANUP_UNCONFIRMED",
        "error_type": error_type,
        "error_detail": detail,
    }
    if counts:
        receipt.update(counts)
    if phases is not None:
        receipt["failure_phases"] = phases
    return receipt


def _cleanup_exception_receipt(error: BaseException, expected: int) -> dict:
    """Project only sanitized counts/phases from a cleanup exception."""
    error_type = "RunStateError" if isinstance(error, RunStateError) else type(error).__name__
    if isinstance(error, RunStateError) and error.args == (_CLEANUP_ERROR_DETAIL,):
        detail = _CLEANUP_ERROR_DETAIL
    else:
        detail = _CLEANUP_FAILED_DETAIL
    raw = getattr(error, "cleanup_receipt", None)
    counts = None
    phases = []
    if isinstance(raw, dict):
        counts = _cleanup_counts(raw, expected)
        if counts is None:
            return _cleanup_blocked_receipt(
                "cleanup_registered_bots returned an invalid receipt")
        phases = _cleanup_phases(raw)
    return _cleanup_blocked_receipt(detail, counts=counts, phases=phases, error_type=error_type)


def _project_cleanup_result(result: dict, expected: int) -> dict:
    """Allowlist the adapter receipt so raw errors, IDs and credentials cannot leak."""
    status = result.get("status")
    if not isinstance(status, str) or status not in _CLEANUP_STATUSES:
        return _cleanup_blocked_receipt(
            "cleanup_registered_bots returned an unclassified receipt")
    counts = _cleanup_counts(result, expected)
    if counts is None:
        return _cleanup_blocked_receipt(
            "cleanup_registered_bots returned an invalid receipt")
    phases = _cleanup_phases(result)
    disposition = result.get("disposition")
    if status == "PASS":
        if (result.get("failure_phases") not in (None, [], ())
                or counts.get("failure_count", 0) != 0
                or (expected and (counts.get("failure_count") != 0
                                  or counts.get("attempted_count") != expected
                                  or counts.get("deleted_count") != expected
                                  or counts.get("verified_count") != expected
                                  or disposition != "REGISTERED_BOTS_DELETED_404_VERIFIED"))):
            return _cleanup_blocked_receipt("incomplete Bot cleanup receipt")
        receipt = {
            "status": "PASS",
            "operation": "cleanup_registered_bots",
            "failure_phases": phases,
        }
        if isinstance(disposition, str) and disposition in _CLEANUP_DISPOSITIONS:
            receipt["disposition"] = disposition
        receipt.update(counts)
        return receipt
    return _cleanup_blocked_receipt(
        _CLEANUP_ERROR_DETAIL, counts=counts, phases=phases)


def _cleanup_registered_bots(adapter: object | None) -> dict:
    """Run the adapter-owned Bot cleanup hook and project a sanitized receipt.

    The concrete remote adapter owns the actual friendship/request cleanup and
    station-Bot deletion.  Keeping this hook at the case-run boundary makes it
    unconditional: a PASS, a normal BLOCKED result, an exception, and a
    KeyboardInterrupt all take the same finally path.  Older no-resource test
    doubles do not expose the hook; they are treated as a no-op only when they
    have no registered Bot inventory.  A real adapter with registered Bots but
    no hook is fail-closed.
    """
    if adapter is None:
        return {
            "status": "PASS",
            "operation": "cleanup_registered_bots",
            "disposition": "NOT_REQUIRED",
            "attempted_count": 0,
            "deleted_count": 0,
            "verified_count": 0,
        }

    expected = len(getattr(adapter, "_registered", {}) or {})
    cleanup = getattr(adapter, "cleanup_registered_bots", None)
    if callable(cleanup):
        try:
            result = cleanup()
        except BaseException as error:
            return _cleanup_exception_receipt(error, expected)
        if result is None and not expected:
            return {
                "status": "PASS",
                "operation": "cleanup_registered_bots",
                "disposition": "REGISTERED_BOTS_DELETED_404_VERIFIED",
            }
        if isinstance(result, dict):
            return _project_cleanup_result(result, expected)
        return _cleanup_blocked_receipt(
            "cleanup_registered_bots returned an invalid receipt")

    registered = getattr(adapter, "_registered", None)
    if registered:
        return _cleanup_blocked_receipt(
            "adapter has registered Bots but no cleanup_registered_bots hook")
    return {
        "status": "PASS",
        "operation": "cleanup_registered_bots",
        "disposition": "NOT_REQUIRED",
        "attempted_count": 0,
        "deleted_count": 0,
        "verified_count": 0,
    }


def _blocked_case_snapshot(plan: object, error: BaseException | None) -> dict:
    """Build a bounded case receipt when adapter setup/execution raised early."""
    requirements = getattr(plan, "requirements", ())
    error_type = type(error).__name__ if error is not None else "RunStateError"
    error_detail = _bounded_error_detail(error) if error is not None else "case execution did not produce a result"
    return {
        "case_id": plan.case_id,
        "parent_id": plan.parent_id,
        "status": "BLOCKED",
        "completed_count": 0,
        "total_count": len(requirements),
        "ready_to_execute": False,
        "error_type": error_type,
        "error_detail": error_detail,
        "steps": [
            {
                "requirement_id": requirement.requirement_id,
                "method": requirement.adapter_method,
                "status": "NOT_RUN",
                "data": None,
                "evidence": {},
                "error_type": error_type if index == 0 else None,
                "error_gap": getattr(error, "gap", None) if index == 0 and error is not None else None,
                "error_detail": error_detail if index == 0 else None,
            }
            for index, requirement in enumerate(requirements)
        ],
    }

def dual_edge_friend_mutation_case_run(
    *,
    profile_path: Path,
    station_profile_path: Path,
    case_key: str,
    state_dir: Path,
    run_id: str,
    allow_write: bool,
    confirm_run_id: str,
    registration_guard=None,
) -> dict:
    key = normalize_edge_friend_mutation_case_key(case_key)
    case_id = _CASE_KEY_BY_ID[key]
    run_id = identifier(run_id, "Edge friend-mutation run ID")
    if allow_write is not True or confirm_run_id != run_id:
        raise ConfigError(
            "Edge friend-mutation case requires explicit write permission and exact Run confirmation")
    gateway_profile = load_edge_friend_mutation_case_profile(profile_path)
    station_profile = _load_station_profile(station_profile_path, gateway_profile)
    gateway_digest = fingerprint(gateway_profile)
    station_digest = fingerprint(station_profile)
    artifact = executor_digest()
    plan = edge_friend_mutation_case_plan(case_id)
    requirement_ids = list(plan.requirement_ids)
    public_operations = list(_PUBLIC_OPERATIONS[key])
    planned_disposition = _RESOURCE_DISPOSITIONS[key]
    state_dir = _fresh_state_dir(state_dir)

    profile_file = state_dir / "edge-friend-mutation-profile.json"
    binding_file = state_dir / "edge-friend-mutation-binding.json"
    report_file = state_dir / "edge-friend-mutation-run.json"
    write(profile_file, {
        "schema_version": SCHEMA_VERSION,
        "gateway": gateway_profile,
        "station": station_profile,
    })
    binding = {
        "schema_version": SCHEMA_VERSION,
        "contract": REPORT_CONTRACT,
        "case_id": case_id,
        "parent_id": plan.parent_id,
        "run_id": run_id,
        "profiles": {"gateway_digest": gateway_digest, "station_digest": station_digest},
        "executor_digest": artifact,
        "credential_kind": CREDENTIAL_KIND,
        "planned_resource_disposition": planned_disposition,
        "case_scope": {
            "requirement_ids": requirement_ids,
            "public_operations": public_operations,
        },
        "product_defects": PRODUCT_DEFECTS,
        "documented_gaps": DOCUMENTED_GAPS,
        "state_dir": str(state_dir),
    }
    write(binding_file, binding)
    adapter = None
    execution = None
    primary_error: BaseException | None = None
    cleanup = {
        "status": "BLOCKED",
        "operation": "cleanup_registered_bots",
        "error_type": "RunStateError",
        "error_detail": "cleanup did not run",
    }
    try:
        adapter = RemoteEdgeFriendMutationAdapter(gateway_profile, station_profile)
        if registration_guard is not None:
            adapter.registration_guard = registration_guard
        execution = execute_case(plan, adapter)
    except BaseException as error:
        primary_error = error
    finally:
        cleanup = _cleanup_registered_bots(adapter)

    case_snapshot = execution.snapshot() if execution is not None else _blocked_case_snapshot(plan, primary_error)
    execution_status = execution.status if execution is not None else "BLOCKED"
    execution_success = execution_status == "PASS"
    cleanup_success = cleanup.get("status") == "PASS"
    success = execution_success and cleanup_success
    if success:
        disposition = cleanup["disposition"] if getattr(adapter, "_registered", None) else planned_disposition
    elif execution is not None and _singlebox_closure_gap(execution) and cleanup_success:
        # A case blocked solely by a reviewed, documented preprod service scope
        # gap never mutates the shared fixture; its receipt keeps the planned
        # gap disposition instead of the conservative unknown-mutations label.
        disposition = planned_disposition
    else:
        disposition = _FAILURE_DISPOSITION
    report = {
        "schema_version": SCHEMA_VERSION,
        "contract": REPORT_CONTRACT,
        "case_id": case_id,
        "parent_id": plan.parent_id,
        "run_id": run_id,
        "status": "PASS" if success else "BLOCKED",
        "profiles": {"gateway_digest": gateway_digest, "station_digest": station_digest},
        "executor_digest": artifact,
        "environment": {
            "gateway": _environment_slice(gateway_profile),
            "station": _environment_slice(station_profile),
        },
        "case": case_snapshot,
        "case_scope": {
            "requirement_ids": requirement_ids,
            "public_operations": public_operations,
        },
        "execution": {
            "status": execution_status,
            "completed_count": execution.completed_count if execution is not None else 0,
            "total_count": execution.total_count if execution is not None else len(plan.requirements),
            "error_type": execution.error_type if execution is not None else (type(primary_error).__name__ if primary_error else "RunStateError"),
            "error_detail": execution.error_detail if execution is not None else _bounded_error_detail(primary_error),
        },
        "cleanup": cleanup,
        "credential_kind": CREDENTIAL_KIND,
        "resource_disposition": disposition,
        "remote_validation": "NOT_RUN",
        "grants_release_credit": False,
        "product_defects": PRODUCT_DEFECTS,
        "documented_gaps": DOCUMENTED_GAPS,
        "state_dir": str(state_dir),
    }
    # Binding is evidence as well as an input receipt. Rewrite it after the
    # finally block so cleanup status cannot be lost when a case blocks/fails.
    binding["cleanup"] = cleanup
    binding["resource_disposition"] = disposition
    write(binding_file, binding)

    write(report_file, report)
    if primary_error is not None:
        if isinstance(primary_error, (ConfigError, RunStateError, OSError)):
            raise ConfigError(
                f"Edge friend-mutation case execution is unavailable: {primary_error}") from None
        raise primary_error
    return report
