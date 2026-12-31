"""HTTP and WebSocket routes for the sandbox-proxy."""

from __future__ import annotations

import asyncio
import urllib.parse
from typing import Any, cast

import httpx
import websockets.asyncio.client
from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import JSONResponse
from websockets.exceptions import ConnectionClosed, InvalidHandshake

from sandboxproxy.community.bootstrap import ApplicationContainer
from sandboxproxy.community.config import Config
from sandboxproxy.community.logger import get_logger

logger = get_logger("routes")


def build_router(container: ApplicationContainer, loaded: Config) -> APIRouter:
    router = APIRouter()
    jwt_verifier = container.jwt_verifier()
    relay_secret = loaded.user_config.jwt.secret

    def _verify_token(headers: Any, path: str) -> dict[str, Any] | None:
        from sandboxproxy.community.core.authn.relay_auth import extract_token

        token = extract_token(headers, path)
        if not token:
            return None
        return cast(dict[str, Any] | None, jwt_verifier.verify(token))

    def _auth(request: Request) -> dict[str, Any] | None:
        return _verify_token(request.headers, str(request.url))

    @router.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/hello")
    async def hello() -> dict[str, str]:
        return {"status": "healthy", "message": "sandboxproxy"}

    @router.api_route(
        "/proxypass/{target:path}",
        methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"],
    )
    async def proxypass(request: Request, target: str) -> Any:
        payload = _auth(request)
        if payload is None:
            return JSONResponse({"detail": "unauthorized"}, status_code=401)

        target_hostport, sep, path = target.partition("/")
        target_path = "/" + path if sep else "/"

        if not _check_target(payload.get("target"), target_hostport):
            logger.warning("proxypass rejected: target not authorized")
            return JSONResponse({"detail": "forbidden"}, status_code=403)

        if request.method == "OPTIONS":
            return JSONResponse(content=None, status_code=204)

        resolver = container.target_resolver()
        forwarding = container.forwarding()

        try:
            resolved = await resolver.resolve(target_hostport)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        except RuntimeError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=502)

        effective_path = target_path
        local_path_prefix = resolved.get("local_path_prefix")
        if local_path_prefix:
            raw_target = _extract_raw_target(request)
            if not _is_safe_local_target_path(target_path) or (
                raw_target is not None and not _is_safe_local_target_path(raw_target)
            ):
                logger.warning("proxypass rejected: unsafe local target path")
                return JSONResponse({"detail": "invalid target path"}, status_code=400)
            effective_path = _build_local_effective_path(local_path_prefix, target_path)

        upstream = _upstream_url(resolved)
        extra = _extra_headers(resolved)
        try:
            upstream_resp = await forwarding.forward(
                request, upstream, effective_path, extra_headers=extra
            )
        except httpx.HTTPError as exc:
            logger.warning("forward failed: %s", exc)
            return JSONResponse({"detail": "upstream unreachable"}, status_code=502)
        return _to_streaming_response(upstream_resp)

    @router.websocket("/proxypass/{target:path}")
    async def proxypass_ws(websocket: WebSocket, target: str) -> None:
        await websocket.accept()
        # Parity with HTTP /proxypass: the handshake must carry an HS256 JWT
        # signed with the shared secret and authorized for the requested target.
        # Reject before resolving the target so an unauthorized client can never
        # drive an upstream connection.
        payload = _verify_token(websocket.headers, str(websocket.url))
        if payload is None:
            logger.warning("proxypass ws rejected: unauthorized")
            await websocket.close(code=4401)
            return
        target_hostport, sep, path = target.partition("/")
        target_path = "/" + path if sep else "/"
        if not _check_target(payload.get("target"), target_hostport):
            logger.warning("proxypass ws rejected: target not authorized")
            await websocket.close(code=4403)
            return
        if target_hostport.startswith("LOCAL_"):
            logger.warning("proxypass ws rejected: LOCAL target requires /wsrelay")
            await websocket.close(code=4400, reason="LOCAL target requires /wsrelay")
            return
        resolver = container.target_resolver()
        try:
            resolved = await resolver.resolve(target_hostport)
        except (ValueError, RuntimeError):
            await websocket.close(code=1008)
            return
        if resolved.get("local_path_prefix"):
            logger.warning(
                "proxypass ws rejected: local_path_prefix target requires /wsrelay"
            )
            await websocket.close(code=4400, reason="LOCAL target requires /wsrelay")
            return
        upstream = _upstream_url(resolved)
        ws_url = _to_ws_url(upstream, target_path)
        try:
            async with websockets.asyncio.client.connect(
                ws_url,
                additional_headers=_extra_headers(resolved),
                max_size=None,
            ) as upstream_ws:
                await _bridge(websocket, upstream_ws)
        except (TimeoutError, OSError, InvalidHandshake):
            logger.warning("upstream websocket %s failed", ws_url, exc_info=True)
            await websocket.close(code=1011)

    # -- relay endpoints (client → mng pairing) ---------------------------

    @router.websocket("/wsrelay/{session_id}")
    async def wsrelay(websocket: WebSocket, session_id: str) -> None:
        """Client side: authenticate, query BaaS route, then pair with mng."""
        from sandboxproxy.community.core.authn import authenticate_relay

        await websocket.accept()
        auth = authenticate_relay(
            websocket.headers, websocket.url.path, "wsrelay", relay_secret
        )
        if not auth.ok:
            await websocket.close(code=4401)
            return

        relay_server = container.relay_server()
        relay_client = container.relay_client()

        route_info = await relay_client.get_route_info(session_id)
        if route_info is None or route_info.get("status") != "active":
            await websocket.close(code=4503)
            return

        fut = await relay_server.connect_client(session_id)
        if fut is None:
            await websocket.close(code=1008)
            return
        mng_ws = await fut
        try:
            await _relay_bridge(websocket, mng_ws)
        finally:
            await relay_server.close_session(session_id)

    @router.websocket("/wsrevrelay/{session_id}")
    async def wsrevrelay(websocket: WebSocket, session_id: str) -> None:
        """Mng (reverse) side: authenticate, write active route, wait for client."""
        from sandboxproxy.community.core.authn import authenticate_relay

        await websocket.accept()
        auth = authenticate_relay(
            websocket.headers, websocket.url.path, "wsrevrelay", relay_secret
        )
        if not auth.ok:
            await websocket.close(code=4401)
            return

        relay_server = container.relay_server()
        if not await relay_server.register_mng(session_id):
            await websocket.close(code=4502)
            return
        relay_server.signal_mng_ready(session_id, websocket)
        fut = await relay_server.wait_for_client(session_id)
        if fut is None:
            await websocket.close()
            return
        client_ws = await fut
        try:
            await _relay_bridge(websocket, client_ws)
        finally:
            await relay_server.close_session(session_id)

    return router


def _upstream_url(resolved: dict[str, str]) -> str:
    pod_ip = resolved.get("pod_ip")
    if pod_ip:
        port = resolved.get("pod_port", "")
        host = f"{pod_ip}:{port}" if port else pod_ip
        scheme = resolved.get("pod_scheme", "http")
        if host.startswith(("http://", "https://")):
            return host
        return f"{scheme}://{host}"
    host = (
        resolved.get("arca_host")
        or resolved.get("teclaw_host")
        or resolved.get("baas_host")
        or ""
    )
    if not host.startswith(("http://", "https://")):
        host = "https://" + host
    return host


def _to_ws_url(upstream: str, target_path: str) -> str:
    url = upstream.rstrip("/") + target_path
    if url.startswith("http://"):
        return "ws://" + url[len("http://") :]
    if url.startswith("https://"):
        return "wss://" + url[len("https://") :]
    return url


def _check_target(jwt_target: Any, target_hostport: str) -> bool:
    """Return True iff the JWT ``target`` claim authorizes ``target_hostport``."""
    if not target_hostport:
        return False
    if isinstance(jwt_target, str):
        return bool(jwt_target) and jwt_target == target_hostport
    if isinstance(jwt_target, list):
        items: list[Any] = jwt_target
        return any(
            isinstance(item, str) and bool(item) and item == target_hostport
            for item in items
        )
    return False


_UNSAFE_LOCAL_PATH_CHARS = ("\x00", "\\", "\r", "\n")
_DOTDOT_SEGMENT_PREFIXES = ("..;", "..#", "..?")
_MAX_PATH_DECODE_ROUNDS = 5


def _has_dotdot_segment(path: str) -> bool:
    """Return True if any path segment is ``..`` or a ``..;``/``..#``/``..?`` variant."""
    return any(
        segment == ".." or segment.startswith(_DOTDOT_SEGMENT_PREFIXES)
        for segment in path.split("/")
    )


def _is_safe_local_target_path(target_path: str) -> bool:
    """Return False if ``target_path`` contains path traversal or unsafe sequences.

    Validates the raw path and every iterative percent-decoding round so normal
    filenames with percent-encoded dots (e.g. ``/static/app%2Ev1.js``) remain
    allowed while single- or multi-encoded ``..`` segments, backslashes, null
    bytes, CR/LF characters, and non-converging nested encodings are rejected.
    """
    current = target_path
    for _ in range(_MAX_PATH_DECODE_ROUNDS):
        if any(ch in current for ch in _UNSAFE_LOCAL_PATH_CHARS):
            return False
        if _has_dotdot_segment(current):
            return False
        decoded = urllib.parse.unquote(current)
        if decoded == current:
            return True
        current = decoded
    return False


def _extract_raw_target(request: Request) -> str | None:
    """Extract the pre-decoded target segment after ``/proxypass/`` from ASGI ``raw_path``."""
    raw_path = request.scope.get("raw_path")
    if not isinstance(raw_path, (bytes, bytearray)):
        return None
    decoded = raw_path.decode("latin-1").split("?", 1)[0]
    marker = "/proxypass/"
    idx = decoded.find(marker)
    if idx == -1:
        return None
    return decoded[idx + len(marker) :]


def _build_local_effective_path(local_path_prefix: str, target_path: str) -> str:
    """Join ``local_path_prefix`` with a validated ``target_path``."""
    suffix = target_path if target_path.startswith("/") else "/" + target_path
    return local_path_prefix.rstrip("/") + suffix


def _extra_headers(resolved: dict[str, str]) -> dict[str, str]:
    headers: dict[str, str] = {}
    for key in (
        "x-target-bot-id",
        "x-andc-target-service",
        "x-env-id",
        "x-agent-sandbox-id",
        "x-agent-sandbox-port",
        "x-agent-sandbox-api-key",
    ):
        if key in resolved:
            headers[key] = resolved[key]
    return headers


def _to_streaming_response(upstream_resp: httpx.Response) -> Any:
    from starlette.background import BackgroundTask
    from starlette.responses import StreamingResponse

    excluded = {
        "content-length",
        "transfer-encoding",
        "connection",
        "content-encoding",
    }
    headers = {
        k: v for k, v in upstream_resp.headers.items() if k.lower() not in excluded
    }
    return StreamingResponse(
        upstream_resp.aiter_raw(),
        status_code=upstream_resp.status_code,
        headers=headers,
        background=BackgroundTask(upstream_resp.aclose),
    )


async def _bridge(
    websocket: WebSocket,
    upstream_ws: websockets.asyncio.client.ClientConnection,
) -> None:
    """Forward WebSocket frames bidirectionally between client and upstream."""

    async def to_upstream() -> None:
        try:
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    break
                if message["type"] == "websocket.receive":
                    if "bytes" in message:
                        await upstream_ws.send(message["bytes"])
                    elif "text" in message:
                        await upstream_ws.send(message["text"])
        except ConnectionClosed:
            pass

    async def to_client() -> None:
        try:
            while True:
                data = await upstream_ws.recv()
                if isinstance(data, str):
                    await websocket.send_text(data)
                else:
                    await websocket.send_bytes(data)
        except ConnectionClosed as exc:
            code = exc.rcvd.code if exc.rcvd is not None else 1011
            try:
                await websocket.close(code=code)
            except RuntimeError:
                pass
        except RuntimeError:
            pass

    done, pending = await asyncio.wait(
        (
            asyncio.create_task(to_upstream()),
            asyncio.create_task(to_client()),
        ),
        return_when=asyncio.FIRST_COMPLETED,
    )
    for task in pending:
        task.cancel()
    for task in pending:
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass


async def _relay_bridge(a: WebSocket, b: WebSocket) -> None:
    from sandboxproxy.community.core.relay import bidirectional_forward

    await bidirectional_forward(a, b)
