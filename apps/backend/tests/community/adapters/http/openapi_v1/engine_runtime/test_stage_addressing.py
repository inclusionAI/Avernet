"""Stage addressing on the engine-runtime surface, behaviour and document.

The behavioural half: the default is the draft byte-for-byte, a named stage
travels to the forward unchanged, a stage a bot cannot have is the one fixed
409, and a value outside the enum never reaches a handler. The document half,
in the shape of ``test_explicit_user_id.py``: ``stage`` is an optional query
parameter on exactly the engine-runtime operations (current and retiring) plus
the five per-bot file operations that address a runtime, and ``owner_id`` on the
engine-runtime ones plus the bot-scoped authorization and skills operations — asserted against the
generated description so a later operation is covered without editing this
file.
"""

from __future__ import annotations

from functools import lru_cache

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute

from tests.community.adapters.http.openapi_v1.conftest import public_document
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.enums import (
    RuntimeStage,
)
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.sessions import (
    router as sessions_router,
)
from agentclaw.community.core.engine_runtime.models import EngineResult

from .conftest import BOT, OWNER, fails, ok


#: The engine-runtime paths, taken from the routers themselves rather than
#: guessed from a segment. Segment-matching was wrong the moment engine config
#: moved to ``/{bot_id}/engine/config``: it sits under the ``engine`` literal by
#: address but is not an engine-runtime operation, takes neither ``owner_id``
#: nor ``stage``, and documents no 501 — so a name test would sweep it in and
#: assert it carries parameters it has no business carrying.
def _engine_runtime_paths() -> frozenset[str]:
    from agentclaw.community.adapters.http.openapi_v1 import _ENGINE_RUNTIME_GROUPS
    from agentclaw.community.adapters.http.openapi_v1.deprecated import (
        ENGINE_RUNTIME_GROUPS as LEGACY_ENGINE_RUNTIME,
    )

    # The retiring addresses are mounted with the same response table and take
    # the same parameters — they are the same operations at a former address —
    # so they belong in this set until they are deleted. Leaving them out would
    # have the test assert they carry neither owner_id nor stage, which is the
    # opposite of the parity this feature promises.
    return frozenset(
        route.path.replace(":path", "")
        for group in [*_ENGINE_RUNTIME_GROUPS, *LEGACY_ENGINE_RUNTIME]
        for route in group.routes
        if isinstance(route, APIRoute)
    )


def _is_engine_runtime(path: str) -> bool:
    """Whether *path* is served by one of the engine-runtime groups."""
    return path in _engine_runtime_paths()


#: The per-bot file operations. They read, search or write files **on** the addressed
#: runtime, so they name one the same way the forwarding groups do — but they
#: are not engine-runtime operations: they carry ``user_id`` rather than
#: ``owner_id``, and engine-config publishes the ordinary error table because it
#: cannot produce the 501 or 504 those groups document.
#:
#: The retiring twins of these operations are deliberately absent. Their contract is
#: frozen, so they must not have grown the parameter — which the exclusivity
#: assertion below is what proves.
_STAGE_ADDRESSED_ELSEWHERE = {
    # File count reads the explicitly selected live runtime.
    ("get", "/openapi/v1/bots/{bot_id}/file-count"),
    ("get", "/openapi/v1/bots"),
    ("get", "/openapi/v1/bots/collaborations"),
    # Release inspection explicitly rejects published stages, never falls back
    # to a draft. Its stage parameter is an intentional additive contract.
    ("get", "/openapi/v1/bots/{bot_id}/engine-version"),
    ("get", "/openapi/v1/bots/{bot_id}/resources"),
    ("get", "/openapi/v1/bots/{bot_id}/resources/search"),
    ("get", "/openapi/v1/bots/{bot_id}/resources/stat"),
    ("post", "/openapi/v1/bots/{bot_id}/resources/upload"),
    ("get", "/openapi/v1/bots/{bot_id}/resources/download"),
    ("get", "/openapi/v1/bots/{bot_id}/resources/download-dir"),
    ("get", "/openapi/v1/bots/{bot_id}/resources/preview"),
    ("post", "/openapi/v1/bots/{bot_id}/resources/mkdir"),
    ("delete", "/openapi/v1/bots/{bot_id}/resources"),
    ("post", "/openapi/v1/bots/{bot_id}/iam-token"),
    ("get", "/openapi/v1/bots/{bot_id}/caller-context"),
    ("get", "/openapi/v1/bots/{bot_id}/engine/config"),
    ("put", "/openapi/v1/bots/{bot_id}/engine/config"),
    ("get", "/openapi/v1/bots/{bot_id}/identity"),
    ("get", "/openapi/v1/bots/{bot_id}/identity/{file_type}"),
    ("put", "/openapi/v1/bots/{bot_id}/identity/{file_type}"),
    # acli CLIs address one runtime of a bot: a service bot's stage, omitted
    # for every other bot (apps/backend/specs/2026-10-21-acli-cli-operations, D7).
    ("get", "/openapi/v1/bots/{bot_id}/clis"),
    ("post", "/openapi/v1/bots/{bot_id}/clis"),
    ("delete", "/openapi/v1/bots/{bot_id}/clis/{cli_code}"),
    ("post", "/openapi/v1/bots/{bot_id}/clis/{cli_code}/retry"),
    ("post", "/openapi/v1/bots/{bot_id}/clis/{cli_code}/install/cancel"),
    ("post", "/openapi/v1/bots/{bot_id}/clis/{cli_code}/uninstall/cancel"),
    ("get", "/openapi/v1/bots/{bot_id}/cli-operations"),
}

#: The other operations that address a bot by ``(owner, bot_id)``.
#:
#: They take ``owner_id`` for the same reason and with the same default — the
#: caller's own bot — because ``bot_id`` alone does not identify one. They do
#: **not** take ``stage``: there is no runtime in question when you are
#: recording who may reach a bot, or listing a bot's stored skills.
_REQUIRED_OWNER_OPERATIONS = {
    ("post", "/openapi/v1/bots/{bot_id}/service-envs/{publication_id}/env-publish"),
}

_OWNER_ADDRESSED_ELSEWHERE = {
    # File count uses the same addressed-Bot locator as the access seam.
    ("get", "/openapi/v1/bots/{bot_id}/file-count"),
    # Next-build rules address the same Bot without selecting a live runtime.
    ("post", "/openapi/v1/bots/{bot_id}/build-ignore"),
    ("post", "/openapi/v1/bots/{bot_id}/publish/precheck"),
    # BCN bindings belong to (owner, bot_id), independently of runtime stage.
    ("get", "/openapi/v1/bots/{bot_id}/channels/bcn-bindings"),
    ("post", "/openapi/v1/bots/{bot_id}/channels/bcn-bindings"),
    ("delete", "/openapi/v1/bots/{bot_id}/channels/bcn-bindings/{binding_id}"),
    # Caller status and recovery name the source owner; recovery is fixed to
    # the authenticated subject's published runtime, without stage selection.
    ("get", "/openapi/v1/bots/{bot_id}/caller-instance/status"),
    ("get", "/openapi/v1/bots/{bot_id}/caller-instance/conversation-status"),
    ("post", "/openapi/v1/bots/{bot_id}/caller-instance/restart"),
    # Service-Bot evaluation addresses a bot by (owner, bot_id), but takes no
    # runtime stage: its records, tasks, and Eval-zone environments are
    # bot/version scoped, not runtime scoped. Every evaluation route
    # intentionally uses the same owner-addressing seam as the
    # collaborator-scoped Workshop groups above.
    ("get", "/openapi/v1/bots/{bot_id}/eval/versions/{bot_version}"),
    ("post", "/openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/simple-cert/precheck"),
    ("post", "/openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/simple-cert/submissions"),
    ("get", "/openapi/v1/bots/{bot_id}/eval/submissions/{submission_id}"),
    ("get", "/openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/history"),
    ("post", "/openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/simple-cert/sync"),
    ("get", "/openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/sample-sets"),
    ("post", "/openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/tasks"),
    ("get", "/openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/tasks/current"),
    ("post", "/openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/environments"),
    ("get", "/openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/environments/current"),
    ("delete", "/openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/environments/current"),
    ("post", "/openapi/v1/bots/{bot_id}/eval/versions/{bot_version}/standard-eval/results"),
    ("post", "/openapi/v1/bots/{bot_id}/iam-token"),
    ("get", "/openapi/v1/bots/{bot_id}/engine-version"),
    ("get", "/openapi/v1/bots/{bot_id}/status"),
    ("post", "/openapi/v1/bots/{bot_id}/activate"),
    ("post", "/openapi/v1/bots/{bot_id}/recycle"),
    ("get", "/openapi/v1/bots/{bot_id}/recycle-operations/{operation_id}"),
    ("get", "/openapi/v1/bots/{bot_id}/caller-context"),
    ("patch", "/openapi/v1/bots/{bot_id}/mcps/{server_code}/call-type"),
    ("get", "/openapi/v1/bots/{bot_id}/mcps/{server_code}/config"),
    ("put", "/openapi/v1/bots/{bot_id}/mcps/{server_code}/config"),
    ("patch", "/openapi/v1/bots/{bot_id}/clis/{cli_code}/call-type"),
    ("get", "/openapi/v1/bots/{bot_id}/clis"),
    ("post", "/openapi/v1/bots/{bot_id}/clis"),
    ("delete", "/openapi/v1/bots/{bot_id}/clis/{cli_code}"),
    ("post", "/openapi/v1/bots/{bot_id}/clis/{cli_code}/retry"),
    ("post", "/openapi/v1/bots/{bot_id}/clis/{cli_code}/install/cancel"),
    ("post", "/openapi/v1/bots/{bot_id}/clis/{cli_code}/uninstall/cancel"),
    ("get", "/openapi/v1/bots/{bot_id}/cli-operations"),
    ("get", "/openapi/v1/bots/{bot_id}/cli-operations/{operation_id}"),
    ("get", "/openapi/v1/bots/{bot_id}/authorized-apps"),
    ("post", "/openapi/v1/bots/{bot_id}/authorized-apps"),
    ("delete", "/openapi/v1/bots/{bot_id}/authorized-apps/{app_id}"),
    # The skills group addresses an owner too, and now says so under the same
    # name as everywhere else — it spelled this owner_entity_id until the
    # bot-first change, which is why it was not in this set before.
    ("get", "/openapi/v1/bots/{bot_id}/skills"),
    ("post", "/openapi/v1/bots/{bot_id}/skills"),
    ("post", "/openapi/v1/bots/{bot_id}/skills/upload-folder"),
    ("get", "/openapi/v1/bots/{bot_id}/skills/{skill_id}/security-observations"),
    (
        "post",
        "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skill-center-references",
    ),
    (
        "get",
        "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skill-center-references",
    ),
    (
        "get",
        "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skill-center-references/{reference_id}",
    ),
    # The config manifest is collaborator-scoped — MEMBER to read, ADMIN to
    # write — so it addresses a bot that may be someone else's, and takes the
    # owner half of ``(owner, bot_id)``. No ``stage``: a manifest is one row per
    # bot, not one per runtime, so there is nothing for the parameter to name.
    ("get", "/openapi/v1/bots/{bot_id}/config-manifest"),
    ("put", "/openapi/v1/bots/{bot_id}/config-manifest"),
    ("delete", "/openapi/v1/bots/{bot_id}/config-manifest"),
    ("get", "/openapi/v1/bots/{bot_id}/config-manifest/capabilities"),
    # Apply and its two reads address the same (owner, bot_id) pair as the
    # document they act on, and take no ``stage`` for the same reason: an
    # apply targets the bot, not one of its runtimes.
    ("post", "/openapi/v1/bots/{bot_id}/config-manifest/apply"),
    ("get", "/openapi/v1/bots/{bot_id}/config-manifest/last-apply"),
    ("get", "/openapi/v1/bots/{bot_id}/config-manifest/applies/{apply_id}"),
    # The genome registry (RSI-03) addresses the same (owner, bot_id) pair as
    # the manifest: a revision belongs to a bot, not to one of its runtimes.
    ("get", "/openapi/v1/bots/{bot_id}/genome/revisions"),
    ("post", "/openapi/v1/bots/{bot_id}/genome/revisions"),
    ("post", "/openapi/v1/bots/{bot_id}/genome/revisions:capture"),
    ("get", "/openapi/v1/bots/{bot_id}/genome/revisions/{rev}/diff"),
    ("get", "/openapi/v1/bots/{bot_id}/genome/revisions/{rev}"),
    ("put", "/openapi/v1/bots/{bot_id}/genome/policy"),
    ("get", "/openapi/v1/bots/{bot_id}/genome/refs"),
    ("put", "/openapi/v1/bots/{bot_id}/genome/refs/draft"),
    ("get", "/openapi/v1/bots/{bot_id}/genome/content/{digest}"),
    ("put", "/openapi/v1/bots/{bot_id}/genome/content"),
    ("post", "/openapi/v1/bots/{bot_id}/genome/promotions"),
    ("get", "/openapi/v1/bots/{bot_id}/genome/promotions"),
    ("get", "/openapi/v1/bots/{bot_id}/genome/promotions/{promotion_id}"),
    # RSI control records address the Bot, not a selected runtime. Baseline
    # initialization and drift inspection use the same optional owner seam.
    ("post", "/openapi/v1/bots/{bot_id}/genome/baseline:initialize"),
    ("get", "/openapi/v1/bots/{bot_id}/genome/drift"),
    ("get", "/openapi/v1/bots/{bot_id}/evolution/bindings"),
    ("put", "/openapi/v1/bots/{bot_id}/evolution/bindings"),
    ("post", "/openapi/v1/bots/{bot_id}/evolution/runs"),
    ("get", "/openapi/v1/bots/{bot_id}/evolution/runs"),
    ("get", "/openapi/v1/bots/{bot_id}/evolution/runs/{run_id}"),
    ("post", "/openapi/v1/bots/{bot_id}/evolution/runs/{run_id}:cancel"),
    ("post", "/openapi/v1/bots/{bot_id}/evolution/runs/{run_id}/review"),
    ("get", "/openapi/v1/bots/{bot_id}/evolution/runs/{run_id}/candidates"),
    ("get", "/openapi/v1/bots/{bot_id}/evolution/runs/{run_id}/evidence"),
    ("get", "/openapi/v1/bots/{bot_id}/evolution/runs/{run_id}/strategy-output"),
    ("get", "/openapi/v1/bots/{bot_id}/evolution/strategies"),
    ("get", "/openapi/v1/bots/{bot_id}/evolution/evaluators"),
    # W9's CLI tools take the config-manifest group's bars, so they address a
    # bot that may be someone else's the same way. No ``stage`` for the same
    # reason: a tool is installed on the bot, not on one of its runtimes — and
    # the platform does not even know which directory it lands in.
    ("post", "/openapi/v1/bots/{bot_id}/cli-tools"),
    ("get", "/openapi/v1/bots/{bot_id}/cli-tools"),
    ("delete", "/openapi/v1/bots/{bot_id}/cli-tools/{name}"),
    # The product chat reads address a bot that may be shared with the acting
    # user, so they take the owner half of ``(owner, bot_id)`` for the same
    # reason and with the same default — the caller's own bot.
    ("get", "/openapi/v1/bots/{bot_id}/chats"),
    ("get", "/openapi/v1/bots/{bot_id}/chats/{trace_id}"),
    ("post", "/openapi/v1/bots/{bot_id}/lifecycle/upgrade"),
    (
        "post",
        "/openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/upgrade",
    ),
    ("get", "/openapi/v1/bots/{bot_id}/lifecycle"),
    ("delete", "/openapi/v1/bots/{bot_id}/lifecycle"),
    ("get", "/openapi/v1/bots/{bot_id}/lifecycle/approval"),
    ("put", "/openapi/v1/bots/{bot_id}/lifecycle/approval"),
    ("post", "/openapi/v1/bots/{bot_id}/lifecycle/advance"),
    ("post", "/openapi/v1/bots/{bot_id}/lifecycle/restart"),
    ("post", "/openapi/v1/bots/{bot_id}/lifecycle/cancel-staging"),
    ("post", "/openapi/v1/bots/{bot_id}/lifecycle/offline"),
    ("post", "/openapi/v1/bots/{bot_id}/lifecycle/retry"),
    ("post", "/openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/devices/retry-failed"),
    ("post", "/openapi/v1/bots/{bot_id}/lifecycle/reset-to-draft"),
    ("post", "/openapi/v1/bots/{bot_id}/lifecycle/scale"),
    ("get", "/openapi/v1/bots/{bot_id}/edit-lock"),
    ("post", "/openapi/v1/bots/{bot_id}/edit-lock"),
    ("delete", "/openapi/v1/bots/{bot_id}/edit-lock"),
    ("post", "/openapi/v1/bots/{bot_id}/edit-lock/steal"),
    ("get", "/openapi/v1/bots/{bot_id}/containers"),
    ("post", "/openapi/v1/bots/{bot_id}/containers/{instance_id}/restart"),
    ("get", "/openapi/v1/bots/{bot_id}/diagnostics/health"),
    ("post", "/openapi/v1/bots/{bot_id}/diagnostics/health-check"),
    ("get", "/openapi/v1/bots/{bot_id}/channels"),
    ("post", "/openapi/v1/bots/{bot_id}/channels"),
    ("get", "/openapi/v1/bots/{bot_id}/channels/{channel_id}"),
    ("patch", "/openapi/v1/bots/{bot_id}/channels/{channel_id}"),
    ("delete", "/openapi/v1/bots/{bot_id}/channels/{channel_id}"),
    ("put", "/openapi/v1/bots/{bot_id}/channels/{channel_id}/status"),
    ("get", "/openapi/v1/bots/{bot_id}/editors"),
    ("post", "/openapi/v1/bots/{bot_id}/editors"),
    ("post", "/openapi/v1/bots/{bot_id}/editor-requests"),
    ("get", "/openapi/v1/bots/{bot_id}/editor-request-policy"),
    ("patch", "/openapi/v1/bots/{bot_id}/editor-request-policy"),
    ("patch", "/openapi/v1/bots/{bot_id}/editors/{editor_id}"),
    ("delete", "/openapi/v1/bots/{bot_id}/editors/{editor_id}"),
    ("delete", "/openapi/v1/bots/{bot_id}/editors/me"),
    ("get", "/openapi/v1/bots/{bot_id}/render-screens"),
    ("post", "/openapi/v1/bots/{bot_id}/render-screens"),
    (
        "patch",
        "/openapi/v1/bots/{bot_id}/render-screens/{render_screen_id}",
    ),
    (
        "delete",
        "/openapi/v1/bots/{bot_id}/render-screens/{render_screen_id}",
    ),
    # Phase-1 Skill controls are all owner-addressed. The Set and MCP routes
    # may operate on a collaborator's Bot, so their caller and target owner
    # cannot be collapsed into one field.
    ("get", "/openapi/v1/bots/{bot_id}/skills/{skill_id}"),
    ("delete", "/openapi/v1/bots/{bot_id}/skills/{skill_id}"),
    ("post", "/openapi/v1/bots/{bot_id}/skills/{skill_id}/activate"),
    ("post", "/openapi/v1/bots/{bot_id}/skills/{skill_id}/deactivate"),
    ("get", "/openapi/v1/bots/{bot_id}/skills/{skill_id}/content"),
    ("get", "/openapi/v1/bots/{bot_id}/skills/{skill_id}/parameters"),
    ("put", "/openapi/v1/bots/{bot_id}/skills/{skill_id}/parameters"),
    ("get", "/openapi/v1/bots/{bot_id}/skill-sets"),
    ("post", "/openapi/v1/bots/{bot_id}/skill-sets"),
    ("get", "/openapi/v1/bots/{bot_id}/skill-sets/resources"),
    ("get", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}"),
    ("put", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}"),
    ("delete", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}"),
    ("post", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/activate"),
    ("post", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/deactivate"),
    # SkillSet membership is configuration scoped by the Bot owner.
    ("get", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/clis"),
    ("put", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/clis/{cli_code}"),
    ("delete", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/clis/{cli_code}"),
    ("get", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills"),
    ("put", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills/{skill_id}"),
    ("delete", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills/{skill_id}"),
    ("get", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcps"),
    ("put", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcps/{server_code}"),
    ("delete", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcps/{server_code}"),
    ("get", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcp-permissions"),
    ("post", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcp-permission-requests"),
    ("get", "/openapi/v1/bots/{bot_id}/mcps"),
    ("post", "/openapi/v1/bots/{bot_id}/mcps/{server_code}/activate"),
    ("post", "/openapi/v1/bots/{bot_id}/mcps/{server_code}/deactivate"),
    # The collaborator-access migration: the identity persona files, the
    # base bot read and restart, the startup script, data-init state and the
    # workspace resources/routines moved off OWNER_SCOPED and took the
    # addressed owner with them. The resources/routines *retiring* addresses
    # stay pinned to the caller and are deliberately absent here.
    ("get", "/openapi/v1/bots/{bot_id}"),
    ("post", "/openapi/v1/bots/{bot_id}/restart"),
    ("get", "/openapi/v1/bots/{bot_id}/identity"),
    ("get", "/openapi/v1/bots/{bot_id}/identity/{file_type}"),
    ("put", "/openapi/v1/bots/{bot_id}/identity/{file_type}"),
    ("get", "/openapi/v1/bots/identity/{bot_id}"),
    ("get", "/openapi/v1/bots/identity/{bot_id}/{file_type}"),
    ("put", "/openapi/v1/bots/identity/{bot_id}/{file_type}"),
    ("get", "/openapi/v1/bots/{bot_id}/startup-script"),
    ("put", "/openapi/v1/bots/{bot_id}/startup-script"),
    ("delete", "/openapi/v1/bots/{bot_id}/startup-script"),
    # Config-manifest export reads a shared bot's configuration on the
    # manifest's own MEMBER bar, so it takes the addressed owner like the
    # routes above rather than deriving one from the caller.
    ("post", "/openapi/v1/bots/{bot_id}/config-manifest/export"),
    ("get", "/openapi/v1/bots/{bot_id}/data-init"),
    ("post", "/openapi/v1/bots/{bot_id}/data-init"),
    ("delete", "/openapi/v1/bots/{bot_id}/resources"),
    ("get", "/openapi/v1/bots/{bot_id}/resources"),
    ("get", "/openapi/v1/bots/{bot_id}/resources/search"),
    ("get", "/openapi/v1/bots/{bot_id}/resources/download"),
    ("get", "/openapi/v1/bots/{bot_id}/resources/download-dir"),
    ("post", "/openapi/v1/bots/{bot_id}/resources/mkdir"),
    ("get", "/openapi/v1/bots/{bot_id}/resources/preview"),
    ("get", "/openapi/v1/bots/{bot_id}/resources/stat"),
    ("post", "/openapi/v1/bots/{bot_id}/resources/upload"),
    ("get", "/openapi/v1/bots/{bot_id}/routines"),
    ("post", "/openapi/v1/bots/{bot_id}/routines"),
    ("delete", "/openapi/v1/bots/{bot_id}/routines/{routine_id}"),
    ("get", "/openapi/v1/bots/{bot_id}/routines/{routine_id}"),
    ("patch", "/openapi/v1/bots/{bot_id}/routines/{routine_id}"),
    ("post", "/openapi/v1/bots/{bot_id}/routines/{routine_id}/run"),
    ("get", "/openapi/v1/bots/{bot_id}/routines/{routine_id}/runs"),
    # BBS Browse-Loop toggle no longer names the owner here: the two addressed-
    # Bot writes (join/cancel a Bot's scheduled forum tour) were unified onto the
    # OPEN / NoCheck tier and now declare the owner with the required
    # ``owner_user_id`` query (a distinct, declared param) rather than the
    # ``owner_id`` seam -- so they stop carrying ``owner_id`` and drop out of
    # this pin (they still carry no ``stage``, since the switch is per-bot, not
    # a runtime). See ``test_explicit_user_id._NO_USER_DIMENSION``.
    # The read-only batched publish progress route addresses its Bot by owner.
    ("get", "/openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/progress"),
    # The success-regret rollback routes address their Bot by owner.
    ("get", "/openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/can-rollback"),
    ("post", "/openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/rollback"),
}


@pytest.fixture
def client(make_client):
    return make_client(sessions_router)


def _base(bot: str = BOT) -> str:
    return f"/openapi/v1/bots/{bot}/sessions"


# ── behaviour ────────────────────────────────────────────────────────────────


def test_the_default_is_the_draft_byte_for_byte(client, relay):
    """A request naming no stage forwards ``stage == "draft"`` — the exact
    behaviour of the surface before stages were addressable."""
    relay.set_bot_type("service")
    ok(client.get(_base()))
    assert [c["stage"] for c in relay.calls] == ["draft"]


#: One representative route per relay-forwarding group — a group whose router
#: gated on the requested stage but forwarded a pasted literal would slip a
#: sessions-only pin.
_GROUP_ROUTES = [
    ("sessions", f"/openapi/v1/bots/{BOT}/sessions"),
    ("engine", f"/openapi/v1/bots/{BOT}/engine/capabilities"),
    ("models", f"/openapi/v1/bots/{BOT}/models"),
    ("nodes", f"/openapi/v1/bots/{BOT}/nodes"),
    ("approvals", f"/openapi/v1/bots/{BOT}/approvals/mode?session_key=k"),
]


@pytest.mark.parametrize(("group", "url"), _GROUP_ROUTES, ids=lambda v: str(v))
@pytest.mark.parametrize("stage", ["verify", "online"])
def test_a_named_stage_travels_to_the_forward_unchanged(
    make_client, relay, group, url, stage
):
    """The stage the gate admitted is the stage the forward addresses, in
    every relay-forwarding group — the relay's required parameter makes an
    *omitted* stage a TypeError, and this pins the value itself."""
    import importlib

    module = importlib.import_module(
        "agentclaw.community.adapters.http.openapi_v1.engine_runtime." + group
    )
    relay.set_bot_type("service")
    relay.results = [
        EngineResult(
            data=[]
            if group == "nodes"
            else {"supported": [], "sessionKey": "k", "mode": "approve", "id": "s"}
        )
    ]
    client = make_client(module.router)
    resp = client.get(url, params={"stage": stage})
    assert resp.status_code == 200, resp.json()
    assert [c["stage"] for c in relay.calls] == [stage]


def test_the_connection_build_receives_the_named_stage(relay):
    """The socket side of the same pin: the router passes the request's stage
    to ``build`` verbatim."""
    from fastapi_injector import attach_injector
    from injector import Injector, Module

    from tests.community.adapters.http.openapi_v1.conftest import (
        user_scoped_client,
    )
    from tests.community.adapters.http.openapi_v1.engine_runtime import (
        test_operator_access as op,
    )
    from agentclaw.community.adapters.http.openapi_v1.dependencies import (
        require_principal,
    )
    from agentclaw.community.adapters.http.openapi_v1.engine_runtime.connection import (
        router as connection_router,
    )
    from agentclaw.community.api.engine_connection_service import (
        EngineConnectionServiceProtocol,
    )
    from agentclaw.community.api.engine_runtime_service import (
        EngineRuntimeRelayProtocol,
    )
    from agentclaw.community.api.expert_chat_service import ExpertChatServiceProtocol
    from agentclaw.community.api.human_bot_friendship_service import (
        HumanBotFriendshipServiceProtocol,
    )
    from tests.community.adapters.http.openapi_v1.engine_runtime.conftest import (
        FakeExpertChat,
        FakeFriendships,
    )

    relay.set_bot_type("service")
    connections = op._Connections(relay)

    class _M(Module):
        def configure(self, binder):
            binder.bind(EngineConnectionServiceProtocol, to=connections)
            binder.bind(EngineRuntimeRelayProtocol, to=relay)
            binder.bind(HumanBotFriendshipServiceProtocol, to=FakeFriendships())
            binder.bind(ExpertChatServiceProtocol, to=FakeExpertChat())

    app = FastAPI()
    app.include_router(connection_router)
    app.dependency_overrides[require_principal] = lambda: {"user_id": OWNER}
    attach_injector(app, Injector([_M()]))
    client = user_scoped_client(app, OWNER)

    resp = client.get(f"/openapi/v1/bots/{BOT}/connection", params={"stage": "online"})
    assert resp.status_code == 200, resp.json()
    assert [b["stage"] for b in connections.builds] == ["online"]


@pytest.mark.parametrize("stage", ["verify", "online"])
def test_a_published_stage_on_a_personal_bot_is_409(client, relay, stage):
    """A personal bot has only its workspace; naming a published stage for
    one answers as a stage with no live runtime — before any forward."""
    body = fails(client.get(_base(), params={"stage": stage}), 409)
    assert body["message"] == "No live runtime at the requested stage"
    assert relay.calls == []


def test_a_stage_outside_the_enum_never_reaches_a_handler(client, relay):
    """``eval`` exists in the publish flow but has no long-lived runtime; it
    is not in the published enum, so validation answers before any code of
    this surface runs."""
    resp = client.get(_base(), params={"stage": "eval"})
    assert resp.status_code == 422
    assert relay.attempts == []


def test_a_dead_stage_is_the_fixed_409(client, relay):
    """When the relay reports the stage not live (nothing validating, nothing
    released), the caller sees one fixed answer, distinguishable from the
    masked 404 and from device-not-ready."""
    from agentclaw.community.core.engine_runtime.errors import (
        EngineStageNotLiveError,
    )

    relay.set_bot_type("service")
    relay.raises = EngineStageNotLiveError("no live verify runtime")
    body = fails(client.get(_base(), params={"stage": "verify"}), 409)
    assert body["message"] == "No live runtime at the requested stage"


# ── the document ─────────────────────────────────────────────────────────────


@lru_cache(maxsize=1)
def _schema() -> dict:
    # Cached: four document tests read the same generated description, and
    # assembling the whole public surface per test quadruples the cost.
    return public_document()


def _operations(schema: dict):
    for path, methods in schema["paths"].items():
        for method, operation in methods.items():
            if method in ("get", "post", "put", "patch", "delete"):
                yield path, method, operation


def _query_params(operation: dict) -> dict[str, dict]:
    return {
        p["name"]: p for p in operation.get("parameters", []) if p.get("in") == "query"
    }


def test_owner_id_and_stage_are_on_exactly_the_engine_runtime_operations():
    schema = _schema()
    engine_runtime, carrying_stage, carrying_owner = [], [], []
    for path, method, operation in _operations(schema):
        params = _query_params(operation)
        if _is_engine_runtime(path):
            engine_runtime.append((method, path))
            assert "owner_id" in params, f"{method.upper()} {path} lacks owner_id"
            assert "stage" in params, f"{method.upper()} {path} lacks stage"
        if "stage" in params:
            carrying_stage.append((method, path))
            assert not params["stage"].get("required", False), path
        if "owner_id" in params:
            carrying_owner.append((method, path))
            # Eval publication explicitly names a resource owner; it does not
            # derive one from the caller as runtime operations do.
            assert params["owner_id"].get("required", False) is (
                (method, path) in _REQUIRED_OWNER_OPERATIONS
            ), path

    # The original 16 operations also answer at their former addresses while
    # callers migrate. The three newly added favorite operations have only
    # their bot-first address; engine restart, default-config and nodes also
    # have no legacy alias. Session File is OpenAPI-only, yielding 28 current
    # + 16 retiring operations.
    # The default-model read shares the existing owner and stage addressing.
    assert len(engine_runtime) == 45
    assert sorted(carrying_stage) == sorted(
        set(engine_runtime) | _STAGE_ADDRESSED_ELSEWHERE
    ), (
        "stage belongs to the engine-runtime operations, Caller preparation, "
        "and the per-bot file operations, and to nothing else by accident — in particular to "
        "no retiring address of those operations, whose contract is frozen"
    )
    assert sorted(carrying_owner) == sorted(
        set(engine_runtime) | _OWNER_ADDRESSED_ELSEWHERE | _REQUIRED_OWNER_OPERATIONS
    ), (
        "owner_id belongs to engine-runtime and the explicitly listed "
        "owner-addressed operations, and to nothing else by accident"
    )


def test_the_stage_enum_publishes_exactly_the_three_runtimes():
    schema = _schema()
    enum = schema["components"]["schemas"]["RuntimeStage"]["enum"]
    assert sorted(enum) == ["draft", "online", "verify"]
    assert [m.value for m in RuntimeStage] == ["draft", "verify", "online"]


def test_neither_parameter_is_ever_a_body_field_or_a_path_segment():
    """Scoped to the engine-runtime operations' request bodies and addresses — a
    future *response* model elsewhere on the surface may legitimately expose
    an ``owner_id`` or ``stage`` field; the placement rule is about where
    these two request parameters travel."""
    schema = _schema()
    components = schema.get("components", {}).get("schemas", {})
    for path, method, operation in _operations(schema):
        if not _is_engine_runtime(path):
            continue
        body = operation.get("requestBody", {})
        ref = (
            body.get("content", {})
            .get("application/json", {})
            .get("schema", {})
            .get("$ref", "")
        )
        if ref:
            model = components.get(ref.rsplit("/", 1)[-1], {})
            for field in model.get("properties", {}) or {}:
                assert field not in ("owner_id", "stage"), (
                    f"{field} is a body field on {method.upper()} {path}"
                )
        assert "{owner_id}" not in path and "{stage}" not in path


def test_friend_user_id_is_optional_and_only_on_human_chat_capable_operations():
    expected = {
        ("post", "/openapi/v1/bots/{bot_id}/iam-token"),
        ("get", "/openapi/v1/bots/{bot_id}/sessions"),
        ("post", "/openapi/v1/bots/{bot_id}/sessions"),
        ("get", "/openapi/v1/bots/{bot_id}/sessions/favorites"),
        ("get", "/openapi/v1/bots/{bot_id}/sessions/{session_id}"),
        ("patch", "/openapi/v1/bots/{bot_id}/sessions/{session_id}"),
        ("delete", "/openapi/v1/bots/{bot_id}/sessions/{session_id}"),
        ("get", "/openapi/v1/bots/{bot_id}/sessions/{session_id}/messages"),
        # Session file operations use the same owned friend-session guard.
        ("get", "/openapi/v1/bots/{bot_id}/sessions/{session_id}/files"),
        ("post", "/openapi/v1/bots/{bot_id}/sessions/{session_id}/files/upload-intents"),
        ("post", "/openapi/v1/bots/{bot_id}/sessions/{session_id}/files/upload-complete"),
        ("get", "/openapi/v1/bots/{bot_id}/sessions/{session_id}/files/{resource_id}/content"),
        ("get", "/openapi/v1/bots/{bot_id}/sessions/{session_id}/files/{resource_id}/materialize-status"),
        ("delete", "/openapi/v1/bots/{bot_id}/sessions/{session_id}/files/{resource_id}"),
        ("delete", "/openapi/v1/bots/{bot_id}/sessions/{session_id}/messages"),
        ("put", "/openapi/v1/bots/{bot_id}/sessions/{session_id}/favorite"),
        ("delete", "/openapi/v1/bots/{bot_id}/sessions/{session_id}/favorite"),
        ("get", "/openapi/v1/bots/{bot_id}/connection"),
        ("get", "/openapi/v1/bots/{bot_id}/models"),
        ("get", "/openapi/v1/bots/{bot_id}/models/{model_id}"),
        # Retiring component-first aliases re-register the same endpoint
        # functions, so the optional selector is visible there as well. Calls
        # that omit it retain their frozen behavior.
        ("get", "/openapi/v1/bots/sessions/{bot_id}"),
        ("post", "/openapi/v1/bots/sessions/{bot_id}"),
        ("get", "/openapi/v1/bots/sessions/{bot_id}/{session_id}"),
        ("patch", "/openapi/v1/bots/sessions/{bot_id}/{session_id}"),
        ("delete", "/openapi/v1/bots/sessions/{bot_id}/{session_id}"),
        ("get", "/openapi/v1/bots/sessions/{bot_id}/{session_id}/messages"),
        ("delete", "/openapi/v1/bots/sessions/{bot_id}/{session_id}/messages"),
        ("get", "/openapi/v1/bots/connection/{bot_id}"),
        ("get", "/openapi/v1/bots/models/{bot_id}"),
        ("get", "/openapi/v1/bots/models/{bot_id}/{model_id}"),
    }
    carrying = set()
    for path, method, operation in _operations(_schema()):
        params = _query_params(operation)
        if "f_user_id" in params:
            assert not params["f_user_id"].get("required", False), path
            carrying.add((method, path))
        assert "/human-chat/" not in path
    assert carrying == expected


def test_the_409_is_documented_on_every_engine_runtime_operation():
    """A regression pin, not an exclusivity claim: 409 is documented
    surface-wide (``ERROR_RESPONSES``), which is what covers the stage
    refusal — this fails only if the engine-runtime groups stop carrying
    it."""
    schema = _schema()
    for path, method, operation in _operations(schema):
        if _is_engine_runtime(path):
            assert "409" in operation.get("responses", {}), (
                f"{method.upper()} {path} does not document 409"
            )
