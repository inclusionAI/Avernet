"""Low-level public-envelope construction shared by routes and error mappers."""

from __future__ import annotations

from http import HTTPStatus
from typing import Mapping

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from agentclaw.community.adapters.http.openapi_v1.contracts import ErrorEnvelope


_DB_POOL_TIMEOUT_ERRNO = 50009


def db_pool_exhaustion_response(
    exc: Exception, request: Request
) -> JSONResponse | None:
    """A retryable 503 when ``exc`` is a transient DB pool-acquisition failure.

    Production shape (agentclaw online, 2026-12-16): the ZDAS-proxied mysql
    driver fails pool acquisition with errno 50009 and a ``pool failed …
    resource pool timed out`` message, which SQLAlchemy wraps as a
    ``ProgrammingError``. The pool wording is required so a genuine SQL
    defect (syntax, undefined column — a real bug that must stay visible)
    never rides this branch; any error without the fingerprint returns
    ``None`` and keeps its existing unmapped handling.
    """
    orig = getattr(exc, "orig", None)
    if not isinstance(exc, SQLAlchemyError) or "pool failed" not in str(orig or exc):
        return None
    if getattr(orig, "errno", None) == _DB_POOL_TIMEOUT_ERRNO or (
        "resource pool timed out" in str(orig or exc)
    ):
        return error_response_for(
            503,
            "Service temporarily unavailable",
            request,
            headers={"Retry-After": "3"},
        )
    return None


def trace_id(request: Request) -> str:
    return getattr(request.state, "trace_id", "") or ""


def is_public_api(request: Request) -> bool:
    from agentclaw.community.adapters.http.openapi_v1 import PUBLIC_API_PREFIX

    return request.url.path.startswith(PUBLIC_API_PREFIX)


def unmapped_error_response(
    http_status: int,
    request: Request,
    *,
    headers: Mapping[str, str] | None = None,
    detail: str | None = None,
) -> JSONResponse:
    """The envelope for a failure with no mapped error type.

    ``detail`` — the reason the handler raised with — is forwarded for a 409
    only. That is the one status where the phrase cannot separate the cases a
    caller has to act on differently: a name already taken and a version that
    moved on both arrive as "Conflict".

    Everywhere else the phrase is the contract. Forwarding a handler's detail
    would rewrite the wire message of unrelated endpoints — the harness answers
    404 with "Patch 999 not found", which is a diagnostic for its own logs, not
    a change to what a 404 means here.
    """
    try:
        phrase = HTTPStatus(http_status).phrase
    except ValueError:
        phrase = "Error"
    message = phrase
    if http_status == 409 and detail and detail.strip():
        message = detail.strip()
    return error_response_for(http_status, message, request, headers=headers)


def error_response(http_status: int, message: str, request: Request) -> JSONResponse:
    return error_response_for(http_status, message, request)


def error_response_for(
    http_status: int,
    message: str,
    request: Request,
    *,
    headers: Mapping[str, str] | None = None,
    code: int | None = None,
    data: object | None = None,
) -> JSONResponse:
    resolved_code = code if code is not None else http_status * 1000
    request_id = trace_id(request)
    if data is None:
        content = ErrorEnvelope(
            code=resolved_code, message=message, data=None, request_id=request_id
        ).model_dump()
    else:
        content = {
            "code": resolved_code,
            "message": message,
            "data": jsonable_encoder(data),
            "request_id": request_id,
        }
    response_headers = {
        key: value
        for key, value in (headers or {}).items()
        if key.lower() not in {"content-length", "content-type", "transfer-encoding"}
    }
    if request_id:
        response_headers.setdefault("X-Trace-ID", request_id)
    return JSONResponse(
        status_code=http_status,
        content=content,
        headers=response_headers,
    )
