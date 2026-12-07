"""Endpoint-framework coverage for the config-manifest apply operations (#1472).

Three routes through the assembled public app rather than a mocked router: the
real gateway-principal verification, the ownership guard, the declared bars, and
the repository round trip.

The engine's own behaviour — convergence, all-or-nothing, overwrite — is proven
in ``tests/community/core/apply_engine/``. What these cover is the
*surface*: the shapes a caller sees, and the two "absent is not an error" rules.
"""

from __future__ import annotations

import hashlib

import io
import json
import tarfile
import time

import jwt
from injector import singleton

from agentclaw.community.adapters.http.openapi_v1.dependencies import PRINCIPAL_HEADER
from agentclaw.community.api.apply_run_service import (
    ApplyRunServiceProtocol,
)
from agentclaw.community.core.apply_engine.apply_task import (
    APPLY_TASK_TYPE,
)
from agentclaw.community.core.repository.protocols.platform import (
    TaskQueueRepositoryProtocol,
)
from agentclaw.community.core.bot_config_manifest.schema.limits import MAX_DOCUMENT_BYTES
from agentclaw.community.core.skill_center.materialization_contract import ValidatedExactSkillPackage
from agentclaw.community.core.skill_center.skill_reference_contract import (
    PublicSkillPreview,
    SkillReferenceServiceProtocol,
)
from agentclaw.community.core.task_queue.types import DEFAULT_APP, TaskStatus
from agentclaw.community.core.repository.protocols.bot import (
    BotConfigManifestApplyLockRepositoryProtocol,
    BotConfigManifestApplyRepositoryProtocol,
    BotConfigManifestRepositoryProtocol,
    BotRepository,
)
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.utils.gateway_principal_config import (
    init_principal_verifier_config,
)
from tests.community.core.apply_engine._fixture_data import build_skill_zip, real_validator
from tests.community.endpoints.manifest_device_seed import (
    seed_empty_identity,
    seed_empty_manifest_device,
    seed_empty_default_scope,
)
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    bind_overrides,
    endpoint_test,
)
from tests.community.framework.device_seams import install_fake_resolver


_OWNER = "manifest-apply-owner"
_BOT_ID = "manifest-apply-bot"
_KEY = "manifest-apply-framework-signing-key-at-least-32-bytes"
_APPLY_ID = "0123456789abcdef0123456789abcdef"

#: Only Script has a nonempty target. The full Manifest also replaces omitted
#: capabilities with empty targets, so the fixture supplies a real Default
#: scope for recording platform-policy exclusions and a reachable test runtime.
_DOCUMENT = 'schema_version: 1\nscript:\n  body: "echo hello"\n'


class _Secret:
    secret_user = "test"
    secret_value = _KEY


class _Resolver:
    def get_secret(self, _secret_name: str) -> _Secret:
        return _Secret()


def _principal(user_id: str = _OWNER) -> str:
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


def _insert_bot(world, *, bot_id: str = _BOT_ID) -> None:
    world.get(BotRepository).insert(
        {
            "bot_id": bot_id,
            "bot_name": "Manifest Apply Bot",
            "owner_id": _OWNER,
            "owner_name": _OWNER,
            "entity_id": _OWNER,
            "entity_type": "staff",
            "creator_id": _OWNER,
            "status": "ACTIVE",
            "active_engine": "openclaw",
            "bot_type": "personal",
        }
    )


def _seed_bot(world) -> None:
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)
    _insert_bot(world)


def _seed_bot_with_manifest(world) -> None:
    seed_empty_manifest_device(world)
    _seed_bot(world)
    seed_empty_default_scope(world, "openclaw")
    install_fake_resolver(world)
    world.get(BotConfigManifestRepositoryProtocol).upsert(
        env=get_current_env(),
        entity_id=_OWNER,
        bot_id=_BOT_ID,
        document=_DOCUMENT,
        size_bytes=len(_DOCUMENT.encode("utf-8")),
        schema_version=1,
        modifier=_OWNER,
    )


def _seed_finished_apply(world) -> None:
    """A bot with one completed apply on record."""
    _seed_bot_with_manifest(world)
    applies = world.get(BotConfigManifestApplyRepositoryProtocol)
    applies.start(
        env=get_current_env(),
        entity_id=_OWNER,
        bot_id=_BOT_ID,
        apply_id=_APPLY_ID,
        trigger="explicit",
        actor=_OWNER,
        report="{}",
    )
    applies.finish(
        env=get_current_env(),
        entity_id=_OWNER,
        bot_id=_BOT_ID,
        apply_id=_APPLY_ID,
        status="SUCCEEDED",
        report=(
            '{"apply_id": "%s", "bot_id": "%s", "trigger": "explicit", '
            '"result": "SUCCEEDED", "started_at": null, "finished_at": null, '
            '"sources": [], '
            '"categories": [{"category": "script", "aborted": false, "removed": []}], '
            '"entries": [{"category": "script", "name": "script", '
            '"action": "created", "error": null, "note": "delivered now"}]}'
        )
        % (_APPLY_ID, _BOT_ID),
    )


def _seed_no_bot(world) -> None:
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)


def _await_the_background_apply(_response, world) -> None:
    """Run the enqueued apply, then assert it finished.

    **The assertion is the point and it has not changed:** a 202 is only worth
    anything if the work behind the handle actually reaches a terminal status.
    What changed is where that work lives. ``POST …/apply`` used to answer 202
    and keep going on a daemon thread, so this helper joined the thread by name;
    applying is now a ``config_manifest.apply`` task, so it drains the queue
    instead — claiming nothing, just running what was enqueued, which is what a
    worker does.

    Draining explicitly rather than starting a worker keeps the case
    deterministic: no polling interval, no lease, and no second thread racing
    the per-test fixture's engine disposal.

    The hazard the thread version documented is simply gone. Disposing a SQLite
    engine under a live apply thread segfaulted the interpreter; nothing runs
    concurrently here any more.
    """
    # Every status, not just PENDING, and the reason is a property of this
    # fixture rather than of the feature: the endpoint test app never runs
    # lifecycle ``bootstrap()``, so *no* task-queue handler is registered in it
    # and its worker retires anything enqueued with "no handler registered".
    # The task row's own verdict is therefore meaningless here; the payload it
    # carries is not. Running that payload is exactly what a worker with the
    # handler registered would do, and it is deterministic — no poll interval,
    # no lease, nothing racing the fixture's engine disposal.
    repo = world.get(TaskQueueRepositoryProtocol)
    enqueued = [
        task
        for status in TaskStatus
        for task in repo.list_by_status(
            status=status, env=get_current_env(), app=DEFAULT_APP
        )
        if task.task_type == APPLY_TASK_TYPE
    ]
    assert enqueued, "the accepted apply enqueued no task"
    for task in enqueued:
        assert task.payload["permission_subject"] == _OWNER
        # The route applies a whole document to a bot that already exists, so it
        # names no phase and the payload says so. A phase here would mean the
        # route had quietly become a creation half and delivered a fraction of
        # what the caller asked for.
        assert "phase" in task.payload, (
            "the payload left out what the apply covers"
        )
        assert task.payload["phase"] is None, (
            "the explicit-apply route reached the service with a phase; it must "
            f"pass none, got {task.payload['phase']!r}"
        )
    apply_service = world.get(ApplyRunServiceProtocol)
    for task in enqueued:
        apply_service.run_apply_task(task.payload)

    record = world.get(BotConfigManifestApplyRepositoryProtocol).latest(
        env=get_current_env(), entity_id=_OWNER, bot_id=_BOT_ID
    )
    assert record is not None, "the accepted apply left no record"
    assert record.status == "SUCCEEDED", record.status


def _seed_bot_with_a_held_lock(world) -> None:
    """A bot whose apply lock is already held by someone else."""
    _seed_bot_with_manifest(world)
    world.get(BotConfigManifestApplyLockRepositoryProtocol).acquire(
        env=get_current_env(),
        entity_id=_OWNER,
        bot_id=_BOT_ID,
        holder_user_id="someone-else",
    )


# ── POST .../apply ─────────────────────────────────────────────────────────


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/config-manifest/apply",
    scenario="accepts_and_returns_an_id_to_poll",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID}, query_params=_QUERY, headers=_HEADERS
    ),
    seed=_seed_bot_with_manifest,
    expect=ExpectSuccess(status=202, json_contains={"code": 200000}),
    extra_assertions=(_await_the_background_apply,),
)
def apply_returns_202_with_a_handle():
    """Apply does not block: it answers 202 with an ``apply_id`` and continues
    in the background. A caller holding an HTTP connection across device I/O —
    and, from W5, network fetching — is a caller timing out."""


def _app_principal() -> str:
    from agentclaw.community.utils.avernet_tenant import DEFAULT_AVERNET_TENANT

    now = int(time.time())
    return jwt.encode({"iss": "gateway", "aud": "backend", "iat": now, "exp": now + 3600,
        "principals": [{"type": "app", "tenant": DEFAULT_AVERNET_TENANT,
                        "app": {"app_id": 701, "app_name": "manifest-test",
                                "owners": _OWNER, "tenant": DEFAULT_AVERNET_TENANT}}]}, _KEY, algorithm="HS256")


def _seed_granted_app(world) -> None:
    from agentclaw.community.api.bot_app_grant_service import BotAppGrantServiceProtocol

    _seed_bot_with_manifest(world)
    world.get(BotAppGrantServiceProtocol).grant(bot_id=_BOT_ID, user_id=_OWNER,
                                               owner_id=_OWNER, app_id=701, app_name="manifest-test")


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/config-manifest/apply",
    scenario="delegated_app_uses_delegating_user_permission_subject",
    input=CaseInput(path_params={"bot_id": _BOT_ID}, query_params=_QUERY,
                    headers={PRINCIPAL_HEADER: _app_principal()}),
    seed=_seed_granted_app,
    expect=ExpectSuccess(status=202, json_contains={"code": 200000}),
    extra_assertions=(_await_the_background_apply,),
)
def delegated_app_apply_selects_permission_subject():
    """A live Bot grant authorizes observation on behalf of its user."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/config-manifest/apply",
    scenario="app_without_delegation_cannot_apply",
    input=CaseInput(path_params={"bot_id": _BOT_ID}, query_params=_QUERY,
                    headers={PRINCIPAL_HEADER: _app_principal()}),
    seed=_seed_bot_with_manifest,
    expect=ExpectError(status=404),
)
def ungranted_app_cannot_apply():
    """Naming a target owner alone does not establish delegation."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/config-manifest/apply",
    scenario="no_stored_manifest_applies_nothing",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID}, query_params=_QUERY, headers=_HEADERS
    ),
    seed=_seed_bot,
    expect=ExpectSuccess(status=202, json_contains={"code": 200000}),
    extra_assertions=(_await_the_background_apply,),
)
def apply_with_no_manifest_is_not_an_error():
    """A bot with no manifest applies nothing and reports nothing applied — the
    same rule that makes an absent manifest read as an empty document."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/config-manifest/apply",
    scenario="dry_run_returns_the_plan",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID},
        query_params={**_QUERY, "dry_run": "true"},
        headers=_HEADERS,
    ),
    seed=_seed_bot_with_manifest,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "bot_id": _BOT_ID,
                # The plan itself, not a handle — a dry run mints no id.
                "apply_id": "",
                "entries": [
                    {
                        "category": "script",
                        "name": "script",
                        "action": "created",
                        "error": None,
                        "note": None,
                    }
                ],
            },
        },
    ),
)
def apply_dry_run_answers_in_the_response():
    """A dry run is synchronous and carries the plan in the body: a preview whose
    answer arrives later by polling is not a preview. It mints no ``apply_id``
    and writes no record."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/config-manifest/apply",
    scenario="unknown_bot",
    input=CaseInput(
        path_params={"bot_id": "no-such-bot"},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_seed_no_bot,
    expect=ExpectError(status=404),
)
def apply_unknown_bot_is_a_404():
    """The ownership guard runs before anything else, as on every route here."""


# ── GET .../last-apply ─────────────────────────────────────────────────────


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/config-manifest/last-apply",
    scenario="empty_for_a_bot_that_never_applied",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID}, query_params=_QUERY, headers=_HEADERS
    ),
    seed=_seed_bot,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {"apply_id": "", "bot_id": _BOT_ID, "entries": []},
        },
    ),
)
def last_apply_absent_is_not_an_error():
    """Never applied reads as an empty report, not a 404 — the same rule the
    manifest's own GET follows: a 404 would make "has never applied"
    indistinguishable from "no such bot"."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/config-manifest/last-apply",
    scenario="returns_the_most_recent_report",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID}, query_params=_QUERY, headers=_HEADERS
    ),
    seed=_seed_finished_apply,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "apply_id": _APPLY_ID,
                "bot_id": _BOT_ID,
                "result": "SUCCEEDED",
            },
        },
    ),
)
def last_apply_returns_the_report():
    """The authoritative answer to "did my manifest take effect?"."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/config-manifest/last-apply",
    scenario="unknown_bot",
    input=CaseInput(
        path_params={"bot_id": "no-such-bot"},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_seed_no_bot,
    expect=ExpectError(status=404),
)
def last_apply_unknown_bot_is_a_404():
    """"Never applied" reading as an empty report does not extend to "no such
    bot". The ownership guard runs first, so the two stay distinguishable — which
    is the whole reason the empty-report rule is safe."""


# ── GET .../applies/{apply_id} ─────────────────────────────────────────────


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/config-manifest/applies/{apply_id}",
    scenario="polls_one_apply_by_id",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID, "apply_id": _APPLY_ID},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_seed_finished_apply,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {"apply_id": _APPLY_ID, "result": "SUCCEEDED"},
        },
    ),
)
def poll_by_id_returns_that_apply():
    """The handle the 202 hands back."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/config-manifest/applies/{apply_id}",
    scenario="an_id_from_another_bot_is_not_found",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID, "apply_id": "ffffffffffffffffffffffffffffffff"},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_seed_finished_apply,
    expect=ExpectSuccess(
        status=200, json_contains={"code": 200000, "data": {"apply_id": ""}}
    ),
)
def poll_by_unknown_id_reads_empty():
    """An ``apply_id`` this bot does not own resolves to nothing.

    The lookup is scoped to the bot key as well as the id, so an id guessed or
    leaked from another bot cannot be read here: the id is a handle for polling,
    never what authorizes the read.
    """

@endpoint_test(
    method="GET",
    path="/openapi/v1/bots/{bot_id}/config-manifest/applies/{apply_id}",
    scenario="unknown_bot",
    input=CaseInput(
        path_params={"bot_id": "no-such-bot", "apply_id": _APPLY_ID},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_seed_no_bot,
    expect=ExpectError(status=404),
)
def poll_by_id_unknown_bot_is_a_404():
    """The guard runs before the id is looked at.

    Worth pinning separately from the unknown-id case above: that one proves an
    id this bot does not own reads empty, and this one proves a *bot* the caller
    does not own is refused outright, rather than leaking the difference between
    "no such bot" and "that bot has no such apply".
    """


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/config-manifest/apply",
    scenario="a_second_apply_while_one_runs_is_a_409",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID}, query_params=_QUERY, headers=_HEADERS
    ),
    seed=_seed_bot_with_a_held_lock,
    expect=ExpectError(status=409),
)
def apply_while_locked_is_a_409():
    """Applies are serialized per bot, and contention is retryable — not a 500.

    The route's own documentation promises this 409, but
    ``ApplyInProgressError`` was not registered in the envelope's error
    map, so ``@envelope_errors`` re-raised it and the caller got a 500. Pinned
    through the assembled app rather than at the service, because the defect was
    entirely in the mapping: the service raised the right exception all along.
    """


# ── the resources category, through the assembled app (W6) ─────────────────


def _tool_archive() -> bytes:
    """A real tar.gz: the W6 unpack path must run against true bytes."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in {"top/a.py": b"x = 1\n", "top/sub/b.py": b"y = 2\n"}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


#: Built **once**. ``tarfile``'s gzip header carries an mtime, so two calls to
#: :func:`_tool_archive` do not produce the same bytes — and the digest below
#: has to be the address of the very bytes the fixture serves.
_TOOL_ARCHIVE = _tool_archive()

#: The archive's real content address. The old fixture stubbed the transport
#: and returned a fixed digest, so the pin in this document was never actually
#: compared. The oss road computes it for real, and a placeholder now fails
#: the entry — correctly.
_TOOL_ARCHIVE_DIGEST = "sha256:" + hashlib.sha256(_TOOL_ARCHIVE).hexdigest()

_RESOURCE_DOCUMENT = (
    "schema_version: 1\n"
    "manifest:\n"
    "  resources:\n"
    "    - path: data/notes/r.md\n"
    "      content: |\n"
    "        # rules\n"
    "    - path: data/tools/\n"
    "      unpack: tar.gz\n"
    "      strip_components: 1\n"
    "      source:\n"
    "        protocol: oss\n"
    "        bucket: mirror\n"
    "        key: tools.tgz\n"
    "        auth: oss-cred\n"
    f"      digest: {_TOOL_ARCHIVE_DIGEST}\n"
    "script:\n"
    '  body: "echo hello"\n'
)


def _seed_bot_with_resource_manifest(world) -> None:
    """A W6 document, applied against stubbed device I/O and fetch.

    The write chain and the fetch funnel are bound over, the same seam
    ``test_openapi_resources.py`` installs: through the assembled app is the
    point, not through a real device or a real mirror.
    """
    seed_empty_identity(world)
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)
    _insert_bot(world)
    seed_empty_default_scope(world, "openclaw")
    install_fake_resolver(world)
    world.get(BotConfigManifestRepositoryProtocol).upsert(
        env=get_current_env(),
        entity_id=_OWNER,
        bot_id=_BOT_ID,
        document=_RESOURCE_DOCUMENT,
        size_bytes=len(_RESOURCE_DOCUMENT.encode("utf-8")),
        schema_version=1,
        modifier=_OWNER,
    )

    from agentclaw.community.core.bot_config_manifest.credentials.service_protocol import (  # noqa: E501
        SourceCredentialServiceProtocol,
    )
    from agentclaw.community.core.services.resource_file_service import (
        ResourceFileService,
    )
    from agentclaw.community.core.bot_config_manifest.fetch.object_store import (
        AliyunObjectStore,
    )
    from tests.community.core.apply_engine._fakes import (
        FakeObjectStore,
    )

    archive = _TOOL_ARCHIVE
    uploads: list[dict] = []
    deletes: list[str] = []

    async def upload_file(_self, **kwargs):
        uploads.append(
            {
                "target_dir": kwargs["target_dir"],
                "filename": kwargs["filename"],
                "data": kwargs["data"],
            }
        )
        return {"path": f"{kwargs['target_dir']}/{kwargs['filename']}"}

    async def delete(_self, **kwargs):
        deletes.append(kwargs["path"])
        return True

    async def exists(_self, **_kwargs):
        return False

    listed: list[int] = []
    clears: list[int] = []

    async def list_entries(_self, **kwargs):
        (listed if kwargs.get("recursive") else clears).append(1)
        return ()

    async def delete_dir(_self, **_kwargs):
        return True

    # The object store is doubled BEFORE the fetch funnel is first resolved:
    # the funnel is a singleton built over whatever store the injector holds
    # at that moment, and a fake bound afterwards would never be consulted.
    objects = FakeObjectStore()
    world.injector.binder.bind(AliyunObjectStore, to=objects, scope=singleton)
    bind_overrides(
        world,
        ResourceFileService,
        {
            "upload_file": upload_file,
            "delete": delete,
            "exists": exists,
            "list_entries": list_entries,
            "delete_dir": delete_dir,
        },
    )
    # The stubs only record; the materialiser under test still decides what
    # to call, so its decisions are visible on the recorders. Function
    # attributes carry the recorders to the assertion — the framework builds
    # a fresh injector per case, so there is no shared fixture to hang
    # them on.
    # Registered last, after the overrides are bound: resolving a service off
    # the injector part-builds the graph, and doing it earlier displaced the
    # apply task handler's registration — the apply then finished PARTIAL for
    # a reason that had nothing to do with the road under test.
    #
    # The credential itself is required because the oss road resolves it
    # before reading anything: the endpoint and the key pair are the
    # credential's, not the document's. That ordering is the point, so the
    # name the manifest cites has to exist even when the read is doubled.
    # The oss road is left REAL up to the wire here — credential resolution,
    # the composed key, the read through the funnel — with only the store
    # itself doubled and the bucket's contents seeded. That is the point of an
    # endpoint test: there is nothing left to stand in for the road, and
    # nothing to stand in with — the funnel's URL transport is gone.
    objects.put("mirror", "tools.tgz", archive)
    world.get(SourceCredentialServiceProtocol).put(
        name="oss-cred",
        credential_type="oss_aksk",
        access_key_id="LTAI5tEndpointTest",
        endpoint="https://objects.example.test",
        region="cn-hangzhou",
        secret="the-secret-half",
        allowed_prefixes=[],
        owner_app_id=1,
        modifier=_OWNER,
    )

    _seed_bot_with_resource_manifest.uploads = uploads
    _seed_bot_with_resource_manifest.deletes = deletes
    _seed_bot_with_resource_manifest.clears = clears


def _resources_reached_the_write_chain(_response, world) -> None:
    """The apply reported per-entry results, and the write chain saw them.

    Joined-first via the same helper as the 202 case, so this asserts only
    what the finished report says: the inline file and both archive members
    created, and the declared tree replaced before its members uploaded.
    """
    record = world.get(BotConfigManifestApplyRepositoryProtocol).latest(
        env=get_current_env(), entity_id=_OWNER, bot_id=_BOT_ID
    )
    assert record is not None and record.status == "SUCCEEDED", record
    report = json.loads(record.report)
    by_entry = {
        (e["category"], e["name"]): e["action"] for e in report["entries"]
    }
    assert by_entry[("resources", "data/notes/r.md")] == "created"
    assert by_entry[("resources", "data/tools/a.py")] == "created"
    assert by_entry[("resources", "data/tools/sub/b.py")] == "created"

    uploads = _seed_bot_with_resource_manifest.uploads
    assert sorted(u["target_dir"] for u in uploads) == ["data/notes", "data/tools", "data/tools/sub"]
    writes = {(u["target_dir"], u["filename"]): u["data"] for u in uploads}
    assert writes == {
        ("data/notes", "r.md"): b"# rules\n",
        ("data/tools", "a.py"): b"x = 1\n",
        ("data/tools/sub", "b.py"): b"y = 2\n",
    }
    # Planning and replacement each read the current workspace root.
    assert len(_seed_bot_with_resource_manifest.clears) == 2
    assert _seed_bot_with_resource_manifest.deletes == []


@endpoint_test(
    method="POST",
    path="/openapi/v1/bots/{bot_id}/config-manifest/apply",
    scenario="applies_the_resources_category",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID}, query_params=_QUERY, headers=_HEADERS
    ),
    seed=_seed_bot_with_resource_manifest,
    expect=ExpectSuccess(status=202, json_contains={"code": 200000}),
    extra_assertions=(_await_the_background_apply, _resources_reached_the_write_chain),
)
def apply_materialises_resources():
    """W6's category, end to end: an inline file entry and an archived
    directory entry converge through the one write chain, each leaving its
    per-entry row in the report."""


_PREVIEW_PATH = "/openapi/v1/bots/{bot_id}/config-manifest"
_PREVIEW_QUERY = {**_QUERY, "dry_run": "true"}
_PUBLIC_SKILL = {"name": "preview-weather", "origin": "center", "skill_code": "preview-weather"}


class _FirstPublicSkill:
    def __init__(self) -> None:
        self.previewed: list[str] = []
        self.prepared: list[PublicSkillPreview] = []

    def preview_public_reference(self, *, scope, skill_code, expected_name) -> PublicSkillPreview:
        self.previewed.append(skill_code)
        assert scope.actor_id == _OWNER
        assert expected_name == "preview-weather"
        package = build_skill_zip(expected_name)
        return PublicSkillPreview(
            skill_code=skill_code,
            skill_uuid="0f08b36f-cf91-4af2-85ca-04c315936f41",
            name=expected_name,
            sc_skill_id=1,
            sc_version_number="1.0.0",
            sc_version_id=2,
            content=ValidatedExactSkillPackage(
                skill_code=skill_code,
                version_number="1.0.0",
                sha256=hashlib.sha256(package).hexdigest(),
                package=real_validator().validate_zip(package),
                metadata_json='{"mcp_dependencies": []}',
                download_size=len(package),
            ),
        )

    def prepare_public_reference(self, *, scope, preview) -> None:
        self.prepared.append(preview)
        raise AssertionError("preview must not prepare a Public skill")


def _seed_first_public_skill(world) -> None:
    _seed_bot_with_a_held_lock(world)
    references = _FirstPublicSkill()
    world.injector.binder.bind(SkillReferenceServiceProtocol, to=references, scope=singleton)


def _assert_preview_preserved_storage(response, world) -> None:
    key = dict(env=get_current_env(), entity_id=_OWNER, bot_id=_BOT_ID)
    stored = world.get(BotConfigManifestRepositoryProtocol).get(**key)
    assert stored is not None and stored.document == _DOCUMENT
    assert world.get(BotConfigManifestApplyRepositoryProtocol).latest(**key) is None


def _assert_first_public_only_previewed(response, world) -> None:
    _assert_preview_preserved_storage(response, world)
    report = response.json()["data"]
    assert not any(entry["category"] == "script" for entry in report["entries"])
    references = world.get(SkillReferenceServiceProtocol)
    assert references.previewed == ["preview-weather"]
    assert references.prepared == []


def _public_preview_input(*, nested: bool) -> CaseInput:
    manifest = {"skills": [_PUBLIC_SKILL]}
    if nested:
        manifest = {"capabilities": manifest}
    return CaseInput(
        path_params={"bot_id": _BOT_ID},
        query_params=_PREVIEW_QUERY,
        headers=_HEADERS,
        json_body={"document": json.dumps({"schema_version": 1, "manifest": manifest})},
    )


_PUBLIC_PREVIEW_RESULT = ExpectSuccess(
    status=200,
    json_contains={
        "data": {
            "bot_id": _BOT_ID,
            "apply_id": "",
            "trigger": "dry_run",
            "entries": [
                {"category": "capabilities", "name": "skills/preview-weather", "action": "created"}
            ],
        }
    },
)


@endpoint_test(
    method="PUT",
    path=_PREVIEW_PATH,
    scenario="previews_first_public_code_from_submitted_capabilities",
    input=_public_preview_input(nested=True),
    seed=_seed_first_public_skill,
    expect=_PUBLIC_PREVIEW_RESULT,
    extra_assertions=(_assert_first_public_only_previewed,),
)
def put_preview_uses_submitted_manifest():
    """A held Apply lock does not block preview or cause it to use the stored script."""


@endpoint_test(
    method="PUT",
    path=_PREVIEW_PATH,
    scenario="previews_legacy_flat_skills",
    input=_public_preview_input(nested=False),
    seed=_seed_first_public_skill,
    expect=_PUBLIC_PREVIEW_RESULT,
    extra_assertions=(_assert_first_public_only_previewed,),
)
def put_preview_accepts_flat_skills():
    """Legacy flat skills compile to the same capability plan."""


@endpoint_test(
    method="PUT",
    path=_PREVIEW_PATH,
    scenario="preview_rejects_over_limit_document",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID},
        query_params=_PREVIEW_QUERY,
        headers=_HEADERS,
        json_body={"document": " " * (MAX_DOCUMENT_BYTES + 1)},
    ),
    seed=_seed_bot_with_manifest,
    expect=ExpectError(status=413),
    extra_assertions=(_assert_preview_preserved_storage,),
)
def put_preview_checks_size_before_compilation():
    """An over-limit request follows the same 413 contract as a save."""


@endpoint_test(
    method="PUT",
    path=_PREVIEW_PATH,
    scenario="preview_refuses_mixed_capabilities",
    input=CaseInput(
        path_params={"bot_id": _BOT_ID},
        query_params=_PREVIEW_QUERY,
        headers=_HEADERS,
        json_body={"document": "schema_version: 1\nmanifest: {capabilities: {}, skills: []}\n"},
    ),
    seed=_seed_bot_with_manifest,
    expect=ExpectError(
        status=422,
        json_contains={"data": {"violations": [{"code": "mixed_capabilities"}]}},
    ),
    extra_assertions=(_assert_preview_preserved_storage,),
)
def put_preview_checks_schema():
    """Refused input keeps the saved document and Apply history intact."""
