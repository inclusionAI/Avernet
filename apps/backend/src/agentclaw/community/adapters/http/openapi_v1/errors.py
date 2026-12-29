"""Public-API error types importing nothing from the service layer.

Kept lean (framework types only) so the lightweight schema / cluster modules
can raise these without pulling in the service layer (which would create an
import cycle). ``fastapi`` is a framework dependency every adapter already
shares, so the ``HTTPException`` subclass below imports it freely. The
error → HTTP/envelope mapping lives in ``responses.py``.
"""

from __future__ import annotations

from fastapi import HTTPException

from agentclaw.community.plugin_api.staff_dept import DeptLookupError as DeptLookupError


class DeliberatelyDisabledHTTPError(HTTPException):
    """A 503 that is a deployment answer, not an operational fault.

    Subclasses answer "this control plane is switched off in this deployment" —
    the app-level ``HTTPException`` handler grades every ``>= 500`` at ERROR,
    which fed the 5xx incident stream one alarm line per request from
    deployments that *deliberately* run the feature disabled. This base — and
    only it — is graded WARNING there, so the carve-out is positive-typed:
    any other 5xx, present or future, keeps the ERROR grading. The wire
    contract is untouched: status, envelope and ``detail`` stay exactly what
    plain ``HTTPException`` produced.
    """


class BackendRsiDisabledError(DeliberatelyDisabledHTTPError):
    """``Backend RSI is not enabled`` — the evolution control router's config gate.

    Raised by ``require_backend`` when ``EvolutionControlConfig.catalog_source``
    is not ``"backend"`` — the dataclass default and any deployment without an
    ``evolution_control`` section. The service is up; the backend was never
    enabled here.
    """

    def __init__(self) -> None:
        super().__init__(503, "Backend RSI is not enabled")


class EvolutionExecutionDisabledError(DeliberatelyDisabledHTTPError):
    """``Backend evolution execution is not enabled`` — the run lane's admission gate.

    Raised by ``admitted_scope`` when the deployment admits no execution lane
    for the addressed Bot. Same family and same grading as
    :class:`BackendRsiDisabledError`: a configured-off refusal, not a failure
    of a running backend.
    """

    def __init__(self) -> None:
        super().__init__(503, "Backend evolution execution is not enabled")


class ClusterMismatchError(Exception):
    """Raised when a request's ``engine`` and ``cluster_name`` violate the rule.

    The public cluster enum is in strict bijection with the engine (``ANDC`` for
    ``teclaw``, ``ACRA`` for everything else); a pair that breaks it is a client
    error mapped to 400.
    """


class MissingPrincipalError(Exception):
    """Raised when a public request has no authenticated caller (→ 401).

    One error for two causes, deliberately: no ``X-Avernet-Principal`` header at
    all, and a header whose token failed verification. ``require_principal``
    funnels both here so the caller cannot tell them apart — see
    ``openapi_v1/dependencies.py``. Which one it was is logged, with the reason,
    at the point of failure.

    ``app.py`` registers a handler for this type directly rather than letting
    the catch-all answer it; the docstring there explains why that placement
    matters.
    """


class BotOperationsForbiddenError(Exception):
    """The verified application is not approved for cross-Owner Bot operations."""


class EngineOperationUnsupportedError(Exception):
    """The addressed Bot's persisted engine is not supported by this operation (→ 501)."""


class GrantNotResolvableError(Exception):
    """Raised when an application caller holds no grant for what it addressed (→ 404).

    **The response is byte-identical to a nonexistent bot**, and that is the
    whole reason this is a distinct type rather than a reused one: it needs its
    own handler in ``app.py`` — a dependency-raised error never reaches
    ``@envelope_errors`` — while producing an answer indistinguishable from
    ``BotNotFoundError``'s. An application must not be able to tell a bot it was
    not granted from one that does not exist, or the surface becomes an
    enumeration oracle for every bot id in the tenant.

    ``403`` would be exactly wrong here. On this surface it means "you are
    authenticated and this is not yours", which *confirms the bot exists* — the
    one fact the refusal is protecting.
    """


class UserIdMismatchError(Exception):
    """Raised when a request's ``user_id`` is not the verified caller's (→ 403).

    Every delegable user-scoped public operation names the end user it acts for
    in a required ``user_id`` query parameter. For a caller that names an end
    user, the only user it may name is itself, so the parameter must repeat the
    ``user`` principal's subject id and a disagreement is refused here.

    Non-delegable self-service operations do not expose the parameter: they
    derive the actor from the verified principal and refuse App-only callers.

    An **application** caller reaches none of this: it names no end user to
    compare against, so its ``user_id`` is authorized against the grant instead
    (:class:`GrantNotResolvableError`) rather than compared. The two paths are
    mutually exclusive by construction — a caller either names a user or does
    not.

    401 would be wrong — the caller *is* authenticated — and so would silently
    preferring one of the two values: trusting the parameter would let any
    verified user read another's data, and trusting the principal would answer a
    request the caller did not make. The refusal is the only answer that keeps
    the parameter honest while it is still redundant.

    Raised in a dependency, so ``@envelope_errors`` never sees it; ``app.py``
    registers a handler for this type for the reason documented there.
    """


class IamTokenUnavailableError(Exception):
    """The authenticated browser request carried no usable IAM token."""


class CallerIdentityOpenApiError(Exception):
    """A stable Caller-identity failure safe to map at the HTTP boundary."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class CallerIdentityInvalidError(CallerIdentityOpenApiError):
    """Caller identity preparation was requested with an invalid target."""


class CallerIdentityForbiddenError(CallerIdentityOpenApiError):
    """The authenticated user may not perform this Caller operation."""


class CallerIdentityConflictError(CallerIdentityOpenApiError):
    """The Caller target cannot be resolved unambiguously."""


class UnsupportedEngineError(Exception):
    """Raised when a request names an engine the platform does not support (→ 400).

    Checked up front so an unknown engine is rejected before a bot id is
    allocated or a Passport is applied for — otherwise the request would create
    side effects and only fail later at device provisioning.
    """


class BotTemplateInvalidError(Exception):
    """A ``template_type``/``template_config`` pairing is invalid (→ 422).

    Covers a ``template_config`` without a ``template_type``, an unsupported
    template type, and a template payload that fails the application-coding
    validation. Deliberately a 422, not 400: the request is well-formed but the
    template contract is wrong.
    """


class BotCombinationUnsupportedError(Exception):
    """An application-coding combination is recognized but not creatable (→ 409).

    The engine / deployment / space / service combination is valid in the
    abstract but not supported in this deployment — distinct from a malformed
    template (422) and from a deployment that cannot host workspaces at all
    (503).
    """


class ApplicationCodingUnavailableError(Exception):
    """The deployment has no Workspace Hosting bound (→ 503).

    Checked before any side effect. A 503 rather than 409: the caller's
    combination may be valid, but this deployment cannot honor it right now.
    """


class IdentitySourceInvalidError(Exception):
    """The declared identity Bot cannot supply identity to this Bot (→ 422).

    The request is well-formed but names a source that does not exist, is not
    visible to the caller, belongs to another entity, holds no issued passport,
    or does not cover this Bot's declared scope. Distinct from a malformed
    template (422 on the template contract) and from a deployment limitation.
    """


class StartupScriptUnsupportedError(Exception):
    """A bot whose container cannot run a startup script was sent one.

    Refusing the write is deliberate: storing it would be the silent no-op this
    design exists to prevent, and the caller would reasonably read a 200 as
    "my provisioning is in place". The *reason* is served by GET rather than in
    this refusal, because the surface's messages are fixed by contract.
    """


class BotAccessRefusedError(Exception):
    """Raised when a caller is below an operation's collaborator level (→ 404).

    **The response is byte-identical to a bot that does not exist**, and that
    is the reason this is a distinct type rather than a reused one: like
    :class:`GrantNotResolvableError` it is raised in a *dependency*, so
    ``@envelope_errors`` never sees it and ``app.py`` must handle it directly.

    ``403`` would be exactly wrong, for the reason it is wrong there: on this
    surface it means "you are authenticated and this is not yours", which
    confirms the bot exists — the one fact the refusal is protecting. A caller
    who may not reach a bot must not be able to tell it from one that is not
    there, or the surface becomes an enumeration oracle over other people's
    bots.
    """


class BotAccessCheckForbiddenError(Exception):
    """The caller is not an allowlisted application (→ 403, Bot-independent).

    Raised by the transitional Bot access check before any Bot is read, so the
    refusal carries nothing about the Bot or user that was asked about.
    """


class BotEditLockError(Exception):
    """Base for edit-lock failures raised by the authorization dependency."""


class BotEditLockRequiredError(BotEditLockError):
    """The Bot has collaborators and the caller does not hold its edit lock."""

    def __init__(self, message: str = "", *, holder_name: str | None = None) -> None:
        super().__init__(message)
        self.holder_name = holder_name


class BotEditLockCheckError(BotEditLockError):
    """The edit-lock state could not be resolved, so the mutation is refused."""
