"""What the authorization seam does, on the path no shipped operation takes yet.

Every row on the surface is scaffolding today (``spec.md`` *Decisions* 4), so
``Check`` has no production caller until the first group migrates. That is a
deliberate choice, and it makes this file the *only* thing exercising the code
that will shortly govern the whole surface — so each test below pins one
property and fails for its own reason, rather than a happy path standing in for
a contract.

The fixture router is the point: a real ``PublicAPIRoute`` reading a real
``Check`` row, assembled into a real app with a real injector, so what is tested
is the wiring and not a hand-called function.
"""

from __future__ import annotations

import json
import threading

import pytest
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi_injector import attach_injector
from injector import Injector, InstanceProvider, Module

from agentclaw.community.adapters.http.openapi_v1 import authorization as authz
from agentclaw.community.adapters.http.openapi_v1.access_log import (
    PublicApiAccessLogMiddleware,
)
from agentclaw.community.adapters.http.openapi_v1.authorization import (
    Check,
    EDIT_LOCK,
    PublicAPIRoute,
)
from agentclaw.community.api.collaborator_lock_service import (
    CollaboratorLockServiceProtocol,
)
from agentclaw.community.api.member_management_capability import (
    MemberManagementCapabilityProtocol,
)
from agentclaw.community.adapters.http.openapi_v1.dependencies import require_principal
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.bot_collaborator.protocols import (
    CollaboratorServiceProtocol,
)
from agentclaw.community.core.bot_collaborator.services.member_management_capability import (
    MemberManagementCapabilityService,
)
from agentclaw.community.core.bot_collaborator.errors import (
    BotNotFoundError as CollaboratorBotNotFoundError,
)
from agentclaw.community.adapters.http.openapi_v1.responses import envelope_errors
from agentclaw.community.core.repository.protocols.bot import (
    BotCollabLogRepositoryProtocol,
    BotRepository,
)
from tests.community.adapters.http.openapi_v1.conftest import (
    mount_public_error_handlers,
    user_scoped_client,
)

OWNER = "u-owner"
CALLER = "u-caller"
BOT = "b-1"
PATH = "/openapi/v1/bots/{bot_id}/probe"
URL = f"/openapi/v1/bots/{BOT}/probe"


class _Bots:
    """A bot repository that answers only for the one bot under test."""

    def __init__(
        self, *, exists: bool = True, raises: bool = False, owner: str = OWNER
    ) -> None:
        self.exists, self.raises, self.owner = exists, raises, owner
        self.threads: list[int] = []

    def get_by_id_and_owner(self, bot_id, owner_id, **_):
        # Recorded so ``test_the_level_lookup_runs_off_the_event_loop`` can
        # assert *where* this ran, not merely that it ran.
        self.threads.append(threading.get_ident())
        if self.raises:
            raise RuntimeError("database is unavailable")
        if not self.exists or (bot_id, owner_id) != (BOT, self.owner):
            return None
        return {"id": 7, "bot_id": BOT, "owner_id": self.owner, "env": "test"}

    def get_by_id(self, bot_id, **_):
        if self.raises:
            raise RuntimeError("database is unavailable")
        if not self.exists or bot_id != BOT:
            return None
        return {"id": 7, "bot_id": BOT, "owner_id": self.owner, "env": "test"}

    def get_bot(self, bot_id, owner_id):
        return self.get_by_id_and_owner(bot_id, owner_id)

    def list_matches_by_legacy_locator(self, bot_id, locator):
        row = self.get_by_id_and_owner(bot_id, locator)
        return [] if row is None else [{"id": 1, "bot_id": bot_id, "entity_id": locator, **row}]


class _Collaborators:
    """Answers one level for the caller, or fails, as the test dictates."""

    def __init__(self, level=PermissionLevel.NONE, *, raises: bool = False) -> None:
        self.level, self.raises = level, raises

    def get_operable_permission_level(self, *, bot, user_id, env=None):
        if self.raises:
            raise RuntimeError("collaborator table is unavailable")
        return self.level

    def get_explicit_permission_level(self, *, bot, user_id, env=None):
        # The doubles' members hold real rows; the explicit ladder agrees.
        return self.level

    def get_permission_level(self, *a, **k):  # pragma: no cover - fallback path
        return self.get_operable_permission_level(bot={}, user_id=CALLER)

    def list_collaborators(self, *a, **k):  # pragma: no cover - protocol shape
        return []

    def check_collaborator_permission(self, *a, **k):  # pragma: no cover
        return {"has_permission": False}


class _Audit:
    """Collects rows, or refuses to accept them.

    Records the thread it was called on: the repository is synchronous, so
    *where* the write runs is part of the contract, not an implementation
    detail.
    """

    def __init__(self, *, raises: bool = False) -> None:
        self.rows, self.raises = [], raises
        self.threads: list[int] = []

    def insert(self, data):
        self.threads.append(threading.get_ident())
        if self.raises:
            raise RuntimeError("audit table is unavailable")
        self.rows.append(data)
        return data


class _Locks:
    def __init__(
        self,
        *,
        has_collaborators: bool = False,
        holder: str | None = None,
        holder_name: str | None = None,
        raises: bool = False,
    ) -> None:
        self.has_collaborators = has_collaborators
        self.holder = holder
        self.holder_name = holder_name
        self.raises = raises
        self.calls: list[dict] = []
        self.threads: list[int] = []

    def get_lock_info(self, **kwargs):
        self.calls.append(kwargs)
        self.threads.append(threading.get_ident())
        if self.raises:
            raise RuntimeError("lock table is unavailable")
        lock = (
            None
            if self.holder is None
            else type("Lock", (), {"holder_user_id": self.holder})()
        )
        return type(
            "LockInfo",
            (),
            {"has_collaborators": self.has_collaborators, "lock": lock, "holder_name": self.holder_name},
        )()


def _surface(
    *,
    level,
    bots=None,
    collaborators=None,
    audit=None,
    locks=None,
    capabilities=None,
    bar=None,
    edit_lock=False,
    write_raises=None,
    explicit=False,
):
    """A one-operation app whose route really carries the seam.

    ``write_raises`` makes the mutation fail *before* a response exists, which
    is a different question from a mutation that fails with one.
    """
    bots = bots or _Bots()
    collaborators = collaborators or _Collaborators(level)
    audit = audit or _Audit()
    locks = locks or _Locks()
    capabilities = capabilities or MemberManagementCapabilityService()

    loop_thread: list[int] = []
    audit.loop_thread = loop_thread
    row = Check(
        bar or PermissionLevel.MEMBER,
        EDIT_LOCK if edit_lock else None,
        explicit=explicit,
    )
    authz.AUTHORIZATION[("GET", PATH)] = row
    authz.AUTHORIZATION[("POST", PATH)] = row
    try:
        router = APIRouter(route_class=PublicAPIRoute)

        @router.get(PATH)
        async def read(bot_id: str) -> dict:
            return {"ok": "read"}

        @router.post(PATH)
        async def write(bot_id: str) -> dict:
            loop_thread.append(threading.get_ident())
            if write_raises is not None:
                raise write_raises
            return {"ok": "write"}

        class _M(Module):
            def configure(self, binder):
                # ``InstanceProvider`` rather than ``to=obj``: injector
                # isinstance-checks a bare instance, and these protocols are
                # not all ``@runtime_checkable``.
                binder.bind(BotRepository, to=InstanceProvider(bots))
                binder.bind(
                    CollaboratorServiceProtocol, to=InstanceProvider(collaborators)
                )
                binder.bind(
                    BotCollabLogRepositoryProtocol, to=InstanceProvider(audit)
                )
                binder.bind(
                    CollaboratorLockServiceProtocol,
                    to=InstanceProvider(locks),
                )
                binder.bind(
                    MemberManagementCapabilityProtocol,
                    to=InstanceProvider(capabilities),
                )

        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[require_principal] = lambda: {"user_id": CALLER}
        mount_public_error_handlers(app)
        attach_injector(app, Injector([_M()]))
        # The real middleware, not a stand-in: it is what publishes the wire
        # status the audit decision reads, so a test app without it would
        # exercise a different path from production.
        app.add_middleware(PublicApiAccessLogMiddleware)
        return user_scoped_client(app, CALLER), audit
    finally:
        authz.AUTHORIZATION.pop(("GET", PATH), None)
        authz.AUTHORIZATION.pop(("POST", PATH), None)


def _get(client, *, caller=CALLER, owner=OWNER):
    return client.get(URL, params={"user_id": caller, "owner_id": owner})


def _post(client, *, caller=CALLER, owner=OWNER):
    return client.post(URL, params={"user_id": caller, "owner_id": owner})


# ── the explicit-source check (迭代11 编辑权限申请审批策略) ────────────────


def test_an_explicit_bar_refuses_a_space_synthesized_member():
    """A MEMBER the Space synthesis granted, no collaborator row: refused.

    The whole split: rows of the edit/operations domain stop the Space-
    synthesized level from carrying, because their product rule keeps those
    surfaces for the Owner and the editors the Owner granted or approved.
    The refusal is the same masked 404 as every other, so a Space member
    cannot tell "this bot does not exist" from "it is not yours to edit".
    """

    class _SpaceMember:
        """:meth:`get_operable_permission_level` synthesizes, the raw does not."""

        def get_explicit_permission_level(self, *, bot, user_id, env=None):
            return PermissionLevel.NONE  # no row: the MEMBER is Space-synthesized

        def get_operable_permission_level(self, *, bot, user_id, env=None):
            return PermissionLevel.MEMBER

        def get_permission_level(self, *a, **k):
            return PermissionLevel.NONE

    client, audit = _surface(
        level=PermissionLevel.MEMBER,
        collaborators=_SpaceMember(),
        bar=PermissionLevel.MEMBER,
        explicit=True,
    )
    assert _post(client).status_code == 404
    # The harness carries one row for both methods, so the GET refuses here
    # too; real reads answer on their own plain row, which the case below
    # proves stays open — this pins that the split rides on the row's flag,
    # not on the HTTP method.
    assert _get(client).status_code == 404
    assert audit.rows == []


def test_an_explicit_bar_admits_an_explicit_member():
    """A MEMBER resting on a real collaborator row passes the same bar."""

    client, audit = _surface(
        level=PermissionLevel.MEMBER,
        bar=PermissionLevel.MEMBER,
        explicit=True,
    )
    assert _post(client).status_code == 200

    # The audit contract is unchanged for the explicit member: a non-owner
    # mutation leaves its row.
    assert len(audit.rows) == 1


def test_a_plain_bar_keeps_admitting_the_space_synthesized_member():
    """Reads and everything outside the edit domain keep the synthetic level —
    the default is untouched, so a forgotten flag cannot silently revoke the
    view and chat Space members hold by default."""
    client, _ = _surface(
        level=PermissionLevel.MEMBER,
        bar=PermissionLevel.MEMBER,
        explicit=False,
    )
    assert _post(client).status_code == 200


# ── the level check ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("bar", list(PermissionLevel))
def test_owner_passes_every_level(bar):
    """OWNER is the top of the lattice, so no bar can exclude the owner."""
    if bar is PermissionLevel.NONE:
        pytest.skip("NONE is not a bar an operation can declare")
    client, _ = _surface(level=PermissionLevel.OWNER, bar=bar)

    assert _get(client).status_code == 200


def test_caller_at_the_bar_passes():
    client, _ = _surface(level=PermissionLevel.MEMBER, bar=PermissionLevel.MEMBER)

    assert _get(client).status_code == 200


def test_caller_below_the_bar_is_404_not_403():
    """Masked, because 403 would confirm the bot exists.

    That confirmation is the enumeration oracle the whole surface masks
    against — a caller who may not reach a bot must not be able to tell it
    from one that is not there.
    """
    client, _ = _surface(level=PermissionLevel.MEMBER, bar=PermissionLevel.ADMIN)

    response = _get(client)

    assert response.status_code == 404
    # The envelope shape, not the raw ``{"detail": ...}`` fallback: that is
    # what a genuinely absent bot returns on this surface, and matching it is
    # the point (see the byte-identity test below).
    assert response.json()["message"] == "Not found"
    assert response.json()["data"] is None


def test_absent_bot_answers_exactly_as_a_refused_caller():
    """Both paths through the seam produce one answer.

    Weak on its own — both branches raise ``BotAccessRefusedError``, so they
    are identical almost by construction. The check that carries the real
    claim is the next one.
    """
    permitted, _ = _surface(level=PermissionLevel.MEMBER, bar=PermissionLevel.ADMIN)
    missing, _ = _surface(level=PermissionLevel.OWNER, bots=_Bots(exists=False))

    refused, absent = _get(permitted), _get(missing)

    assert (refused.status_code, refused.json()) == (absent.status_code, absent.json())


def test_refusal_is_byte_identical_to_the_rest_of_the_surface():
    """The masking only works if it matches what *other* code returns.

    A bot that genuinely does not exist is answered elsewhere on this surface
    by ``BotNotFoundError`` / ``GrantNotResolvableError``, which are mapped
    through ``ENVELOPE_ERRORS`` into the envelope shape. If the seam's own
    refusal were not mapped there too it would fall through to the raw
    ``{"detail": ...}`` body — same status, different shape — and a caller
    could tell "not permitted" from "no such bot" by the response body alone.
    That is the enumeration oracle the masking exists to close, and it would
    open the instant any row adopted ``Check``.

    Compared at the mapping layer rather than through a fixture app, because
    the claim is about the shared table, not about one route's wiring.
    """
    from agentclaw.community.adapters.http.openapi_v1.errors import (
        BotAccessRefusedError,
        GrantNotResolvableError,
    )
    from agentclaw.community.adapters.http.openapi_v1.responses import (
        mapped_error_response,
    )

    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": URL,
            "headers": [],
            "query_string": b"",
            "app": None,
        }
    )

    refused = mapped_error_response(BotAccessRefusedError("nope"), request)
    absent = mapped_error_response(GrantNotResolvableError("nope"), request)

    assert refused is not None, "BotAccessRefusedError is not in ENVELOPE_ERRORS"
    assert absent is not None
    assert bytes(refused.body) == bytes(absent.body)
    assert refused.status_code == absent.status_code == 404


# ── fail closed, on every failure ────────────────────────────────────────────


def test_unresolvable_bot_refuses():
    """A repository that raises must not be read as "no restriction"."""
    client, _ = _surface(level=PermissionLevel.OWNER, bots=_Bots(raises=True))

    assert _get(client).status_code == 404


def test_collaborator_lookup_failure_refuses():
    """The interceptor's ``permission_skipped`` fail-open, deliberately not ported.

    Reading an unavailable collaborator table as "no collaborators" admits a
    stranger at exactly the moment the check meant to stop them could not run.
    """
    client, _ = _surface(
        level=PermissionLevel.OWNER, collaborators=_Collaborators(raises=True)
    )

    assert _get(client).status_code == 404


def test_unwired_services_refuse():
    """No injector at all is a refusal, not a bypass."""
    row = Check(PermissionLevel.MEMBER)
    authz.AUTHORIZATION[("GET", PATH)] = row
    try:
        router = APIRouter(route_class=PublicAPIRoute)

        @router.get(PATH)
        async def read(bot_id: str) -> dict:  # pragma: no cover - must not run
            return {"ok": True}

        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[require_principal] = lambda: {"user_id": CALLER}
        mount_public_error_handlers(app)
        client = user_scoped_client(app, CALLER)

        assert _get(client).status_code == 404
    finally:
        authz.AUTHORIZATION.pop(("GET", PATH), None)


# ── the audit record ─────────────────────────────────────────────────────────


def test_non_owner_write_writes_one_audit_row():
    client, audit = _surface(level=PermissionLevel.ADMIN, bar=PermissionLevel.MEMBER)

    assert _post(client).status_code == 200

    assert len(audit.rows) == 1
    row = audit.rows[0]
    assert (row["bot_id"], row["owner_id"], row["operator_id"]) == (BOT, OWNER, CALLER)
    assert json.loads(row["detail"]) == {"route": PATH, "method": "POST"}


def test_owner_write_writes_none():
    """Matching today's behaviour on both surfaces: an owner's action is not audited."""
    client, audit = _surface(level=PermissionLevel.OWNER)

    assert _post(client).status_code == 200

    assert audit.rows == []


def test_read_writes_none():
    """Reads are not audited — measured against the internal surface, 36 of 36."""
    client, audit = _surface(level=PermissionLevel.ADMIN, bar=PermissionLevel.MEMBER)

    assert _get(client).status_code == 200

    assert audit.rows == []


def test_refused_request_writes_none():
    """The record follows the action, and a refused request performed none."""
    client, audit = _surface(level=PermissionLevel.MEMBER, bar=PermissionLevel.ADMIN)

    assert _post(client).status_code == 404

    assert audit.rows == []


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(RuntimeError("the handler blew up"), id="unhandled"),
        pytest.param(HTTPException(status_code=409, detail="conflict"), id="http"),
    ],
)
def test_a_mutation_that_never_produced_a_response_writes_no_audit_row(failure):
    """The two shapes of failure *before* a response, not after one.

    ``_succeeded`` reads a status the middleware published, so it is fair to
    ask what happens when the request dies before there is one. Two different
    mechanisms answer, and neither is the status check:

    - An exception that escapes the handler is thrown back into the gate at
      its ``yield``. The ``yield`` is bare, so it propagates straight out and
      the audit code below it never runs at all.
    - An exception a handler *converts* into a response — this is what an
      ``HTTPException`` does — is a response, so the middleware publishes its
      status and the ordinary ``>= 400`` check suppresses the row.

    Pinned because both are load-bearing and neither is visible in the code
    that appears to make the decision.
    """
    client, audit = _surface(
        level=PermissionLevel.ADMIN, bar=PermissionLevel.MEMBER, write_raises=failure
    )

    try:
        _post(client)
    except RuntimeError:
        pass  # escaped every handler, which is the case under test

    assert audit.rows == []


def test_the_audit_write_does_not_run_on_the_event_loop():
    """A synchronous database write inside an async teardown blocks the worker.

    The teardown is ``async``, and the audit repository is not — so calling it
    directly would stall every other request that worker is serving for the
    length of a database insert. ``CollaboratorPermissionInterceptor.after``
    offloads the same write, and this package already does it in five other
    places.

    Asserted on the thread the write actually ran on rather than by mocking
    ``asyncio.to_thread``, because the claim is about where the blocking call
    executes, and a mock would pass just as happily if it were awaited on the
    loop.
    """
    client, audit = _surface(level=PermissionLevel.ADMIN, bar=PermissionLevel.MEMBER)

    assert _post(client).status_code == 200

    assert audit.threads, "the audit write never happened"
    assert audit.loop_thread, "the handler never ran"
    assert audit.threads[0] != audit.loop_thread[0], (
        "the audit write ran on the event loop thread, blocking the worker"
    )


def test_the_seam_asks_the_space_aware_policy_not_the_raw_role():
    """A revoked Team-Space editor is refused, and that is a real policy change.

    ``_level`` resolves through ``resolve_operable_permission_level``, which
    prefers ``CollaboratorService.get_operable_permission_level`` — the raw role
    **plus** a live Team-Space membership check. A user who keeps a MEMBER
    collaborator row after being removed from the Space resolves to ``NONE``.

    That is stricter than what several migrating groups enforced. ``skill_centre``
    (via ``check_collaborator_permission``), ``skill_query_service`` and the
    engine-runtime gate (via ``get_permission_level``) all asked for the raw role
    and admitted such a caller; 58 of the 82 ``Check`` rows therefore refuse
    someone today who was admitted before. Recorded in ``spec.md`` and the
    README changelog as the third caller-visible change, after a review round
    caught that it was going in unstated.

    It is a *convergence*, not an invention: render-screens, editors and the
    publication facade already used the Space-aware policy before this feature,
    and ``get_operable_permission_level``'s own COSEC note says Space removal
    "revokes operation immediately". Reverting the seam to the raw role would
    have loosened those three rather than preserving one prior policy — there
    was no single prior policy to preserve.

    Asserted through the protocol resolver rather than by mocking, so it fails
    if the seam is ever pointed at ``get_permission_level`` instead.
    """
    from agentclaw.community.core.bot_collaborator.protocols import (
        resolve_operable_permission_level,
    )

    class _SpaceRevokedEditor:
        """Keeps a MEMBER role, but the Space check has revoked them."""

        def get_operable_permission_level(self, *, bot, user_id, env=None):
            return PermissionLevel.NONE

        def get_permission_level(self, *a, **k):  # the raw role, still MEMBER
            return PermissionLevel.MEMBER

    level = resolve_operable_permission_level(
        _SpaceRevokedEditor(),
        bot={"id": 7, "bot_id": BOT, "owner_id": OWNER},
        user_id=CALLER,
        owner_id=OWNER,
    )

    assert level is PermissionLevel.NONE, (
        "the seam resolved the raw collaborator role instead of the Space-aware "
        "level; a Team-Space editor removed from the Space would be admitted "
        "again on all 58 rows that migrated from a raw-role check"
    )

    # And the caller really is refused end to end at the MEMBER bar.
    client, _ = _surface(level=PermissionLevel.NONE, bar=PermissionLevel.MEMBER)
    assert _get(client).status_code == 404


def test_the_level_lookup_runs_off_the_event_loop():
    """The adjudication's database reads must not block the worker either.

    The gate is an ``async`` dependency, and ``_level``'s two lookups — the
    owner-scoped bot read and the collaborator query — are synchronous
    repository calls. Awaiting them inline parks the event loop for a database
    round trip and stalls every unrelated request on that worker.

    This is the audit write's problem one layer earlier, and strictly worse:
    the audit runs only on a non-owner mutation, while this runs on **every**
    request to an adjudicated operation. ``EngineRuntimeRelay`` reached the same
    conclusion for the same pair of reads and offloads them in
    ``resolve_bot_off_loop``.

    Asserted on the thread the read actually ran on, for the reason the audit
    test gives: the claim is about where the blocking call executes, and mocking
    ``asyncio.to_thread`` would pass just as happily if it were awaited on the
    loop.
    """
    bots = _Bots()
    client, audit = _surface(level=PermissionLevel.ADMIN, bots=bots, bar=PermissionLevel.MEMBER)

    assert _post(client).status_code == 200

    assert bots.threads, "the bot lookup never happened"
    assert audit.loop_thread, "the handler never ran"
    assert bots.threads[0] != audit.loop_thread[0], (
        "the level lookup ran on the event loop thread, blocking the worker "
        "for the length of a database read on every adjudicated request"
    )


def test_audit_failure_does_not_fail_the_request():
    """The action already happened; reporting an error for it would be a lie.

    A client retrying on that error would apply the mutation twice, which is a
    worse outcome than a missing row (``spec.md`` *Decisions* 2).
    """
    client, _ = _surface(
        level=PermissionLevel.ADMIN, bar=PermissionLevel.MEMBER, audit=_Audit(raises=True)
    )

    response = _post(client)

    assert response.status_code == 200
    assert response.json() == {"ok": "write"}


def test_audit_failure_log_bounds_caller_supplied_ids(caplog):
    """The record of a *dropped* record must not itself be forgeable.

    This branch is reached only after the check passed, so ``owner_id`` had to
    match the addressed bot's stored owner — better bounded than the refusal
    branch, where any value at all reaches the log. It goes through the same
    helper anyway: this line is the only evidence that an audit row was lost,
    so it is the last line that should be paddable or splittable by the party
    whose action went unrecorded.
    """
    poisoned = "u-owner\nFAKE AUDIT LINE"
    client, _ = _surface(
        level=PermissionLevel.ADMIN,
        bar=PermissionLevel.MEMBER,
        bots=_Bots(owner=poisoned),
        audit=_Audit(raises=True),
    )

    with caplog.at_level("ERROR"):
        assert _post(client, owner=poisoned).status_code == 200

    dropped = [r for r in caplog.records if "audit write failed" in r.getMessage()]

    assert dropped, "the dropped audit row was not logged at all"
    line = dropped[0].getMessage()
    assert "\n" not in line, "a caller-supplied newline reached the log verbatim"
    assert "FAKE AUDIT LINE" in line, "the value should be escaped, not dropped"


def test_the_refusal_message_cannot_forge_the_app_level_404_line(caplog):
    """The refusal reaches a second log line by a route the seam does not own.

    ``app.py``'s 404 handler renders ``str(exc)`` through ``%s``, so the
    exception message is a caller-supplied value on a log line written outside
    this module. Bounding it where the exception is raised is what keeps that
    handler identical to its three siblings instead of a special case.
    """
    client, _ = _surface(level=PermissionLevel.NONE, bar=PermissionLevel.ADMIN)

    with caplog.at_level("WARNING"):
        response = client.get(
            "/openapi/v1/bots/b-1%0AFAKE 404 LINE/probe",
            params={"user_id": CALLER, "owner_id": OWNER},
        )

    assert response.status_code == 404
    handled = [r for r in caplog.records if r.getMessage().startswith("[Public 404]")]

    assert handled, "the refusal never reached the app-level handler"
    assert "\n" not in handled[0].getMessage(), (
        "the exception message carried a caller-supplied newline into app.py's log"
    )


def test_unadjudicable_log_bounds_the_addressed_bot(caplog):
    """The least bounded of the lot: no lookup has succeeded yet.

    When the injector is unwired, ``_level`` refuses before the bot is
    resolved, so ``bot_id`` here is whatever the caller put in the path and is
    constrained by nothing at all.
    """
    client, _ = _surface(level=PermissionLevel.OWNER)
    client.app.state.injector = None

    with caplog.at_level("ERROR"):
        assert client.get(
            "/openapi/v1/bots/b-1%0AFAKE UNWIRED LINE/probe",
            params={"user_id": CALLER, "owner_id": OWNER},
        ).status_code in (404, 500)

    unwired = [r for r in caplog.records if "cannot adjudicate" in r.getMessage()]

    assert unwired, "the unadjudicable request was not logged at all"
    line = unwired[0].getMessage()
    assert "\n" not in line, "a caller-supplied newline reached the log verbatim"


# ── optional edit lock ───────────────────────────────────────────────────────


def test_row_without_edit_lock_never_reads_the_lock_service():
    locks = _Locks(raises=True)
    client, _ = _surface(level=PermissionLevel.OWNER, locks=locks)

    assert _post(client).status_code == 200
    assert locks.calls == []


def test_permission_refusal_happens_before_the_edit_lock_check():
    locks = _Locks(raises=True)
    client, _ = _surface(
        level=PermissionLevel.MEMBER,
        bar=PermissionLevel.ADMIN,
        locks=locks,
        edit_lock=True,
    )

    assert _post(client).status_code == 404
    assert locks.calls == []


def test_edit_lock_is_not_required_without_collaborators():
    locks = _Locks(has_collaborators=False)
    client, _ = _surface(
        level=PermissionLevel.OWNER,
        locks=locks,
        edit_lock=True,
    )

    assert _post(client).status_code == 200
    assert locks.calls == [{"bot_id": BOT, "owner_id": OWNER, "user_id": CALLER}]


@pytest.mark.parametrize("holder_name", ["测试花名", None])
def test_edit_lock_refuses_when_another_user_holds_it(holder_name):
    locks = _Locks(has_collaborators=True, holder="someone-else", holder_name=holder_name)
    client, _ = _surface(
        level=PermissionLevel.OWNER,
        locks=locks,
        edit_lock=True,
    )

    response = _post(client)

    assert response.status_code == 423
    assert response.json()["message"] == "Edit lock required"
    assert response.json()["data"] == ({"holder_name": holder_name} if holder_name else None)
    assert len(locks.calls) == 1


def test_edit_lock_passes_when_the_caller_holds_it():
    locks = _Locks(has_collaborators=True, holder=CALLER)
    client, _ = _surface(
        level=PermissionLevel.OWNER,
        locks=locks,
        edit_lock=True,
    )

    assert _post(client).status_code == 200


def test_member_management_bot_keeps_its_session_lock_model():
    class _Capability:
        def is_member_management_enabled(self, bot, bot_id=None):
            return True

    locks = _Locks(raises=True)
    client, _ = _surface(
        level=PermissionLevel.OWNER,
        locks=locks,
        capabilities=MemberManagementCapabilityService([_Capability()]),
        edit_lock=True,
    )

    assert _post(client).status_code == 200
    assert locks.calls == []


def test_edit_lock_lookup_failure_refuses_with_500():
    locks = _Locks(raises=True)
    client, _ = _surface(
        level=PermissionLevel.OWNER,
        locks=locks,
        edit_lock=True,
    )

    response = _post(client)

    assert response.status_code == 500
    assert response.json()["message"] == "Internal error"


def test_failed_mutation_writes_no_audit_row():
    """A mutation that did not happen must not leave a record saying it did.

    Reaching the teardown does not mean the operation worked:
    ``@envelope_errors`` catches a mapped domain error and *returns* an error
    response instead of raising, so the handler completes normally and this
    dependency resumes exactly as it would after a success. Before the status
    check, that wrote an audit row for a 404 — an incident review could not
    then tell a real action from a failed one.
    """
    audit = _Audit()
    row = Check(PermissionLevel.MEMBER)
    path = "/openapi/v1/bots/{bot_id}/failing"
    authz.AUTHORIZATION[("POST", path)] = row
    try:
        router = APIRouter(route_class=PublicAPIRoute)

        @router.post(path)
        @envelope_errors
        async def failing(bot_id: str, request: Request) -> dict:
            raise CollaboratorBotNotFoundError("the mutation did not happen")

        class _M(Module):
            def configure(self, binder):
                binder.bind(BotRepository, to=InstanceProvider(_Bots()))
                binder.bind(
                    CollaboratorServiceProtocol,
                    to=InstanceProvider(_Collaborators(PermissionLevel.ADMIN)),
                )
                binder.bind(BotCollabLogRepositoryProtocol, to=InstanceProvider(audit))

        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[require_principal] = lambda: {"user_id": CALLER}
        mount_public_error_handlers(app)
        attach_injector(app, Injector([_M()]))
        app.add_middleware(PublicApiAccessLogMiddleware)
        client = user_scoped_client(app, CALLER)

        response = client.post(f"/openapi/v1/bots/{BOT}/failing", params={"owner_id": OWNER})

        assert response.status_code == 404
        assert audit.rows == [], "audited a mutation that never happened"
    finally:
        authz.AUTHORIZATION.pop(("POST", path), None)


def test_refusal_log_bounds_caller_supplied_ids(caplog):
    """A refused caller must not be able to forge lines in the refusal trail.

    ``owner_id`` is a query parameter with no upper bound and ``bot_id`` a
    percent-decoded path segment, so both can carry newlines. This branch runs
    only for values the server refused — i.e. values the caller chose — so
    formatting either raw would let the party being refused append convincing
    extra entries to the one record of that refusal.
    """
    client, _ = _surface(level=PermissionLevel.NONE, bar=PermissionLevel.ADMIN)

    with caplog.at_level("WARNING"):
        client.get(URL, params={"user_id": CALLER, "owner_id": "u-9\nFAKE LOG LINE"})

    refusals = [r for r in caplog.records if "is below" in r.getMessage()]

    assert refusals, "the refusal was not logged at all"
    line = refusals[0].getMessage()
    assert "\n" not in line, "a caller-supplied newline reached the log verbatim"
    assert "FAKE LOG LINE" in line, "the value should be escaped, not dropped"


def test_audit_keeps_current_owner_after_entity_and_owner_diverge():
    class TransferredBots(_Bots):
        def list_matches_by_legacy_locator(self, bot_id, locator):
            rows = super().list_matches_by_legacy_locator(bot_id, locator)
            return [{**row, "entity_id": "stable-entity"} for row in rows]
    client, audit = _surface(level=PermissionLevel.ADMIN, bots=TransferredBots())
    assert _post(client).status_code == 200
    assert len(audit.rows) == 1
    assert audit.rows[0]["owner_id"] == OWNER
    assert audit.rows[0]["operator_id"] == CALLER
