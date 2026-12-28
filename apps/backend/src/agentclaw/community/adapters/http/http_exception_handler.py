"""Level-grading and envelope translation for raised ``HTTPException``s.

Split out of ``app.py`` so the composition root stays under the file-size
guard (``tests/community/architecture/test_no_oversized_modules.py``).
``app.py`` registers :func:`http_exception_envelope_handler` for
``StarletteHTTPException`` and re-exports it as ``app._http_exception_handler``,
which is the import path the handler tests have always used.
"""

from __future__ import annotations

from fastapi import Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from agentclaw.community.adapters.http.error_logging import params_suffix
from agentclaw.community.adapters.http.openapi_v1.errors import (
    DeliberatelyDisabledHTTPError,
)
from agentclaw.community.adapters.http.public_error_mapping import (
    _public_error_envelope,
    _uses_envelope_contract,
)
from agentclaw.community.log import get_logger

logger = get_logger()


async def http_exception_envelope_handler(
    request: Request, exc: StarletteHTTPException,
) -> JSONResponse:
    """Envelope routing-level HTTP errors on the public surface.

    Starlette raises these *before* any router is reached — an unknown
    ``/openapi/v1/...`` path (404) or a wrong method on a known one (405) — and
    its built-in handler answers them, so neither ``@envelope_errors`` nor the
    generic catch-all ever sees them. They are among the most common failures a
    new integrator hits, so leaving them as ``{"detail": ...}`` breaks the
    contract exactly where it is first tested.

    Scoped by path like the other public translations; internal ``/api`` routes
    keep FastAPI's default shape, including any ``HTTPException`` they raise
    themselves.

    ``exc.headers`` is forwarded because the protocol headers on these responses
    carry the actionable part: a 405 without its ``Allow`` list tells the caller
    they got it wrong but not what would be right.

    Grading follows the status — ``5xx`` is ours and ERROR, ``4xx`` is the
    caller's and WARNING — with exactly one declared exception:
    ``DeliberatelyDisabledHTTPError`` answers "this backend is switched off in
    this deployment", a configured-off refusal rather than an operational
    fault, so it is logged at ``WARNING`` and a deployment without the feature
    does not alarm per request. The carve-out is positive-typed; every other
    ``5xx`` keeps the ERROR grading.
    """
    if _uses_envelope_contract(request):
        # The public response is the bare reason phrase — ``exc.detail`` is
        # replaced, not returned — so this line is the only place the raised
        # detail survives. It also covers an ``HTTPException`` raised *inside* a
        # public handler: ``@envelope_errors`` does not wrap that type, so it
        # arrives here with the handler's arguments already stashed.
        #
        # Every status carries the traceback. For a handler-raised one ("Upload
        # storage failed", "Upload no data returned") the raise site is
        # the diagnosis. For Starlette's own routing 404/405, raised before any
        # handler, the stack is framework internals and adds little — but the
        # two are indistinguishable from here, and a handler-raised 4xx is the
        # one worth keeping, so this does not try to tell them apart.
        #
        # One 5xx is not a fault at all: DeliberatelyDisabledHTTPError answers
        # "this backend is switched off in this deployment". Grading it ERROR
        # filed one alarm line per caller request from deployments configured
        # without the feature, so it warns like the 4xx below — the carve-out
        # is positive-typed and every other 5xx keeps the ERROR grading.
        is_server_error = exc.status_code >= 500 and not isinstance(
            exc, DeliberatelyDisabledHTTPError
        )
        log = logger.error if is_server_error else logger.warning
        log(
            "[Public %s] HTTPException on %s %s: %s%s",
            exc.status_code, request.method, request.url.path, exc.detail,
            params_suffix(request),
            exc_info=exc,
        )
        return _public_error_envelope(exc.status_code, request, exc.headers,
                                      exc.detail if isinstance(exc.detail, str) else None)
    # Internal ``/api`` routes keep FastAPI's ``{"detail": [...]}`` body, but its default
    # handler logs nothing at all — an ``HTTPException`` raised inside a route
    # left no record whatsoever. Log it here before delegating, so the response
    # is unchanged and the raise site is still recoverable. Same grading
    # carve-out as the public branch: DeliberatelyDisabledHTTPError is a
    # configured-off answer, not an operational fault.
    is_server_error = exc.status_code >= 500 and not isinstance(
        exc, DeliberatelyDisabledHTTPError
    )
    log = logger.error if is_server_error else logger.warning
    log(
        "[HTTPException %s] on %s %s: %s%s",
        exc.status_code, request.method, request.url.path, exc.detail,
        params_suffix(request),
        exc_info=exc,
    )
    return await http_exception_handler(request, exc)
