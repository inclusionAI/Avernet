"""Share one model provider's request slots among the Bots on a local table."""
import argparse
from datetime import timezone
from email.utils import parsedate_to_datetime
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
import json
import math
import select
import socket
import threading
import time
from urllib.parse import urlsplit

from referee_turn import completion, next_move

ROUTES = {"/v1/responses": "/responses", "/v1/chat/completions": "/chat/completions"}
TEMPORARY = {429, 502, 503, 504}
PERMANENT_ERRORS = {"insufficient_quota", "billing_hard_limit_reached", "billing_not_active",
                    "model_not_found", "invalid_api_key", "permission_denied", "invalid_request_error"}
MAX_BODY = 16 * 1024 * 1024


def log_event(event, **fields):
    print(json.dumps({"event": event, "time": round(time.time(), 3), **fields}), flush=True)


def retry_delay(headers):
    if headers.get("x-should-retry", "").lower() == "false":
        return None
    delay = 2.0
    value = headers.get("Retry-After")
    try:
        if value is not None:
            try:
                delay = float(value)
            except ValueError:
                when = parsedate_to_datetime(value)
                delay = when.replace(tzinfo=when.tzinfo or timezone.utc).timestamp() - time.time()
        elif headers.get("retry-after-ms") is not None:
            delay = float(headers["retry-after-ms"]) / 1000
    except (ValueError, TypeError, OverflowError):
        return None
    return max(0, delay) if math.isfinite(delay) and delay <= 15 else None


def replayable_request(data):
    tools = data.get("tools") or []
    return not data.get("background") and isinstance(tools, list) and all(
        isinstance(tool, dict) and tool.get("type") == "function" for tool in tools
    )


def permanent_error(data):
    try:
        error = json.loads(data).get("error")
    except (ValueError, AttributeError):
        return None
    if isinstance(error, dict):
        for field in ("code", "type"):
            value = error.get(field)
            if isinstance(value, str) and value in PERMANENT_ERRORS:
                return value
    return None


class TableGateway(ThreadingHTTPServer):
    request_queue_size = 16

    def __init__(self, port, upstream, max_in_flight):
        url = urlsplit(upstream)
        loopback = url.hostname in {"127.0.0.1", "localhost", "::1"}
        if not url.hostname or (url.scheme != "https" and not (url.scheme == "http" and loopback)):
            raise ValueError("Use an HTTPS provider URL or a loopback HTTP provider")
        if url.username is not None or url.password is not None or url.query or url.fragment:
            raise ValueError("The provider base URL must contain only its origin and API path")
        if max_in_flight < 1:
            raise ValueError("max-in-flight must be positive")
        self.connection_class = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        self.upstream_host = url.hostname
        self.upstream_port = url.port
        self.prefix = url.path.rstrip("/")
        self.slots = threading.BoundedSemaphore(max_in_flight)
        self.sequence = count(1)
        super().__init__(("127.0.0.1", port), ModelRequest)
        if loopback and self.server_port == (url.port or (443 if url.scheme == "https" else 80)):
            self.server_close()
            raise ValueError("The provider and the table gateway must use different ports")


class ModelRequest(BaseHTTPRequestHandler):
    timeout = 120

    def log_message(self, *_):
        # Requests contain player cards and credentials. Only log the counters below.
        pass

    def reply_error(self, status, message):
        data = json.dumps({"error": {"message": message}}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def disconnected(self):
        ready, _, _ = select.select([self.connection], [], [], 0)
        try:
            return bool(ready) and not self.connection.recv(1, socket.MSG_PEEK)
        except ConnectionResetError:
            return True

    def forward(self, body, route, replayable, request_id):
        headers = {name: self.headers[name] for name in (
            "Authorization", "User-Agent", "OpenAI-Beta", "OpenAI-Organization", "OpenAI-Project",
            "Idempotency-Key", "X-Client-Request-Id", "Accept") if name in self.headers}
        headers["Content-Type"] = "application/json"
        for attempt in (1, 2):
            if self.disconnected():
                return
            upstream = self.server.connection_class(self.server.upstream_host, self.server.upstream_port, timeout=120)
            try:
                upstream.request("POST", self.server.prefix + route, body=body, headers=headers)
                response = upstream.getresponse()
                prefix = b""
                permanent = None
                if attempt == 1 and replayable and response.status in TEMPORARY:
                    delay = retry_delay(response.headers)
                    if delay is not None:
                        prefix = response.read(8193)
                        permanent = permanent_error(prefix)
                        if permanent:
                            log_event("provider_rejected", request=request_id, status=response.status, code=permanent)
                        if len(prefix) <= 8192 and not permanent:
                            log_event("model_retry", request=request_id, status=response.status, seconds=delay)
                            upstream.close()
                            time.sleep(delay)
                            continue
                # A 200 stream may already contain a generated answer or tool call.
                # Start delivery immediately. Never replay an accepted stream.
                self.send_response(response.status)
                for name in ("Content-Type", "Content-Encoding", "Content-Length", "Retry-After",
                             "retry-after-ms", "x-request-id"):
                    if name in response.headers:
                        self.send_header(name, response.headers[name])
                retry_hint = "false" if permanent else response.getheader("x-should-retry")
                if retry_hint:
                    self.send_header("x-should-retry", retry_hint)
                self.end_headers()
                self.sent_headers = True
                if prefix:
                    self.wfile.write(prefix)
                while chunk := response.read1(65536):
                    self.wfile.write(chunk)
                log_event("model_response", request=request_id, status=response.status, attempts=attempt)
                return
            finally:
                upstream.close()

    def do_POST(self):
        referee_route = self.path == "/referee/v1/chat/completions"
        short_player_route = self.path == "/players/v1/chat/completions"
        route = "/chat/completions" if referee_route or short_player_route else ROUTES.get(self.path)
        if route is None:
            return self.reply_error(404, "Unknown model endpoint")
        if not self.headers.get("Authorization"):
            return self.reply_error(401, "The client must supply its provider credential")
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self.reply_error(411, "Content-Length is required")
        if not 0 < length <= MAX_BODY:
            return self.reply_error(413, "Invalid request body size")
        body = self.rfile.read(length)
        try:
            data = json.loads(body)
        except ValueError:
            return self.reply_error(400, "Expected a JSON object")
        if not isinstance(data, dict) or len(body) != length:
            return self.reply_error(400, "Expected a complete JSON object")
        started = time.monotonic()
        request_id = next(self.server.sequence)
        if referee_route:
            move = next_move(data)
            if move:
                content_type, response = completion(data, move)
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)
                log_event("referee_continuation", request=request_id, action=move.name)
                return
        elif short_player_route:
            if not any(key in data for key in ("reasoning_effort", "thinking", "enable_thinking")):
                log_event("chat_reasoning_default", request=request_id, effort="none")
                data["reasoning_effort"] = "none"
                body = json.dumps(data, ensure_ascii=False).encode()
        if not self.server.slots.acquire(blocking=False):
            log_event("model_queued", request=request_id, route=route)
            while not self.server.slots.acquire(timeout=1):
                if self.disconnected():
                    log_event("model_disconnected", request=request_id)
                    return
        self.sent_headers = False
        try:
            log_event("model_slot", request=request_id, route=route, wait_ms=round(1000 * (time.monotonic() - started)))
            self.forward(body, route, replayable_request(data), request_id)
        except (BrokenPipeError, ConnectionResetError):
            log_event("model_disconnected", request=request_id)
        except (OSError, http.client.HTTPException):
            log_event("model_transport_error", request=request_id)
            if not self.sent_headers and not self.disconnected():
                self.reply_error(502, "The table could not complete the provider request")
        finally:
            self.server.slots.release()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", required=True, help="Original provider base URL, including its API prefix")
    parser.add_argument("--port", type=int, default=18761)
    parser.add_argument("--max-in-flight", type=int, default=2)
    args = parser.parse_args()
    try:
        with TableGateway(args.port, args.upstream, args.max_in_flight) as gateway:
            log_event("table_gateway_ready", port=gateway.server_port, max_in_flight=args.max_in_flight)
            gateway.serve_forever()
    except (ValueError, OSError) as error:
        parser.exit(2, f"{error}\n")
    except KeyboardInterrupt:
        pass
