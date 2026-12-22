"""The public-error mapping cluster, split out of ``app.py``.

``app.py`` sits at the 1000-line module cap, and these five helpers are the
one cohesive concern it holds that has no other dependency on the composition
root: given a ``Request`` and an exception, decide which error surface the
response belongs to and build the envelope/plain response for it. They are
re-exported by ``app.py`` under their original underscore names, so every
call site (and the tests that import them from the composition root) is
unchanged — this is a move, not a rename.

Import-light by design except for the FastAPI types themselves: the envelope
builders are imported lazily inside the functions, exactly as they were in
``app.py``, to keep the ``app.py`` import order (and therefore the pre-DI
bootstrap sequence) untouched.
"""
from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse


def _trace_headers(request: Request) -> dict[str, str]:
    """Return ``{"X-Trace-ID": <id>}`` for echoing on error responses.

    The TraceIdMappingMiddleware also sets this header on success, but
    we duplicate it on the error path so the trace_id is guaranteed
    on every response regardless of middleware ordering.
    """
    trace_id = getattr(request.state, "trace_id", None)
    return {"X-Trace-ID": trace_id} if trace_id else {}


def _is_public_api(request: Request) -> bool:
    """Whether this request belongs to the public OpenAPI surface."""
    from agentclaw.community.adapters.http.openapi_v1.responses import is_public_api
    return is_public_api(request)


def _uses_envelope_contract(request: Request) -> bool:
    return _is_public_api(request) or request.url.path.rstrip("/") in (
        "/api/v1/work-orders/events",
        "/api/internal/bot-friend-auth/sync",
    )


def _public_error_envelope(status: int, request: Request,
                           headers: dict[str, str] | None = None,
                           detail: str | None = None) -> JSONResponse:
    """Envelope a public-surface failure that reached an app-level handler."""
    from agentclaw.community.adapters.http.openapi_v1.responses import (
        unmapped_error_response,
    )
    return unmapped_error_response(status, request, headers=headers, detail=detail)


def _public_mapped_error(request: Request, exc: Exception) -> JSONResponse | None:
    """The public envelope for ``exc`` if this surface maps it, else ``None``.

    ``None`` for every internal ``/api`` request too: those keep the
    ``{"detail": ...}`` shape their existing clients parse.
    """
    if not _uses_envelope_contract(request):
        return None
    from agentclaw.community.adapters.http.openapi_v1.responses import (
        mapped_error_response,
    )

    return mapped_error_response(exc, request)
