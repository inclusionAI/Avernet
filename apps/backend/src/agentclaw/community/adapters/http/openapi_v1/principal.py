"""Caller-identity extraction for the public API.

The single place that resolves the **end user a public request acts for** — the
id every service call is scoped by. It's isolated here so that the shape of a
verified principal is one module's business, not every handler's.

Two things live here, and the split is the point:

- :func:`caller_owner_id` — who the *credential* says is calling. Read off the
  verified principal.
- :func:`require_user_id` — who the *request* says it acts for. Read off the
  ``user_id`` query parameter used by delegable user-scoped routes.

Delegable handlers take the second one. An explicitly non-delegable self-service
operation instead takes the first and declares ``refuse_app_only_caller``. That
shape is used when the operation is meaningful only for the human currently
authenticated, so neither an App nor a request parameter may select its actor.

Why the query string, and only the query string
-----------------------------------------------

``user_id`` is not an attribute of any resource on this surface. It is who the
call is for: the same value on every operation, and the same meaning on a read
as on a write. A request body describes the resource being acted on — put the
id there and, beside ``bot_name`` in a ``PUT /openapi/v1/bots/{bot_id}``
payload, it reads as a property being set on the bot. A path segment *names* the
resource — ``/bots/{bot_id}/users/{user_id}`` would claim to address a user
beneath a bot, inverting the ownership and describing something the operation
does not return.

So, where an operation allows the acting user to be named: always the query
string, whatever the method and whatever the body. A non-delegable self-service
operation names no user on the wire; it derives the human from the verified
principal instead. ``bot_id`` is untouched by this rule.

Operations also take no ``user_id`` when they have no user dimension at all.
Both kinds still require an authenticated caller; non-delegable self-service
operations additionally require that the principal actually names a human.

How the parameter is *authorized*, and why it splits
----------------------------------------------------

The parameter is acquired the same way for everyone; what differs is what it is
checked against, and that follows from whether the credential names a person:

- **A caller naming an end user** must name *itself*. :func:`require_user_id`
  refuses anything else with a ``403``. Unchanged, and it is the whole of the
  "nothing else changes" promise for human callers.
- **An application acting alone** names no end user, so there is nothing to
  compare with. Its ``user_id`` is authorized against the **grant** instead —
  "has this person delegated to this application, for this bot?" — which happens
  in the grant dependencies below (:func:`require_granted_own_bot` /
  :func:`require_granted_addressed_bot`), because only there is the bot known.

This is the split :func:`require_user_id`'s own docstring predicted: acquisition
here, adjudication one step later. It is why the parameter had to exist before
the caller did — an operation whose contract never mentioned a user has nowhere
to put one when the identity set stops carrying it.

The parameter is **never trusted on its own**. An application naming a user who
granted it nothing is refused exactly as one naming a bot that does not exist,
so guessing a ``user_id`` buys nothing.

The owner id scopes reads/writes to the caller's own bots *within* the tenant
(the tenant guard confines data to the tenant; this confines it to the caller).

The gateway verifier now supplies a
:class:`~agentclaw.community.core.gateway_principal.VerifiedCaller`, whose
``user_id`` is the ``user`` principal's subject id. A caller that names no end
user — ``app``, ``access_key``, ``bot`` — never reaches here at all: verification
refuses the identity set outright, so the ``401`` is answered before any route
runs rather than at this lookup. That is deliberate, and it is what makes the
rule independent of whether a given handler remembers to call this function.

The "carries no user_id" branch below is therefore unreachable for a verified
caller, and stays only as the fail-closed answer for a hand-constructed
principal. A mapping is accepted alongside the real verified caller so test
stand-ins keep working; a bare id string used to be too, and was removed once
nothing — production or test — produced one.
"""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import Depends, Query, Request
from fastapi.exceptions import RequestValidationError
from injector import UnsatisfiedRequirement
from starlette.requests import HTTPConnection

from agentclaw.community.adapters.http.openapi_v1.admission import ActingCaller
from agentclaw.community.adapters.http.openapi_v1.dependencies import (
    Principal,
    _refuse,
    require_principal,
)
from agentclaw.community.adapters.http.openapi_v1.errors import (
    GrantNotResolvableError,
    MissingPrincipalError,
    UserIdMismatchError,
)
from agentclaw.community.adapters.http.openapi_v1.log_safe import for_log
from agentclaw.community.api.bot_app_grant_service import BotAppGrantServiceProtocol
from agentclaw.community.api.user_app_grant_service import (
    UserAppGrantServiceProtocol,
)
from agentclaw.community.core.gateway_principal import PrincipalType
from agentclaw.community.di.openapi_user_id_bypass_config import (
    OpenApiUserIdBypassConfig,
)
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.staff_dept import StaffDeptPlugin
from agentclaw.community.utils.work_no import normalize_work_no_for_lookup

logger = get_logger()

#: The query parameter naming the end user a request acts for.
USER_ID_QUERY = "user_id"

#: What every delegable user-scoped operation publishes for it. Defined once so
#: the parameter reads identically everywhere it is exposed.
USER_ID_DESCRIPTION = (
    "The end user this request acts for. Every read and write is scoped to it. "
    "A caller authenticated as a person must name themselves; naming another "
    "user is refused (403). An application calling with its own credential and "
    "no end user names the user who authorized it, and reaches only what that "
    "user has authorized it for — anything else is answered exactly as if it "
    "did not exist (404)."
)


def call_user(*, user_id: str, principal: Principal) -> str:
    """Confirm the named owner is the verified Human and return it."""
    owner_id = caller_owner_id(principal)
    if user_id != owner_id:
        raise UserIdMismatchError(
            f"named user_id does not match authenticated owner {owner_id}"
        )
    return owner_id


def caller_owner_id(principal: Principal) -> str:
    """Return the caller's owner id, or raise :class:`MissingPrincipalError`.

    Accepts an object or a mapping exposing ``user_id``. Production always
    supplies the first — ``Principal`` *is*
    :class:`~...core.gateway_principal.VerifiedCaller` — and the mapping form is
    what test stand-ins use, which is why it stays.

    A **bare id string** used to be accepted too, from when the principal was a
    stub. Nothing produced one by the time the real verifier landed, and nothing
    did afterwards: not production, and not a single test. Removed rather than
    carried, because a tolerance no caller exercises is not flexibility — it is
    an untested branch in the function that decides who a request acts for.
    """
    if principal is None:
        raise MissingPrincipalError("no authenticated caller")
    user_id = (
        principal.get("user_id")
        if isinstance(principal, dict)
        else getattr(principal, "user_id", None)
    )
    if not user_id:
        raise MissingPrincipalError("principal carries no user_id")
    return str(user_id)


def caller_user_display_name(principal: Principal) -> str:
    """Return a stable display-name snapshot for the verified end user."""
    user = getattr(principal, "user", None)
    for field in ("display_name", "full_name", "username"):
        value = getattr(user, field, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return caller_owner_id(principal)


def caller_names_a_user(principal: Principal) -> bool:
    """Whether the credential names an end user, tolerantly.

    Read together with :func:`caller_app_id`: "names no user" is not on its own
    a reason to relax anything, because every *unusable* credential also names
    no user. Only "names no user **and** names an application" is the app-only
    caller. See the branch in :func:`require_user_id`.

    Mirrors :func:`caller_owner_id`'s tolerance rather than reading
    ``VerifiedCaller.has_user`` directly, and for the same reason that helper
    has it: this module accepts a mapping as well as the real verified caller,
    so a test stand-in keeps working. Reading the attribute alone would make
    every such stand-in look like an application acting alone — which is the one
    shape that skips the id comparison, so the failure would be a silently
    *weaker* check rather than an error.

    A real :class:`VerifiedCaller` answers from ``has_user``. Anything else is
    asked the question that actually matters: does it yield an owner id?
    """
    if principal is None:
        return False
    has_user = getattr(principal, "has_user", None)
    if isinstance(has_user, bool):
        return has_user
    try:
        return bool(caller_owner_id(principal))
    except MissingPrincipalError:
        return False


def caller_app_id(principal: Principal) -> int | None:
    """The calling application's id, or ``None``, tolerantly.

    ``None`` means "no application on this credential" — a human caller, or a
    stand-in that does not model one. Both are the same answer here: no grant
    governs the request.
    """
    app_id = getattr(principal, "app_id", None)
    return app_id if isinstance(app_id, int) else None


def caller_app_name(principal: Principal) -> str | None:
    """The calling application's display name, or ``None``, tolerantly.

    Read off the App principal in the verified set, the way the consent routes
    read it. Only a grant an application writes *for itself* — the creation
    grant — needs it here; ``None`` for a human caller or a stand-in that
    models no application.
    """
    for entry in getattr(principal, "principals", ()) or ():
        if getattr(entry, "type", None) == PrincipalType.APP:
            app = getattr(entry, "app", None)
            name = getattr(app, "app_name", None)
            return str(name) if name is not None else None
    return None


def resolve_user_id_bypass(connection: HTTPConnection) -> frozenset[str]:
    """The ``user_id`` values this deployment accepts without the caller check.

    Read from the injector bound to the app (``OpenApiUserIdBypassConfig``, the
    ``openapi.user_id_bypass`` block), the way :func:`_grant_reader` reaches the
    grant service: a lookup rather than an ``Injected(...)`` parameter so that an
    app with no injector — every probe app in the tests, and any surface that
    mounts these routers without a composition root — resolves to the **empty
    set** and keeps the comparison, instead of failing to build the dependency.

    Only "not wired" is tolerated. A provider that *raises* (a malformed list,
    or a non-empty one in ``pre``/``prod``) propagates: a misconfigured bypass
    must be loud, never read as "no bypass".

    An :class:`HTTPConnection` rather than a ``Request`` so the dependency is
    valid on both planes of the surface, as :func:`resolve_caller` is.
    """
    injector = getattr(connection.app.state, "injector", None)
    if injector is None:
        return frozenset()
    try:
        return injector.get(OpenApiUserIdBypassConfig).user_ids
    except UnsatisfiedRequirement:
        return frozenset()


#: What :func:`require_user_id` consults before comparing ids.
UserIdBypassDep = Annotated[frozenset[str], Depends(resolve_user_id_bypass)]


async def require_user_id(
    principal: Annotated[Principal, Depends(require_principal)],
    user_id: Annotated[
        str,
        Query(
            # ``min_length`` only, deliberately. It has a counterpart at the
            # identity boundary — ``verify_principal_token`` refuses a blank
            # subject id — so it can never reject a caller the credential
            # accepts. An upper bound has no such counterpart: ``GatewayUser.id``
            # is an unconstrained ``str``, so a cap here would 422 a caller whose
            # id is longer than it *even when the value matches the signed
            # principal*, locking them out of all 56 operations. That is a change
            # to who may call, which this change promises not to make. The log
            # line below is bounded instead — see ``log_safe.for_log``.
            alias=USER_ID_QUERY,
            min_length=1,
            description=USER_ID_DESCRIPTION,
        ),
    ],
    bypass: UserIdBypassDep,
) -> str:
    """Return the end user this request acts for, or raise.

    The seam every delegable user-scoped handler takes its id from. Three
    failures are answered here, and they are deliberately different answers:

    - no verified caller → ``401``, from :func:`require_principal` as before;
    - no ``user_id`` parameter (or an empty one) → ``422``, FastAPI's own
      validation failure, enveloped by the app-level handler;
    - a parameter naming someone other than the caller → ``403``.

    The third is the whole of the "nothing else changes" promise for a caller
    that names a person: such a request can only ever be scoped to itself,
    exactly as when the id was read off the principal.

    **The branch this docstring used to promise is now here.** For a caller
    naming no end user — an application acting alone — there is no second id to
    compare with, so the comparison is skipped and the parameter is authorized
    against the delegation instead. That check needs the bot, which this
    dependency does not have, so it happens one step later, in whichever grant
    dependency the route declares. Nothing else moved: no handler, schema or
    path changed, because none of them ever named the user.

    Skipping the comparison is not skipping a check. An application that reaches
    an operation without also taking the grant-checked dependency would be
    unauthorized, which is exactly what the route inventory test refuses to
    allow — see ``admission.py``.

    **One configured exception.** A ``user_id`` listed in ``bypass`` (the
    ``openapi.user_id_bypass`` block, see :func:`resolve_user_id_bypass`) is
    accepted as-is for a caller that names a person, without the comparison.
    It is consulted *after* the 401 — a credential is still required — and it
    ships empty; the provider refuses a non-empty list in ``pre``/``prod``, so
    there the behaviour is exactly the comparison above.
    """
    if caller_app_id(principal) is not None and not caller_names_a_user(principal):
        # An application acting alone. It names the user it acts for; whether it
        # may is the grant's answer, not this function's.
        #
        # The comparison is skipped only when an application is **positively
        # identified**. Testing "names no user" alone would be fail-open: a
        # ``None`` principal, an empty mapping, a blank id — every unusable
        # credential also names no user, and each would have been waved through
        # here instead of refused below. Requiring a visible ``app_id`` means an
        # unrecognised principal falls to ``caller_owner_id`` and its 401.
        return user_id
    caller = caller_owner_id(principal)
    if user_id != caller and user_id in bypass:
        # Logged at the same level as a refusal, for the same reason: the
        # response carries nothing, and a caller acting as a listed user is
        # exactly what an operator auditing this deployment wants a record of.
        # The value is a configured one, not caller-chosen, so it is safe raw.
        logger.warning(
            "%s=%s is on the configured bypass list; accepted for caller %s "
            "without the identity comparison",
            USER_ID_QUERY,
            user_id,
            caller,
        )
        return user_id
    if user_id != caller:
        # Both ids are logged because the response cannot carry them: it is a
        # fixed "Forbidden", so this line is an operator's only record of which
        # user a partner integration asked for.
        #
        # The rejected value goes through ``log_safe.for_log``, and that is not
        # decoration. This branch runs *only* when the parameter is not the
        # caller's, so by construction the value is one the caller chose and the
        # server refused — arbitrary text, unbounded now that the request-level
        # cap is gone, newlines included. Formatted raw it would let the party
        # being refused append convincing extra lines to the log and poison the
        # audit trail of refusals, and pad each one to any length they like.
        # ``app.py``'s 422 handler drops the caller's raw input entirely for the
        # same reason; this keeps a bounded, escaped form because *which* user
        # was named is the whole diagnostic value here.
        logger.warning(
            "%s=%s does not match the verified caller %s",
            USER_ID_QUERY,
            for_log(user_id),
            caller,
        )
        raise UserIdMismatchError("request user id is not the verified caller")
    return user_id


#: What a user-scoped handler declares to receive the request's user id.
#:
#: Defined once and imported by every router, rather than re-declared per module
#: like ``PrincipalDep``: it is the same dependency everywhere, and a second
#: spelling of it is a second thing to keep in step with delegation.
UserIdDep = Annotated[str, Depends(require_user_id)]


def _staff_dept_reader(request: Request) -> StaffDeptPlugin | None:
    """The staff-directory reader for this app, or ``None`` when not wired.

    Mirrors the org router's reader lookup: a bare test app without an injector
    yields ``None`` instead of raising, and directory absence is a display gap
    rather than an authorization decision.
    """
    app = request.scope.get("app")
    injector = getattr(getattr(app, "state", None), "injector", None)
    if injector is None:
        return None
    try:
        return injector.get(StaffDeptPlugin)
    except Exception:  # noqa: BLE001 — any resolution failure means "not wired"
        logger.warning(
            "no %s bound; owner display name falls back to principal fields",
            StaffDeptPlugin.__name__,
        )
        return None


async def require_owner_name(
    request: Request,
    user_id: UserIdDep,
    principal: Annotated[Principal, Depends(require_principal)],
) -> str:
    """Snapshot the verified owner's human-facing name, retaining the ID fallback.

    The gateway only guarantees ``id`` and ``username``; ``display_name`` is
    optional and is frequently absent, which used to leave callers persisting a
    work number as the display name. Resolve the staff-directory nickname (the
    same source the org/user and work-order projections use) before falling back
    to the verified user id, so interaction history keeps a readable snapshot.

    The lookup is display enrichment only: any failure is logged and ignored so
    a directory outage cannot block a write. The request body never supplies the
    name — only the verified principal and the directory do.
    """
    user = getattr(principal, "user", None)
    # COSEC: delegated callers must not lend their identity to another owner.
    if user is not None and user.id == user_id and user.display_name:
        display_name = user.display_name.strip()
        if display_name:
            return display_name
    reader = _staff_dept_reader(request)
    if reader is not None:
        try:
            profile = await asyncio.to_thread(
                reader.get_profile_by_work_no,
                work_no=normalize_work_no_for_lookup(user_id),
            )
            nickname = (profile.nick_name or "").strip()
            if nickname:
                return nickname
        except Exception:  # noqa: BLE001 — display enrichment only
            logger.warning(
                "staff profile lookup failed; falling back to principal name user_id=%s",
                for_log(user_id),
                exc_info=True,
            )
    # Do not fall back to ``user.username``: the gateway username is an account
    # identifier (login / work number), not a display name. Returning it would
    # change the shared ``OwnerNameDep`` contract for every bot endpoint, whose
    # owner_name must degrade to the stable user id instead of a login string.
    return user_id


OwnerNameDep = Annotated[str, Depends(require_owner_name)]


async def require_acting_caller(
    request: Request,
    principal: Annotated[Principal, Depends(require_principal)],
    user_id: UserIdDep,
) -> ActingCaller:
    """Who this request acts for, and what governs it.

    Built once per request and shared by everything downstream, so the two
    questions — "as whom?" and "under what authority?" — are answered together
    rather than rediscovered at each use.

    **The grant reader is resolved only for an application, and only then.** It
    is pulled from the app's injector here rather than declared as an injected
    parameter, because a declared one would be resolved on *every* request to
    every operation that takes this dependency — making the grant service a hard
    requirement of routes that will never consult it, and of every test app that
    mounts one. A human caller carries ``app_id=None`` and no reader at all,
    which is what makes it structurally impossible for one to be resolved
    against a grant.
    """
    # **Only a caller with no human on the wire is governed by a grant.** A
    # request carrying a user *and* an app is a human request — the gateway
    # forwards the whole identity set it resolved, so an App rides along on
    # every route that declares it (bot logs, the authorization group, anything
    # under a ``user: required, app: optional`` rule). Keying off the presence
    # of an app alone would put all of those through a grant lookup and refuse
    # the ones with no grant: a large, silent regression for callers who did
    # nothing but present the credential the gateway asked them for.
    app_id = None if caller_names_a_user(principal) else caller_app_id(principal)
    return ActingCaller(
        user_id=user_id,
        app_id=app_id,
        grants=_grant_reader(request) if app_id is not None else None,
        user_grants=_user_grant_reader(request) if app_id is not None else None,
        app_name=caller_app_name(principal) if app_id is not None else None,
    )


def _grant_reader(request: Request) -> BotAppGrantServiceProtocol | None:
    """The grant service for this app, or ``None`` when it is not wired.

    ``None`` is not a shrug: :meth:`ActingCaller.require_bot` refuses outright
    when it has no reader, so an application caller on an app without the grant
    service is denied rather than admitted unchecked. Returning ``None`` here
    and failing closed there keeps the two concerns apart — this one knows how
    to find the service, that one knows what its absence means.
    """
    injector = getattr(request.app.state, "injector", None)
    if injector is None:
        return None
    try:
        return injector.get(BotAppGrantServiceProtocol)
    except Exception:  # noqa: BLE001 — any resolution failure is "not wired"
        logger.warning(
            "no %s bound; an application caller cannot be authorized on this app",
            BotAppGrantServiceProtocol.__name__,
        )
        return None


def _user_grant_reader(request: Request) -> UserAppGrantServiceProtocol | None:
    """The user-level delegation service for this app, or ``None`` when unwired.

    Same shape and same contract as :func:`_grant_reader`: ``None`` here makes
    :meth:`ActingCaller.require_user_delegation` refuse, so an application on
    an app without the service is denied rather than admitted unchecked.
    """
    injector = getattr(request.app.state, "injector", None)
    if injector is None:
        return None
    try:
        return injector.get(UserAppGrantServiceProtocol)
    except Exception:  # noqa: BLE001 — any resolution failure is "not wired"
        logger.warning(
            "no %s bound; an application caller cannot be admitted to a "
            "user-delegated operation on this app",
            UserAppGrantServiceProtocol.__name__,
        )
        return None


#: The acting caller, for handlers that need to know what governs the request.
ActingCallerDep = Annotated[ActingCaller, Depends(require_acting_caller)]


async def require_delegated_user(caller: ActingCallerDep) -> ActingCaller:
    """Authorize an application to act for the named user **with no bot**.

    The dependency every ``USER_DELEGATED`` operation declares — the creations
    — and, as with the two bot-grant dependencies below, the declaration *is*
    the mode: ``test_admission_inventory.py`` holds each such route to it.

    What it checks is the user-level delegation, not a bot grant. A bot grant
    covers one bot, and these operations have none to name until they have
    run; this record covers the person. A human caller passes straight
    through — the ``user_id`` comparison in :func:`require_user_id` already
    bound them to themselves. An application with no live delegation from the
    named user is refused with the same 404 a missing bot grant gets.

    Returns the caller so a handler can take it as its ``ActingCallerDep`` and
    write the creation grant for the bot it allocates.
    """
    caller.require_user_delegation()
    return caller


#: What a ``USER_DELEGATED`` handler declares to be admitted and to receive the
#: caller it will grant the new bot to.
DelegatedUserDep = Annotated[ActingCaller, Depends(require_delegated_user)]

#: Where a bot id may be found on the wire, in the order it is looked for.
#:
#: Path before query, deliberately: a path segment *names* the addressed
#: resource, while a query parameter is scope alongside it. On the operations
#: that carry both spellings the path is the one that identifies the bot, and
#: reading the query first would let a caller aim the grant check at one bot
#: while the handler acted on another.
_BOT_ID_KEY = "bot_id"

#: Where the addressed owner is found, when the request names one.
#:
#: Query only. Every group that takes it — engine-runtime, and the bot-scoped
#: authorization operations — declares it as a query parameter, for the reason
#: ``user_id`` is one: it says who the call is *for*, not what resource is being
#: addressed in the path.
#:
#: Two spellings of one parameter, for as long as the rename takes.
#: ``entity_id`` is its name; ``owner_id`` is what it was called, kept so a
#: client built against the earlier contract keeps working until it migrates,
#: and dropped once every client has. A request may carry either, or both when
#: they agree. Every reader on this surface goes through :func:`addressed_owner`
#: so the two spellings are never preferred differently in two places — the
#: grant check and the handler have to resolve the same owner (see
#: :func:`require_granted_addressed_bot`).
ENTITY_ID_QUERY = "entity_id"
OWNER_ID_QUERY = "owner_id"

#: What every operation publishes for ``entity_id``. A group whose adjudication
#: adds to it (engine-runtime's masked 404) appends to this text rather than
#: restating it.
ENTITY_ID_DESCRIPTION = (
    "The owner of the bot this request addresses. Defaults to the caller — "
    "name it only to operate a bot shared with you."
)

#: What every operation publishes for the retiring ``owner_id``.
OWNER_ID_DESCRIPTION = (
    "Deprecated: the former name of entity_id, read only while entity_id is "
    "absent, and refused (422) when both are sent with different values. "
    "Migrate to entity_id; this parameter will be removed."
)


def addressed_owner(entity_id: str | None, owner_id: str | None) -> str | None:
    """The owner a request names, under either spelling; ``None`` when it names none.

    ``entity_id`` wins whenever it is present; ``owner_id`` answers only in its
    absence. The one case that is neither is both present *and different*.
    That is not a preference to resolve but a request that does not say which
    bot it means: silently taking one side would act on a bot the caller may
    not have intended, and hide the client's bug until the alias is gone.
    Refused as a validation failure (422) — the answer a malformed value of
    either parameter already gets — and before any grant or collaborator
    lookup, so the refusal reveals nothing about either owner's bots.

    Written once, for both the raw query read in
    :func:`require_granted_addressed_bot` and the declared parameters of the
    engine-runtime ``resolve_owner_id``: the two readers this surface's oldest
    defect (see :func:`require_granted_own_bot`) says must agree.
    """
    if entity_id is not None and owner_id is not None and entity_id != owner_id:
        # ``msg`` carries neither value: the validation handler logs ``loc``,
        # ``type`` and ``msg`` verbatim, and both parameters are unbounded
        # caller input.
        raise RequestValidationError(
            [
                {
                    "type": "value_error",
                    "loc": ("query", ENTITY_ID_QUERY),
                    "msg": (
                        f"{ENTITY_ID_QUERY} and {OWNER_ID_QUERY} name different "
                        "owners; send one of them, or both with the same value"
                    ),
                }
            ]
        )
    return entity_id if entity_id is not None else owner_id


async def require_granted_own_bot(
    request: Request,
    caller: ActingCallerDep,
) -> str:
    """Authorize the addressed bot as the **delegating user's own**.

    The dependency every ``GRANT_CHECKED_OWN_BOT`` operation declares — at
    ``include_router`` for the wholly own-bot groups, per route in the mixed
    ``bots`` group — and the declaration *is* the mode: a route says which id
    model it has by naming this dependency or its addressed-bot sibling, and
    ``test_admission_inventory.py`` fails if the name and the table disagree.

    The owner is ``caller.user_id`` and nothing else, which is not shorthand —
    it is the security property. ``request.query_params`` is the raw parsed
    query string, not the parameters a route declares, so an operation that
    never publishes ``entity_id`` (or its retiring alias ``owner_id``) would
    still be handed one if a client appended it. An earlier revision read it
    wherever it appeared, and that let an
    application aim the *check* at a bot it held a grant on while the *handler*
    — reading only its own ``user_id`` — resolved and acted on the delegating
    user's own, different, ungranted bot of the same id. A grant on anyone's
    ``default`` became access to the delegator's ``default``. This function
    cannot repeat that mistake because it never consults the wire at all: check
    and resolution read the same value by construction.
    """
    return _require_granted_bot(request, caller, owner_id=caller.user_id)


async def require_granted_addressed_bot(
    request: Request,
    caller: ActingCallerDep,
) -> str:
    """Authorize the bot the request **addresses**, which may be shared.

    The dependency every ``GRANT_CHECKED_ADDRESSED_BOT`` operation declares —
    the engine-runtime groups through :data:`AddressedBotGrantDep` (their
    ``resolve_owner_id`` consumes the returned owner), the skills collection
    operations per route. Declaring it is what entitles an operation to an
    owner off the wire: these operations publish an ``entity_id`` query
    parameter (and, while clients migrate, its retiring alias ``owner_id``),
    defaulting to the caller, and this reads the same value the handler acts
    on — through the same :func:`addressed_owner` — so the check and the
    resolution mean the same bot here for the same reason the own-bot
    dependency's constant does there.

    An operation that does *not* publish ``entity_id`` must declare
    :func:`require_granted_own_bot` instead; giving it this dependency would
    reintroduce the surface's oldest defect (see that function's docstring).
    ``test_admission_inventory.py`` holds each route to the dependency its
    admission mode calls for.

    Read raw, an absent parameter and an empty one are both "unnamed" here:
    the declared parameters refuse the empty string (``min_length=1``) once
    this dependency has run, so treating it as absent costs nothing and keeps
    the pre-rename behaviour of the grant check byte-for-byte.
    """
    named = addressed_owner(
        request.query_params.get(ENTITY_ID_QUERY) or None,
        request.query_params.get(OWNER_ID_QUERY) or None,
    )
    return _require_granted_bot(request, caller, owner_id=named or caller.user_id)


def _require_granted_bot(
    request: Request, caller: ActingCaller, *, owner_id: str
) -> str:
    """The shared half: find the bot on the wire, ask the grant, return the owner.

    Returns the resolved **owner** of the addressed bot — which the
    engine-runtime groups need and the user-scoped groups discard. One lookup,
    one place, whichever group is asking.

    For a human caller this asks nothing at all: the operation's own owner-scoped
    resolve already refuses a bot that is not theirs, and re-deciding it here
    would risk a second, different answer.

    For an application it is the authorization: no live grant for
    ``(app, bot, owner, delegating user)`` raises
    :class:`GrantNotResolvableError`, which the app maps to a ``404``
    byte-identical to a nonexistent bot.

    **What this needs is a bot *and an owner*, because ``bot_id`` alone does not
    identify a bot.** The two callers above differ only in where the owner comes
    from; everything both need — and the ``TODO(#960)`` history of the
    operations that could not supply a bot here — lives once, in this body.

    The four ``{skill_id}`` operations declare neither caller, and not by
    omission. They resolve by ``(skill, actor)``, so the bot's owner arrives
    *on the record* — a collaborator reaches a skill on someone else's bot
    routinely — and there is nothing here to look a grant up against until that
    read has happened. They are named in ``admission.SKILL_SCOPED_OPERATIONS``,
    mounted without either dependency rather than exempted from one, and check
    the pair the record carries before acting.

    The refusal below is what stays. An operation that reaches here without a
    bot id is refused rather than waved through. The *legacy* addresses that
    cannot be checked here — their bot really is in a body or behind a skill id
    — check themselves, inside ``openapi_v1/deprecated``, and that half of the
    mechanism is deleted when they are.
    """
    bot_id = request.path_params.get(_BOT_ID_KEY) or request.query_params.get(
        _BOT_ID_KEY
    )
    if not bot_id:
        if not caller.is_application:
            # A human caller on an operation that scopes some other way. Nothing
            # to check, and nothing this dependency can usefully return.
            return caller.user_id
        raise GrantNotResolvableError(
            "no bot id on a grant-checked request; the operation must resolve "
            "its own bot before acting"
        )
    return caller.require_bot(str(bot_id), owner_id=owner_id)


#: What an engine-runtime handler's ``resolve_owner_id`` declares to have the
#: addressed bot authorized *and* receive the owner the grant actually covers.
AddressedBotGrantDep = Annotated[str, Depends(require_granted_addressed_bot)]


async def refuse_app_only_caller(
    connection: HTTPConnection,
    principal: Annotated[Principal, Depends(require_principal)],
) -> None:
    """The declaration a ``REFUSED`` operation carries: no machine callers.

    The refusal itself already happens centrally — :func:`require_principal`
    admits a caller naming no end user only on an operation whose table entry
    is in ``ADMITTING_MODES``, and an operation *absent* from the table refuses
    by omission. That fail-closed default stays, and this dependency does not
    replace it.

    What this adds is the same thing the two grant dependencies above add to
    their modes: the decision is visible on the route that carries it, and
    checked there. A ``REFUSED`` operation whose table entry were ever
    mislabelled to an admitting mode would still refuse here, instead of
    silently widening — and ``test_admission_inventory.py`` holds the set of
    routes declaring this to exactly the table's ``REFUSED`` entries.

    Refuses in the shape :func:`require_principal` refuses — the same ``401``
    on HTTP, the same ``1008`` close on a WebSocket handshake — so a caller
    cannot tell which of the two said no.
    """
    if caller_names_a_user(principal):
        return
    _refuse(connection, "this operation requires a caller naming an end user")


def manifest_creation_subject(caller: ActingCaller, principal: Principal) -> str | None:
    """A creation is self-service or explicitly delegated at the user level."""
    try:
        if caller.is_application:
            return caller.user_id if caller.has_user_delegation() else None
        if (
            caller_names_a_user(principal)
            and caller_owner_id(principal) == caller.user_id
        ):
            return caller.user_id
    except Exception:  # An unconfirmed identity only suppresses the advisory note.
        return None
    return None


def manifest_existing_bot_subject(
    caller: ActingCaller, principal: Principal, *, bot: dict, bot_id: str
) -> str | None:
    """A collaborator's authority to edit is not authority to query the owner."""
    owner = bot.get("owner_id")
    if not owner or caller.user_id != owner:
        return None
    try:
        if caller.is_application:
            caller.require_bot(bot_id, owner_id=owner)
            return caller.user_id
        if (
            caller_names_a_user(principal)
            and caller_owner_id(principal) == caller.user_id
        ):
            return caller.user_id
    except Exception:  # An unconfirmed grant only suppresses the advisory note.
        return None
    return None
