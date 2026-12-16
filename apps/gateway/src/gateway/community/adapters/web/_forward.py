"""Catch-all forwarding entrypoint — the runtime request path.

One route handles every request that is not a gateway-local endpoint:

1. resolve the domain claiming this path *on the HTTP plane* (none → 404; the
   gateway forwards only into known domains, never as an open proxy);
2. authenticate (fail-closed) — a known domain still requires a principal;
3. forward the path **verbatim** to the resolved server and stream the response
   back unchanged.

The upstream (the backend) produces the response envelope; the gateway relays it
verbatim and only synthesises an envelope for its *own* errors (unknown domain,
auth failure, upstream unavailable). The auth workstream attaches the signed
principal at the forwarder seam.
"""

from __future__ import annotations

import math
import time
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import replace

from fastapi import Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.requests import HTTPConnection
from starlette.responses import Response

from gateway.community.adapters.web._cors import CORS_RESPONSE_HEADERS
from gateway.community.adapters.web._envelope import error_response, request_id
from gateway.community.adapters.web._log_redaction import redact_credentials
from gateway.community.logger import get_logger
from gateway.community.spi.auth import AuthError
from gateway.community.spi.authn import (
    AccessKeyPrincipal,
    AppPrincipal,
    BotPrincipal,
    CredentialBundle,
    Principal,
    PrincipalType,
    UserPrincipal,
)
from gateway.community.spi.forwarder import ForwardRequest
from gateway.community.spi.principal_signer import PrincipalSigner

logger = get_logger("forward")

_ALL_METHODS = ["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"]


def _error(
    request: Request,
    status: int,
    subcode: int,
    message: str,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """A gateway-generated error in the standard envelope shape."""
    return error_response(request, status, message, subcode=subcode, headers=headers)


# The public group A2A binding (spec §5): the caller parameter travels in
# ONE single-valued `BCS-Group-Caller-Params` header; the routed operation
# paths live under this prefix and speak the A2A error contract, never the
# management envelope.
_GROUP_A2A_PREFIX = "/api/v1/collaboration/a2a/"
_GROUP_CALLER_PARAMS_HEADER = "bcs-group-caller-params"
_A2A_EXTENSIONS_HEADER = "a2a-extensions"


def _a2a_error(
    reason: str,
    message: str,
    *,
    status: str = "INVALID_ARGUMENT",
    domain: str = "bcs.avernet.com",
) -> JSONResponse:
    """The spec §5/§11.6 error body the group operation surface answers.

    `error.code` mirrors the HTTP number, `status` the canonical A2A status
    name; the `google.rpc.ErrorInfo` detail carries the typed reason and —
    distinguishing standard from BCS reasons — its owning domain. Used by
    the gateway only for conditions it must itself reject before any
    upstream byte is sent.
    """
    body: dict[str, object] = {
        "error": {
            "code": 400,
            "status": status,
            "message": message,
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": reason,
                    "domain": domain,
                }
            ],
        }
    }
    return JSONResponse(body, status_code=400, headers={"cache-control": "no-store"})


def _group_a2a_header_guard(request: Request) -> JSONResponse | None:
    """Reject ambiguous single-valued headers before any dict conversion.

    `BCS-Group-Caller-Params` is single-valued: the RAW ASGI header list is
    checked here — before any dict construction could silently keep only
    the last line — and two copies are rejected even when identical: an
    injected `_bundle`-style 401 or a silent pick of one value would
    misreport an ambiguous call. Returns the 400 to answer, or `None`.
    """
    if len(request.headers.getlist("a2a-version")) > 1:
        # Discovery does not negotiate a wire version. A task whose opaque
        # ID happens to be "agent-card.json" is still an operation.
        match request.scope["path"].removeprefix(_GROUP_A2A_PREFIX).split("/"):
            case ["groups", _, "agent-card.json"]:
                pass
            case _:
                return _a2a_error(
                    "VERSION_NOT_SUPPORTED",
                    "A2A-Version 1.0 is required",
                    status="FAILED_PRECONDITION",
                    domain="a2a-protocol.org",
                )
    if len(request.headers.getlist(_GROUP_CALLER_PARAMS_HEADER)) > 1:
        logger.warning(
            "ambiguous %s header on %s; refusing before forwarding",
            _GROUP_CALLER_PARAMS_HEADER,
            request.url.path,
        )
        return _a2a_error(
            "INVALID_CALL_PARAMETERS",
            "The single BCS-Group-Caller-Params header must not be repeated",
        )
    return None


def _bundle(connection: HTTPConnection) -> CredentialBundle:
    """Credentials as they arrived, for any connection kind.

    Typed on ``HTTPConnection`` rather than ``Request`` so the engine socket's
    handshake builds its bundle exactly the way a forwarded request does — a
    WebSocket carries the same headers, cookies and query a request does, and
    the two must not drift into reading credentials differently.
    """
    for header in (
        "x-bcn-actor-bot-id",
        "authorization",
        "x-bcs-bot-token",
        "x-avernet-bot-token",
    ):
        if len(connection.headers.getlist(header)) > 1:
            raise AuthError("duplicate identity header")
    return CredentialBundle(
        headers={k.lower(): v for k, v in connection.headers.items()},
        cookies=dict(connection.cookies),
        query=dict(connection.query_params),
    )


def _forward_headers(request: Request) -> dict[str, str]:
    """Strip inbound-only headers and preserve all group A2A list-header values."""
    headers = {
        k: v for k, v in request.headers.items() if k.lower() not in _INBOUND_STRIP
    }
    if request.url.path.startswith(_GROUP_A2A_PREFIX):
        for name in (_A2A_EXTENSIONS_HEADER, "accept"):
            lines = request.headers.getlist(name)
            if len(lines) > 1:
                headers[name] = ",".join(line.strip() for line in lines)
    return headers


def _target_url(base_url: str, path: str, request: Request) -> str:
    """The upstream URL for *path* — the domain's, already rewritten if it
    declares one; otherwise the caller's path verbatim."""
    base = base_url.rstrip("/")
    query = request.scope.get("query_string", b"").decode("latin-1")
    return f"{base}{path}" + (f"?{query}" if query else "")


_ABSENT = "-"


def _identity_label(identities: dict[PrincipalType, Principal]) -> tuple[str, str]:
    """``(tenant, caller)`` for the log line, from the resolved identity set.

    The gateway is the only hop that sees the credentials, so it is the only
    place that can say *who* a request turned out to be; the upstream can only
    report what it was told. Naming the identity set on both sides of the seam
    is what makes a mismatch — a request scoped to a tenant the gateway did not
    resolve — visible as a difference between two log lines instead of an
    invisible one.

    ``caller`` names each identity by the field that identifies it, so a
    multi-identity route (user + app) is legible as such. No credential is
    formatted: ``Bot.token`` and ``AccessKey.access_key_token`` are secrets the
    gateway forwards, never ones it prints.
    """
    if not identities:
        return _ABSENT, _ABSENT
    labels = []
    tenants = set()
    for principal in identities.values():
        if not isinstance(principal, UserPrincipal) and principal.tenant:
            tenants.add(principal.tenant)
        if isinstance(principal, UserPrincipal):
            labels.append(f"user:{principal.subject.id}")
        elif isinstance(principal, AppPrincipal):
            labels.append(f"app:{principal.app.app_id}")
        elif isinstance(principal, BotPrincipal):
            labels.append(f"bot:{principal.bot.bot_uuid}")
        elif isinstance(principal, AccessKeyPrincipal):
            labels.append(f"access_key:{principal.access_key.access_key}")
        else:
            labels.append(f"{principal.type}:{_ABSENT}")
    # A set that disagrees is logged as the several tenants it names rather than
    # as one of them: downstream verification refuses such a token outright, and
    # a log line that quietly picked a winner would hide exactly that failure.
    tenant = "+".join(sorted(tenants)) if tenants else _ABSENT
    return tenant, "+".join(labels)


_PRINCIPAL_HEADER = "X-Avernet-Principal"
# Inbound headers that must NEVER pass through to the upstream (call site
# strips these when building ForwardRequest.headers). `host` is dropped so
# httpx sets it from the upstream URL; `X-Avernet-Principal` is dropped so a
# caller cannot forge the identity header (the gateway injects its own signed
# token).
_INBOUND_STRIP = frozenset({"host", "x-avernet-principal"})


class _StreamingRequestBody:
    """One-shot, closeable view over a Starlette request stream.

    The first non-empty chunk is prefetched so an actually empty request can be
    represented as ``None`` in the Forwarder SPI. Only that single ASGI chunk
    is retained; every later chunk is pulled on demand by the upstream client.
    """

    def __init__(self, first_chunk: bytes, source: AsyncGenerator[bytes, None]) -> None:
        self._first_chunk = first_chunk
        self._source = source
        self._closed = False

    def __aiter__(self) -> _StreamingRequestBody:
        return self

    async def __anext__(self) -> bytes:
        if self._closed:
            raise StopAsyncIteration
        if self._first_chunk:
            chunk = self._first_chunk
            self._first_chunk = b""
            return chunk
        while True:
            chunk = await anext(self._source)
            if chunk:
                return chunk

    async def aclose(self) -> None:
        if not self._closed:
            self._closed = True
            await self._source.aclose()


async def _request_body(request: Request) -> _StreamingRequestBody | None:
    """Return a streaming body, or ``None`` when the request is truly empty."""
    source = request.stream()
    try:
        while True:
            first_chunk = await anext(source)
            if first_chunk:
                return _StreamingRequestBody(first_chunk, source)
    except StopAsyncIteration:
        await source.aclose()
        return None
    except BaseException:
        await source.aclose()
        raise


async def _attach_identities(
    forward: ForwardRequest,
    identities: dict[PrincipalType, Principal],
    *,
    signer: PrincipalSigner,
    audience: str,
) -> ForwardRequest:
    """Inject the signed identity set into the forwarded request (auth §7.1).

    Components must verify this token — never trust a bare
    ``X-Avernet-Principal`` header. An empty identity set adds no header.
    """
    if not identities:
        return forward
    token = await signer.sign(identities, audience=audience)
    headers = {**forward.headers, _PRINCIPAL_HEADER: token}
    return replace(forward, headers=headers)


async def forward_request(request: Request) -> Response:
    """Resolve domain → authenticate → forward verbatim, streaming the response."""
    started = time.perf_counter()
    path = request.url.path
    # Asked for the *HTTP* domain, not for whichever domain claims the path.
    # A socket domain is not a candidate here at all, so it can neither become an
    # HTTP proxy into its upstream nor shadow a broader HTTP domain that also
    # claims the path — an HTTP request beneath a socket-only prefix still
    # resolves to the domain that serves the prefix above it.
    domain = request.app.state.domain_map.http_domain_for(path)
    if domain is None:
        logger.info("no route for %s %s", request.method, path)
        return _error(request, 404, 1, "no route for path")
    server = domain.server
    forward_path = path
    if path.startswith(_GROUP_A2A_PREFIX):
        header_error = _group_a2a_header_guard(request)
        if header_error is not None:
            return header_error
        # Route and authenticate on the decoded path, but preserve escaped
        # delimiters in opaque task IDs when sending the request upstream.
        raw = request.scope.get("raw_path")
        if isinstance(raw, bytes):
            forward_path = raw.split(b"?", 1)[0].decode("latin-1")
        if (
            not forward_path.startswith(_GROUP_A2A_PREFIX)
            or not domain.raw_path_agrees(forward_path)
            or any(part in (".", "..") for part in request.scope["path"].split("/"))
        ):
            return _a2a_error("INVALID_CALL_PARAMETERS", "Ambiguous group A2A path")
    upstream_path = domain.upstream_path(forward_path)

    try:
        identities = await request.app.state.authenticator.authenticate(
            request.method, path, _bundle(request)
        )
    except AuthError as exc:
        logger.warning("auth failed for %s %s: %s", request.method, path, exc)
        return _error(request, 401, 1, str(exc))

    # Admission control (per-application rate limiting) sits here by design:
    # after the domain is known and authentication has succeeded (so a rejected
    # or anonymous caller never consumes an application's budget), and before any
    # byte is sent upstream or any response header is committed. It is skipped
    # entirely when rate limiting is disabled (``admission is None``) or the
    # caller carries no eligible application identity, so existing behaviour is
    # untouched. A confirmed rejection is the only outcome that blocks the call;
    # a storage failure fails open and falls through to the forward below.
    admission = getattr(request.app.state, "admission", None)
    if admission is not None:
        outcome = await admission.admit(identities)
        if outcome.should_reject:
            # Retry-After in whole seconds, rounded up and never below 1 so the
            # header never recommends an immediate retry that would just be
            # rejected again.
            retry_after = max(1, math.ceil(outcome.retry_after_seconds))
            logger.info(
                "rate limited %s %s retry_after=%ds request_id=%s",
                request.method,
                path,
                retry_after,
                request_id(request),
            )
            return _error(
                request,
                429,
                1,
                "rate limit exceeded",
                {"Retry-After": str(retry_after)},
            )

    try:
        forward = await _attach_identities(
            ForwardRequest(
                method=request.method,
                url=_target_url(server.http_base_url, upstream_path, request),
                # Drop Host (httpx sets it from the upstream URL), any forged
                # X-Avernet-Principal, and merge the A2A-Extensions list
                # lines (never collapse to the last line).
                headers=_forward_headers(request),
            ),
            identities,
            signer=request.app.state.principal_signer,
            audience=server.name,
        )
    except Exception:
        logger.exception("principal signing failed")
        return _error(request, 500, 1, "principal signing failed")

    forward = replace(forward, body=await _request_body(request))
    try:
        cm = request.app.state.forwarder.forward(forward)
        upstream = await cm.__aenter__()
    except BaseException as exc:
        if forward.body is not None:
            await forward.body.aclose()
        if not isinstance(exc, Exception):
            raise
        logger.warning(
            "upstream unavailable for %s %s", request.method, path, exc_info=True
        )
        return _error(request, 502, 1, "upstream unavailable")

    async def stream() -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream.body:
                yield chunk
        finally:
            await cm.__aexit__(None, None, None)

    response = StreamingResponse(stream(), status_code=upstream.status_code)
    tenant, caller = _identity_label(identities)
    # The identity fields are the reason this line exists at all: an upstream can
    # report the tenant it was *told*, only the gateway can report the tenant it
    # *resolved*. ``duration_ms`` measures up to the upstream's response head —
    # the body is still streaming when this is written, so it is time-to-first-
    # byte, not the full transfer.
    #
    # The upstream URL carries the caller's query verbatim, and on this plane
    # that query can hold a credential — the socket relay's is the documented
    # case, but nothing stops an HTTP caller passing one the same way. The
    # filter installed for uvicorn's own request lines does not reach this
    # logger, so the value is redacted here, at the format site.
    logger.info(
        "forward %s %s -> %s status=%d duration_ms=%.1f tenant=%s caller=%s "
        "domain=%s server=%s request_id=%s",
        request.method,
        path,
        redact_credentials(forward.url),
        upstream.status_code,
        (time.perf_counter() - started) * 1000,
        tenant,
        caller,
        domain.name,
        server.name,
        request_id(request),
    )
    # Set raw headers directly so duplicate headers (Set-Cookie) survive verbatim.
    #
    # The one exception to verbatim relay is CORS. The browser talks to the
    # gateway's origin, so the edge is what decides which page may read this
    # response (``_cors.install_cors``); an upstream that also answers callers
    # directly sends its own ``Access-Control-*`` headers, and letting those
    # through would put two ``Access-Control-Allow-Origin`` values on the wire —
    # which a browser rejects exactly as it rejects none — or admit an origin the
    # edge does not. Dropped here rather than overwritten later so the middleware's
    # copy is the only one, whatever the upstream said.
    response.raw_headers = [
        (k.encode("latin-1"), v.encode("latin-1"))
        for k, v in upstream.headers
        if k.lower() not in CORS_RESPONSE_HEADERS
    ]
    return response
