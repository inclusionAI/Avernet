"""Namespace invariant: ``/openapi/v1`` holds exactly the declared domains.

The gateway forwards ``/openapi/v1/*`` transparently, so nothing internal may
live under that prefix — every public route must sit under a prefix the
gateway's shipped configuration routes and secures. Those prefixes are the
declared upstream domains (``upstreams.domains`` and ``route_security`` in
``apps/gateway/configs/application.yaml``); a route under
any other ``/openapi/v1`` prefix is a leak, not a new domain, until that
configuration declares it.
"""

from __future__ import annotations

from fastapi import FastAPI

#: The ``/openapi/v1`` prefixes the gateway's shipped configuration declares.
#: Extending this tuple is a contract change: it must land together with the
#: matching gateway domain + route_security entries, never alone.
_DECLARED_PREFIXES = (
    "/openapi/v1/service-envs",
    "/openapi/v1/bots",
    # Governed expert catalogue — declared together with the experts backend
    # domain and tenant-authenticated route_security entries.
    "/openapi/v1/experts",
    # The verified caller's own identity — the one operation whose answer is
    # the user. Declared with its gateway domain + route_security entries.
    "/openapi/v1/org",
    "/openapi/v1/spaces",
    "/openapi/v1/work-orders",
    "/openapi/v1/work-order-notifications",
    "/openapi/v1/org/user",
    # Department directory search — a tenant-wide catalogue read, declared with
    # its own gateway domain + route_security entry.
    "/openapi/v1/org/dept",
    # Agent-swarm compute surface (submit/poll/list/detail/cancel/SSE/report).
    # Declared with its own gateway domain (upstreams.domains.agentswarm →
    # backend, schema bots.openapi.json) + route_security (the top-level
    # /** user:required default — no explicit override).
    "/openapi/v1/agentswarm",
    # Mounted RSI requires the authenticated user on every operation.
    "/openapi/v1/rsi",
    # BCS publish-to-users — the external contract path the gateway's
    # `collaboration-publish` domain routes to the backend (pulled out of the
    # broad collaboration→bcs namespace). Declared with its gateway domain +
    # route_security entry.
    "/openapi/v1/collaboration/bots",
    # Task public surface (execute/dashboard/list) — the external contract path
    # the gateway's `collaboration-tasks` domain routes to the backend (pulled
    # out of the broad collaboration→bcs namespace). Declared with its gateway
    # domain + route_security entry.
    "/openapi/v1/collaboration/tasks",
    # BBS context collaboration protocol P1 (spec §6.1/§14.1): the Collet
    # three-API surface under the singular `task` prefix, served by the
    # backend via the `collaboration-task-context-collab` domain (carved out
    # of the broad collaboration→bcs namespace, same as collaboration-tasks
    # above). route_security inherits the /openapi/v1/collaboration/** rule;
    # the backend enforces the gateway-signed principal itself.
    "/openapi/v1/collaboration/task/context_collab",
    # Tenant source credentials (W3, #1471) ride the `bots` domain — a
    # literal group under /openapi/v1/bots, forward-verified by the same
    # entry, with its own app-required route_security rule (the group no
    # longer needs a dedicated gateway domain).
)


def _public_paths(app: FastAPI) -> list[str]:
    return [p for p in app.openapi().get("paths", {}) if p.startswith("/openapi/v1")]


def _is_declared(path: str) -> bool:
    return any(
        path == prefix or path.startswith(prefix + "/") for prefix in _DECLARED_PREFIXES
    )


def test_no_internal_routes_leak_into_public_namespace(
    app_with_testing_modules: FastAPI,
) -> None:
    offenders = [
        path
        for path in _public_paths(app_with_testing_modules)
        if not _is_declared(path)
    ]
    assert not offenders, (
        f"routes outside the declared gateway domains leaked into the public "
        f"namespace: {offenders}"
    )


def test_public_surface_is_present(app_with_testing_modules: FastAPI) -> None:
    assert _public_paths(app_with_testing_modules), "no /openapi/v1 routes mounted"


def test_service_env_domain_is_declared_in_gateway_configuration():
    """The namespace declaration must correspond to routing and caller policy."""
    from pathlib import Path

    import yaml

    config_path = Path(__file__).resolve().parents[5] / "gateway/configs/application.yaml"
    config = yaml.safe_load(config_path.read_text())["user_config"]
    domain = config["upstreams"]["domains"]["service-envs"]
    assert domain["server"] == "backend"
    assert domain["schema"]["path"] == "schemas/bots.openapi.json"
    assert config["route_security"]["/openapi/v1/service-envs/**"] == {
        "user": "optional", "app": "optional", "bot": "optional",
    }


def test_mounted_rsi_routes_require_a_user_in_gateway_configuration():
    """The RSI domain forwards to Backend with a user principal on all paths."""
    from pathlib import Path

    import yaml

    config_path = Path(__file__).resolve().parents[5] / "gateway/configs/application.yaml"
    config = yaml.safe_load(config_path.read_text())["user_config"]
    domain = config["upstreams"]["domains"]["rsi"]
    assert domain["server"] == "backend"
    assert domain["schema"]["path"] == "schemas/bots.openapi.json"
    assert config["route_security"]["/openapi/v1/rsi/**"] == {"user": "required"}
