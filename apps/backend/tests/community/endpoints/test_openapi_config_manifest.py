"""Endpoint-framework coverage for the public config-manifest operations (#1469).

Four routes, exercised through the assembled public app rather than a mocked
router: the real gateway-principal verification, the ownership guard, the
capability resolver, schema validation, and the repository round trip.

"""

from __future__ import annotations

import time

import jwt
import pytest
import yaml
from fastapi.testclient import TestClient

from agentclaw.community.adapters.http.openapi_v1.dependencies import PRINCIPAL_HEADER
from agentclaw.community.core.repository.protocols.bot import (
    BotConfigManifestRepositoryProtocol,
    BotRepository,
)
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.utils.gateway_principal_config import (
    init_principal_verifier_config,
)
from tests.community.factories.access import make_staff_user
from tests.community.factories.bot_collaborator import make_collaborator
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)


_OWNER = "config-manifest-owner"
_BOT_ID = "config-manifest-bot"
_TECLAW_BOT_ID = "config-manifest-teclaw-bot"
_KEY = "config-manifest-framework-signing-key-at-least-32-bytes"

#: A document that exercises the byte-exact round trip: a block scalar whose
#: body carries a quote, a ``$(...)`` and a ``{token}``.
_DOCUMENT = (
    "schema_version: 1\n"
    "manifest:\n"
    "  identity:\n"
    "    - type: SOUL.md\n"
    "      content: |\n"
    "        # Who I am\n"
    "script:\n"
    "  body: |\n"
    "    #!/bin/bash\n"
    "    echo '$(id)' \"EOF\" {token}\n"
)


class _Secret:
    secret_user = "test"
    secret_value = _KEY


class _Resolver:
    def get_secret(self, _secret_name: str) -> _Secret:
        return _Secret()


def _principal(user_id: str = _OWNER) -> str:
    """A gateway-signed principal naming a **user** and no application.

    No ``app`` entry on purpose: that is what makes the caller a human, and a
    human is waved through ``require_granted_own_bot`` because the operation's
    own owner-scoped resolve already refuses a bot that is not theirs.
    """
    now = int(time.time())
    return jwt.encode(
        {
            "iss": "gateway",
            "aud": "backend",
            "iat": now,
            "exp": now + 3600,
            "principals": [
                {
                    "type": "user",
                    "subject": {"id": user_id, "username": f"{user_id}@example.test"},
                }
            ],
        },
        _KEY,
        algorithm="HS256",
    )


_HEADERS = {PRINCIPAL_HEADER: _principal()}
_QUERY = {"user_id": _OWNER}

#: A collaborator holding MEMBER on the owner's bot. These operations are
#: collaborator-scoped — MEMBER to read, ADMIN to write — so this caller is the
#: one that proves the bars are real rather than decorative.
#: Collaboration is a service-bot notion in this codebase, so the shared bot is
#: a service bot; the owner-scoped cases above keep using the personal one.
_SHARED_BOT_ID = "config-manifest-shared-bot"
_MEMBER = "config-manifest-member"
_MEMBER_HEADERS = {PRINCIPAL_HEADER: _principal(_MEMBER)}
#: ``user_id`` is the caller; ``owner_id`` names whose bot is addressed.
_MEMBER_QUERY = {"user_id": _MEMBER, "owner_id": _OWNER}


def _insert_bot(
    world, *, bot_id: str, engine: str = "openclaw", bot_type: str = "personal",
    status: str = "ACTIVE",
) -> None:
    """A bot with **no** binding — PENDING between create and first start.

    Deliberately the supported case: it is exactly when an owner wants to attach
    a manifest, and it keeps these cases free of a device-binding fixture that
    would test the binding lookup rather than this surface.
    """
    world.get(BotRepository).insert(
        {
            "bot_id": bot_id,
            "bot_name": "Config Manifest Bot",
            "owner_id": _OWNER,
            "owner_name": _OWNER,
            "entity_id": _OWNER,
            "entity_type": "staff",
            "creator_id": _OWNER,
            "status": status,
            "active_engine": engine,
            "bot_type": bot_type,
        }
    )


def _seed_bot(world) -> None:
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)
    _insert_bot(world, bot_id=_BOT_ID)


def _seed_teclaw_bot(world) -> None:
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)
    _insert_bot(world, bot_id=_TECLAW_BOT_ID, engine="teclaw")


def _seed_bot_with_manifest(world) -> None:
    _seed_bot(world)
    world.get(BotConfigManifestRepositoryProtocol).upsert(
        env=get_current_env(),
        entity_id=_OWNER,
        bot_id=_BOT_ID,
        document=_DOCUMENT,
        size_bytes=len(_DOCUMENT.encode("utf-8")),
        schema_version=1,
        modifier=_OWNER,
    )


def _seed_member(world) -> None:
    """A shared service bot carrying a manifest, plus a MEMBER collaborator."""
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)
    _insert_bot(world, bot_id=_SHARED_BOT_ID, bot_type="service")
    world.get(BotConfigManifestRepositoryProtocol).upsert(
        env=get_current_env(),
        entity_id=_OWNER,
        bot_id=_SHARED_BOT_ID,
        document=_DOCUMENT,
        size_bytes=len(_DOCUMENT.encode("utf-8")),
        schema_version=1,
        modifier=_OWNER,
    )
    make_staff_user(world, user_id=_MEMBER)
    make_collaborator(
        world,
        bot_id=_SHARED_BOT_ID,
        owner_id=_OWNER,
        user_id=_MEMBER,
        role="member",
        operator_id=_OWNER,
    )


def _seed_no_bot(world) -> None:
    """Only the verifier — the bot deliberately does not exist."""
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)


# ── GET ────────────────────────────────────────────────────────────────────


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/config-manifest",
    scenario="reads_the_stored_document",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID}, query_params=_QUERY, headers=_HEADERS
    ),
    seed=_seed_bot_with_manifest,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "bot_id": _BOT_ID,
                # Byte for byte, quoting and all.
                "document": _DOCUMENT,
                "size_bytes": len(_DOCUMENT.encode("utf-8")),
                "schema_version": 1,
                "updated_by": _OWNER,
            },
        },
    ),
)
def get_config_manifest_ok():
    """The stored document, its size and its author survive the round trip."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/config-manifest",
    scenario="empty_for_a_bot_that_never_had_one",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID}, query_params=_QUERY, headers=_HEADERS
    ),
    seed=_seed_bot,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {"document": "", "size_bytes": 0, "schema_version": None},
        },
    ),
)
def get_config_manifest_absent_is_not_an_error():
    """Absent reads as an empty document. A 404 here would make "has none"
    indistinguishable from "no such bot"."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/config-manifest",
    scenario="unknown_bot",
    input=CaseInput(
        path_params={"bot_id": "no-such-bot"}, query_params=_QUERY, headers=_HEADERS
    ),
    seed=_seed_no_bot,
    expect=ExpectError(status=404, json_contains={"data": None}),
)
def get_config_manifest_unknown_bot():
    """The ownership guard runs before any read."""


# ── PUT ────────────────────────────────────────────────────────────────────


@endpoint_test(
    method="PUT",
    path="/openapi/v1/bots/{bot_id}/config-manifest",
    scenario="stores_the_document",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID},
        query_params=_QUERY,
        headers=_HEADERS,
        json_body={"document": _DOCUMENT},
    ),
    seed=_seed_bot,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "document": _DOCUMENT,
                "size_bytes": len(_DOCUMENT.encode("utf-8")),
                "schema_version": 1,
                # From the principal, never the body.
                "updated_by": _OWNER,
                "warnings": [],
            },
        },
    ),
)
def put_config_manifest_ok():
    """A write validates, stores the caller's bytes, and stamps the actor."""


@endpoint_test(
    method="PUT",
    path="/openapi/v1/bots/{bot_id}/config-manifest",
    scenario="refuses_the_whole_document_and_names_each_reason",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID},
        query_params=_QUERY,
        headers=_HEADERS,
        json_body={
            # Two reasons at once, from two different categories. W9
            # materialised ``cli_tools``, so the unsupported-category half moved
            # to ``engine_config`` — the last construct the surface can express
            # and nothing can apply.
            "document": (
                "schema_version: 1\n"
                "manifest:\n"
                "  engine_config:\n"
                "    config:\n"
                "      model: m\n"
                "  identity:\n"
                "    - type: MEMORY.md\n"
                "      content: \"hi\"\n"
            )
        },
    ),
    seed=_seed_bot,
    expect=ExpectError(
        status=422,
        json_contains={
            "code": 422109,
            "message": "Config manifest is invalid",
            "data": {
                "violations": [
                    {
                        "location": "manifest.engine_config",
                        "code": "unsupported_category",
                    },
                    {
                        "location": "manifest.identity[0].type",
                        "code": "reserved_identity_type",
                    },
                ]
            },
        },
    ),
)
def put_config_manifest_all_or_nothing():
    """Every reason at once, each naming the entry it applies to — and nothing
    stored."""


@endpoint_test(
    method="PUT",
    path="/openapi/v1/bots/{bot_id}/config-manifest",
    scenario="refuses_a_script_on_a_bot_that_cannot_run_one",
    input=CaseInput(
        path_params={"bot_id": _TECLAW_BOT_ID},
        query_params=_QUERY,
        headers=_HEADERS,
        json_body={"document": "schema_version: 1\nscript:\n  body: |\n    echo hi\n"},
    ),
    seed=_seed_teclaw_bot,
    expect=ExpectError(
        status=422,
        json_contains={
            "message": "Config manifest is invalid",
            "data": {"violations": [{"location": "script", "code": "unsupported_script"}]},
        },
    ),
)
def put_config_manifest_unsupported_for_this_bot():
    """A teclaw bot is refused rather than storing a script that never runs."""


# ── DELETE ─────────────────────────────────────────────────────────────────


@endpoint_test(
    method="DELETE",
    path="/openapi/v1/bots/{bot_id}/config-manifest",
    scenario="clears_the_document",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID}, query_params=_QUERY, headers=_HEADERS
    ),
    seed=_seed_bot_with_manifest,
    expect=ExpectSuccess(status=200, json_contains={"data": {"deleted": True}}),
)
def delete_config_manifest_ok():
    """Clearing a stored manifest succeeds."""


@endpoint_test(
    method="DELETE",
    path="/openapi/v1/bots/{bot_id}/config-manifest",
    scenario="is_idempotent",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID}, query_params=_QUERY, headers=_HEADERS
    ),
    seed=_seed_bot,
    expect=ExpectSuccess(status=200, json_contains={"data": {"deleted": True}}),
)
def delete_config_manifest_absent_is_idempotent():
    """Clearing a manifest that was never set is not an error."""


@endpoint_test(
    method="DELETE",
    path="/openapi/v1/bots/{bot_id}/config-manifest",
    scenario="unknown_bot",
    input=CaseInput(
        path_params={"bot_id": "no-such-bot"}, query_params=_QUERY, headers=_HEADERS
    ),
    seed=_seed_no_bot,
    expect=ExpectError(status=404, json_contains={"data": None}),
)
def delete_config_manifest_unknown_bot():
    """Idempotence covers an absent manifest, not an absent bot."""


# ── capabilities ───────────────────────────────────────────────────────────


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/config-manifest/capabilities",
    scenario="answers_per_construct",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID}, query_params=_QUERY, headers=_HEADERS
    ),
    seed=_seed_bot,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "bot_id": _BOT_ID,
                "engine_type": "openclaw",
                "bot_type": "personal",
                "schema_versions": [1],
            },
        },
    ),
)
def get_config_manifest_capabilities_ok():
    """The read path's half of "one function, two entry points"."""


@pytest.mark.parametrize("engine", ["openclaw", "deepseek_harness"])
def test_capabilities_publish_skill_reference_verdicts(app_with_testing_modules, world, engine):
    """Reference support survives the response independently of transport support."""
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)
    _insert_bot(world, bot_id=_BOT_ID, engine=engine)
    client = TestClient(app_with_testing_modules)
    response = client.get(
        f"/openapi/v1/bots/{_BOT_ID}/config-manifest/capabilities",
        params=_QUERY,
        headers=_HEADERS,
    )
    assert response.status_code == 200, response.json()
    data = response.json()["data"]
    assert [row["reference"] for row in data["skill_references"]] == [
        "package", "repo_path", "skill_uuid", "skill_code",
    ]
    assert data["skill_references"][:2] == [
        {"reference": "package", "supported": True, "reason": ""},
        {"reference": "repo_path", "supported": True, "reason": ""},
    ]
    center_supported = engine != "deepseek_harness"
    assert data["skill_references"][2:] == [
        {
            "reference": reference,
            "supported": center_supported,
            "reason": "" if center_supported else "deepseek_harness does not deliver Center skills",
        }
        for reference in ("skill_uuid", "skill_code")
    ]
    categories = {row["name"] for row in data["constructs"] if row["kind"] == "category"}
    assert "capabilities" in categories
    assert not {"skills", "mcp"} & categories
    assert {row["category"] for row in data["source_matrix"]} == categories
    assert any(
        row["category"] == "capabilities" and row["protocol"] == "git" and row["supported"]
        for row in data["source_matrix"]
    )


@pytest.mark.parametrize("reference,value", [
    ("skill_uuid", "12345678-1234-5678-1234-567812345678"),
    ("skill_code", "public-review"),
])
@pytest.mark.parametrize("in_set", [False, True], ids=["direct", "set"])
def test_center_reference_refusals_match_discovery_for_direct_and_sets(
    app_with_testing_modules, world, reference, value, in_set
):
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)
    _insert_bot(world, bot_id=_BOT_ID, engine="deepseek_harness")
    client = TestClient(app_with_testing_modules)
    path = f"/openapi/v1/bots/{_BOT_ID}/config-manifest"
    data = client.get(f"{path}/capabilities", params=_QUERY, headers=_HEADERS).json()["data"]
    verdict = next(row for row in data["skill_references"] if row["reference"] == reference)
    assert verdict["supported"] is False
    skill = {"name": "review", "origin": "center", reference: value}
    target = (
        {"skill_sets": [{"name": "reviewers", "is_active": True, "skills": [skill], "mcp": []}]}
        if in_set else {"skills": [skill]}
    )
    response = client.put(
        path, params=_QUERY, headers=_HEADERS,
        json={"document": yaml.safe_dump({"schema_version": 1, "manifest": {"capabilities": target}})},
    )
    assert response.status_code == 422, response.json()
    violations = response.json()["data"]["violations"]
    assert any(
        row["code"] == "unsupported_skill_reference" and row["message"] == verdict["reason"]
        for row in violations
    ), violations


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/config-manifest/capabilities",
    scenario="unknown_bot",
    input=CaseInput(
        path_params={"bot_id": "no-such-bot"}, query_params=_QUERY, headers=_HEADERS
    ),
    seed=_seed_no_bot,
    expect=ExpectError(status=404, json_contains={"data": None}),
)
def get_config_manifest_capabilities_unknown_bot():
    """Capabilities are a property of a bot the caller can reach."""


# ── collaborator bars ──────────────────────────────────────────────────────


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/config-manifest",
    scenario="a_member_collaborator_can_read_it",
    input=CaseInput(
        path_params={"bot_id": _SHARED_BOT_ID},
        query_params=_MEMBER_QUERY,
        headers=_MEMBER_HEADERS,
    ),
    seed=_seed_member,
    expect=ExpectSuccess(
        status=200, json_contains={"code": 200000, "data": {"document": _DOCUMENT}}
    ),
)
def get_config_manifest_as_member():
    """Reading how a bot is configured is part of working on it, so the read bar
    is MEMBER — the same bar the channels reads take."""


@endpoint_test(
    method="PUT",
    path="/openapi/v1/bots/{bot_id}/config-manifest",
    scenario="a_member_collaborator_cannot_write_it",
    input=CaseInput(
        path_params={"bot_id": _SHARED_BOT_ID},
        query_params=_MEMBER_QUERY,
        headers=_MEMBER_HEADERS,
        json_body={"document": "schema_version: 1\n"},
    ),
    seed=_seed_member,
    expect=ExpectError(status=404, json_contains={"data": None}),
)
def put_config_manifest_as_member_is_refused():
    """Replacing the manifest decides what the bot *is*, so the write bar is
    ADMIN. The refusal is a masked 404, byte-identical to a bot that does not
    exist — anything finer would confirm the bot to a caller who may not reach
    it."""


# ── PUT starts an apply (W8, §2.6) ─────────────────────────────────────────

from agentclaw.community.adapters.http.openapi_v1.bots.config_manifest_support import (  # noqa: E402
    SCRIPT_DELIVERY_NOTE,
)
from agentclaw.community.api.apply_run_service import (  # noqa: E402
    ApplyRunServiceProtocol,
)
from agentclaw.community.core.repository.protocols.bot import (  # noqa: E402
    BotConfigManifestApplyLockRepositoryProtocol,
    BotConfigManifestApplyRepositoryProtocol,
)
from tests.community.framework import bind_overrides  # noqa: E402

#: A document teclaw can carry: identity only, no script.
_IDENTITY_DOCUMENT = (
    "schema_version: 1\nmanifest:\n  identity:\n"
    "    - type: SOUL.md\n      content: '# Who I am'\n"
)


def _the_apply_is_running_and_readable(response, world) -> None:
    from agentclaw.community.core.apply_engine.apply_task import APPLY_TASK_TYPE
    from agentclaw.community.core.repository.protocols.platform import TaskQueueRepositoryProtocol
    from agentclaw.community.core.task_queue.types import DEFAULT_APP, TaskStatus
    data = response.json()["data"]
    assert data["apply"]["result"] == "RUNNING" and data["apply"]["reason"] is None
    apply_id = data["apply"]["apply_id"]
    assert apply_id
    # The id names a real RUNNING record, under the ``put`` trigger.
    latest = world.get(BotConfigManifestApplyRepositoryProtocol).latest(
        env=get_current_env(), entity_id=_OWNER, bot_id=_BOT_ID
    )
    assert latest is not None and latest.apply_id == apply_id
    assert latest.status == "RUNNING" and latest.trigger == "put"
    repo = world.get(TaskQueueRepositoryProtocol)
    tasks = [task for status in TaskStatus for task in repo.list_by_status(
        status=status, env=get_current_env(), app=DEFAULT_APP
    ) if task.task_type == APPLY_TASK_TYPE and task.payload["apply_id"] == apply_id]
    assert len(tasks) == 1
    assert tasks[0].payload["permission_subject"] == _OWNER


@endpoint_test(
    method="PUT",
    path="/openapi/v1/bots/{bot_id}/config-manifest",
    scenario="starts_an_apply_and_notes_the_script",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID}, query_params={**_QUERY, "dry_run": "false"}, headers=_HEADERS,
        json_body={"document": _DOCUMENT},
    ),
    seed=_seed_bot,
    expect=ExpectSuccess(
        status=200,
        json_contains={"code": 200000, "data": {"warnings": [SCRIPT_DELIVERY_NOTE]}},
    ),
    extra_assertions=(_the_apply_is_running_and_readable,),
)
def put_config_manifest_starts_an_apply():
    """Storing starts an apply of the stored document, trigger ``put``, and the
    response carries its id. The document declares a script, so the response
    also says the script takes effect on the next start."""


def _seed_admin(world) -> None:
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)
    _insert_bot(world, bot_id=_SHARED_BOT_ID, bot_type="service")
    make_staff_user(world, user_id=_MEMBER)
    make_collaborator(world, bot_id=_SHARED_BOT_ID, owner_id=_OWNER,
                      user_id=_MEMBER, role="admin", operator_id=_OWNER)


def _collaborator_apply_has_no_permission_subject(response, world) -> None:
    from agentclaw.community.core.apply_engine.apply_task import APPLY_TASK_TYPE
    from agentclaw.community.core.repository.protocols.platform import TaskQueueRepositoryProtocol
    from agentclaw.community.core.task_queue.types import DEFAULT_APP, TaskStatus

    apply_id = response.json()["data"]["apply"]["apply_id"]
    repo = world.get(TaskQueueRepositoryProtocol)
    tasks = [task for status in TaskStatus for task in repo.list_by_status(
        status=status, env=get_current_env(), app=DEFAULT_APP
    ) if task.task_type == APPLY_TASK_TYPE and task.payload["apply_id"] == apply_id]
    assert len(tasks) == 1
    assert tasks[0].payload["permission_subject"] is None


@endpoint_test(
    method="PUT",
    path="/openapi/v1/bots/{bot_id}/config-manifest",
    scenario="collaborator_apply_does_not_select_a_permission_subject",
    input=CaseInput(path_params={"bot_id": _SHARED_BOT_ID}, query_params=_MEMBER_QUERY,
                    headers=_MEMBER_HEADERS, json_body={"document": _DOCUMENT}),
    seed=_seed_admin,
    expect=ExpectSuccess(status=200, json_contains={"code": 200000}),
    extra_assertions=(_collaborator_apply_has_no_permission_subject,),
)
def collaborator_apply_has_no_permission_subject():
    """Bot management rights do not authorize checking another user's MCP access."""


def _seed_bot_with_the_lock_held(world) -> None:
    _seed_bot(world)
    assert world.get(BotConfigManifestApplyLockRepositoryProtocol).acquire(
        env=get_current_env(), entity_id=_OWNER, bot_id=_BOT_ID, holder_user_id="someone-else"
    ) is not None


def _stored_anyway(response, world) -> None:
    record = world.get(BotConfigManifestRepositoryProtocol).get(
        env=get_current_env(), entity_id=_OWNER, bot_id=_BOT_ID
    )
    assert record is not None and record.document == _DOCUMENT


@endpoint_test(
    method="PUT",
    path="/openapi/v1/bots/{bot_id}/config-manifest",
    scenario="a_held_lock_is_not_started_and_the_document_is_still_stored",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID}, query_params=_QUERY, headers=_HEADERS,
        json_body={"document": _DOCUMENT},
    ),
    seed=_seed_bot_with_the_lock_held,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {"apply": {"apply_id": "", "result": "NOT_STARTED", "reason": "apply_in_progress"}},
        },
    ),
    extra_assertions=(_stored_anyway,),
)
def put_config_manifest_while_another_apply_runs():
    """D-8: a PUT that could not start an apply still stores, and says why."""


def _seed_pending_arca_bot(world) -> None:
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)
    _insert_bot(world, bot_id=_BOT_ID, status="PENDING")


def _warns_about_the_container(response, _world) -> None:
    warnings = response.json()["data"]["warnings"]
    assert any(w.startswith("the bot is PENDING") for w in warnings), warnings
    assert any(f"/openapi/v1/bots/{_BOT_ID}/config-manifest/apply" in w for w in warnings)


@endpoint_test(
    method="PUT",
    path="/openapi/v1/bots/{bot_id}/config-manifest",
    scenario="a_pending_arca_bot_is_warned_about_container_bound_categories",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID}, query_params=_QUERY, headers=_HEADERS,
        json_body={"document": _IDENTITY_DOCUMENT},
    ),
    seed=_seed_pending_arca_bot,
    expect=ExpectSuccess(status=200, json_contains={"code": 200000, "data": {"apply": {"result": "RUNNING"}}}),
    extra_assertions=(_warns_about_the_container,),
)
def put_config_manifest_on_a_pending_arca_bot():
    """D-2: the apply starts anyway; the caller is told what will fail and
    which call to make once the bot is up."""


def _seed_pending_teclaw_platform_managed(world) -> None:
    """A PENDING teclaw bot, with the apply service's strategy switched on."""
    from agentclaw.community.core.apply_engine.delivery import (
        DeliveryStrategyFactory,
        EngineFamily,
        PlatformPorts,
        Redeliver,
        TeclawPlatformDelivery,
        family_from_engine_test,
    )
    from agentclaw.community.core.apply_engine.run.service import (
        ApplyRunService,
    )

    init_principal_verifier_config(_Resolver(), "test-key", strict=False)
    _insert_bot(world, bot_id=_TECLAW_BOT_ID, engine="teclaw", status="PENDING")
    applies = bind_overrides(
        world, ApplyRunServiceProtocol, {}, also_bind=(ApplyRunService,)
    )
    # The deployment's mode is read at boot and this container's is DEVICE, so
    # standing in for a platform-managed deployment means rebuilding the seam
    # the way the composition root would have under PLATFORM: the shape that
    # deployment's provider builds, over the store-backed bundle the DI graph
    # already binds whichever mode is set. ARCA's row is carried across
    # untouched.
    arca = applies._strategies.for_family(EngineFamily.ARCA)
    applies._strategies = DeliveryStrategyFactory(
        family_of=family_from_engine_test(lambda engine: engine == "teclaw"),
        strategies={
            EngineFamily.ARCA: arca,
            EngineFamily.TECLAW: TeclawPlatformDelivery(
                ports=world.get(PlatformPorts), redeliver=world.get(Redeliver)
            ),
        },
    )


def _no_container_note(response, _world) -> None:
    assert response.json()["data"]["warnings"] == []


@endpoint_test(
    method="PUT",
    path="/openapi/v1/bots/{bot_id}/config-manifest",
    scenario="a_pending_teclaw_bot_on_the_platform_path_is_not_warned",
    input=CaseInput(
        path_params={"bot_id": _TECLAW_BOT_ID}, query_params=_QUERY, headers=_HEADERS,
        json_body={"document": _IDENTITY_DOCUMENT},
    ),
    seed=_seed_pending_teclaw_platform_managed,
    expect=ExpectSuccess(status=200, json_contains={"code": 200000, "data": {"apply": {"result": "RUNNING"}}}),
    extra_assertions=(_no_container_note,),
)
def put_config_manifest_on_a_pending_teclaw_bot():
    """Nothing needs the container on the platform-managed path, so there is
    nothing to warn about: the apply writes platform state and provisioning
    composes from it."""


# ── POST …/config-manifest/export ──────────────────────────────────────────
#
# Export reads the same bot the group above reads and emits a document instead
# of storing one. It is registered here rather than in a file of its own because
# it is the same surface: one bot, one manifest, read-only vs stored.
#
# The happy case asserts the parts a caller depends on and that the change is
# about: a versioned document, the workspace reference naming the source bot,
# and no task-navigation kind (export is not a clone). The error case is the
# unknown bot, which the addressed-owner resolve refuses before any read.


def _assert_exported_document(response, _world) -> None:
    """The document is a workspace reference, and declares no task navigation.

    The runner passes ``(response, world)`` in that order — ``ExtraAssertion``
    is ``Callable[[Any, Any], None]``, and its two members are positional.

    Asserted here rather than through ``json_contains`` because the document is
    one YAML string: the shape that matters is inside it.
    """
    parsed = yaml.safe_load(response.json()["data"]["document"])
    from_bot = parsed["sources"]["from_bot"]
    assert from_bot == {
        "protocol": "bot",
        "bot_id": _BOT_ID,
        "owner_id": _OWNER,
    }
    assert parsed["manifest"]["resources"][0]["from"] == "from_bot"
    # Export is not a clone: the grant clone must not be here.
    assert "task_nav" not in parsed["manifest"]["bot_config"]
    # The workspace reference is always declared as a gap.
    assert any("workspace is a reference" in w for w in response.json()["data"]["warnings"])


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/config-manifest/export",
    scenario="emits_the_document_describing_the_bot",
    extra_assertions=(_assert_exported_document,),
    input=CaseInput(
        path_params={"bot_id": _BOT_ID},
        query_params=_QUERY,
        headers=_HEADERS,
        json_body={},
    ),
    seed=_seed_bot,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {"bot_id": _BOT_ID},
        },
    ),
)
def export_config_manifest_emits_document():
    """The document is a reference to the source bot, and carries no task_nav."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/config-manifest/export",
    scenario="unknown_bot",
    input=CaseInput(
        path_params={"bot_id": "no-such-bot"},
        query_params=_QUERY,
        headers=_HEADERS,
        json_body={},
    ),
    seed=_seed_no_bot,
    expect=ExpectError(status=404, json_contains={"data": None}),
)
def export_config_manifest_unknown_bot():
    """The addressed-owner resolve runs before any read."""
