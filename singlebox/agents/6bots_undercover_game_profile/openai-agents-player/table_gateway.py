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

from native_calls import matches_native_call, repair_request, repaired_native_frame
from native_referee import prepare_native
from referee_model import ACTIONS, bind_decision, decision_request, observation
from referee_turn import completion, next_move

MAX_NATIVE_REPLY_BYTES = 2 * 1024 * 1024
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

    def __init__(self, port, upstream, max_in_flight, *, local_no_auth=False):
        url = urlsplit(upstream)
        loopback = url.hostname in {"127.0.0.1", "localhost", "::1"}
        if not url.hostname or (url.scheme != "https" and not (url.scheme == "http" and loopback)):
            raise ValueError("Use an HTTPS provider URL or a loopback HTTP provider")
        if url.username is not None or url.password is not None or url.query or url.fragment:
            raise ValueError("The provider base URL must contain only its origin and API path")
        if local_no_auth and not loopback:
            raise ValueError("An anonymous model provider must be on loopback")
        self.local_no_auth = local_no_auth
        if max_in_flight < 1:
            raise ValueError("max-in-flight must be positive")
        self.connection_class = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        self.upstream_host = url.hostname
        self.upstream_port = url.port
        self.prefix = url.path.rstrip("/")
        self.native_prefix = self.prefix.removesuffix("/v1") if loopback else None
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

    def forward(self, body, route, replayable, request_id, *, native=False):
        headers = {name: self.headers[name] for name in (
            "Authorization", "User-Agent", "OpenAI-Beta", "OpenAI-Organization", "OpenAI-Project",
            "Idempotency-Key", "X-Client-Request-Id", "Accept") if name in self.headers}
        headers["Content-Type"] = "application/json"
        for attempt in (1, 2):
            if self.disconnected():
                return
            upstream = self.server.connection_class(self.server.upstream_host, self.server.upstream_port, timeout=120)
            try:
                base = self.server.native_prefix if native else self.server.prefix
                upstream.request(self.command, base + route, body=body, headers=headers)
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

    def send_move(self, data, move, model):
        content_type, result = completion(data, move, model=model)
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(result)))
        self.end_headers()
        self.sent_headers = True
        self.wfile.write(result)

    def ask_referee_model(self, payload, timeout):
        upstream = self.server.connection_class(self.server.upstream_host, self.server.upstream_port, timeout=timeout)
        try:
            headers = {"Content-Type": "application/json"}
            if self.headers.get("Authorization"):
                headers["Authorization"] = self.headers["Authorization"]
            upstream.request("POST", self.server.prefix + "/chat/completions", json.dumps(payload).encode(), headers)
            response = upstream.getresponse()
            return response.status, response.read(65537)
        finally:
            upstream.close()

    def request_decision(self, data, facts, request_id):
        model = data.get("model")
        if not isinstance(model, str) or not model:
            return self.reply_error(400, "A referee model is required")
        payload = decision_request(model, facts)
        deadline = time.monotonic() + 120
        for attempt in (1, 2):
            timeout = deadline - time.monotonic()
            if self.disconnected():
                return
            if timeout <= 0:
                return self.reply_error(504, "The referee model decision timed out")
            status, raw = self.ask_referee_model(payload, timeout)
            if status != 200:
                return self.reply_error(status, "The model provider could not choose a referee action")
            choice = "invalid"
            try:
                if len(raw) > 65536:
                    raise ValueError("Oversized completion")
                result = json.loads(raw)["choices"][0]
                if result["finish_reason"] != "stop":
                    raise ValueError("Incomplete model decision")
                answer = json.loads(result["message"]["content"])
                if isinstance(answer, dict) and answer.get("action") in ACTIONS:
                    choice = answer["action"]
                move = bind_decision(data, answer)
            except (ValueError, KeyError, IndexError, TypeError):
                log_event("referee_model_rejected", request=request_id, source=facts["source"], last=facts["last"],
                          action=choice, attempt=attempt)
                if attempt == 2:
                    return self.reply_error(422, "The referee model did not choose an authorized action")
                # No native action was issued. Let the model reconsider once without disclosing a valid choice.
                payload["messages"].append({"role": "user", "content":
                    f"Your choice ({choice}) could not be accepted for this receipt. Review the same facts and "
                    "choose a different action, or wait. Return one JSON object with the field action."})
                continue
            log_event("referee_model_decision", request=request_id, source=facts["source"], last=facts["last"],
                      action=choice, attempt=attempt)
            return self.send_move(data, move, model)

    def request_native_call(self, data, required, request_id):
        # No command reaches OpenClaw until the complete native model frame is checked.
        streamed = data.get("stream", True)
        payload = data
        deadline = time.monotonic() + 120
        for attempt in (1, 2):
            if self.disconnected():
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return self.reply_error(504, "The native referee call timed out")
            upstream = self.server.connection_class(self.server.upstream_host, self.server.upstream_port, timeout=remaining)
            try:
                headers = {"Content-Type": "application/json"}
                if self.headers.get("Authorization"):
                    headers["Authorization"] = self.headers["Authorization"]
                upstream.request("POST", self.server.native_prefix + "/api/chat",
                                 json.dumps(payload, ensure_ascii=False).encode(), headers)
                response = upstream.getresponse()
                if response.status != 200:
                    return self.reply_error(response.status, "The local native model could not answer the referee")
                raw = response.read(MAX_NATIVE_REPLY_BYTES + 1)
                content_type = response.getheader("Content-Type", "application/json")
            finally:
                upstream.close()
            typed = attempt == 2 and (required.action != "open-round" or required.verified_move is not None)
            accepted = None
            if len(raw) <= MAX_NATIVE_REPLY_BYTES:
                if typed:
                    accepted = repaired_native_frame(raw, streamed, required)
                    content_type = "application/x-ndjson" if streamed else "application/json"
                elif matches_native_call(raw, streamed, required):
                    accepted = raw
            if accepted is not None:
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(accepted)))
                self.end_headers()
                self.sent_headers = True
                self.wfile.write(accepted)
                encoding = "native"
                if typed:
                    encoding = {"await-eulogy": "model-text", "dispatch-eulogy": "model-reference",
                                "finish": "model-reference"}.get(
                        required.action, "model-argv")
                if typed and required.verified_move is not None:
                    encoding = "model-reference"
                log_event("native_call_verified", request=request_id, action=required.action,
                          attempt=attempt, encoding=encoding)
                return
            log_event("native_call_rejected", request=request_id, action=required.action, attempt=attempt)
            if attempt == 1:
                messages = data["messages"]
                user = next(m for m in reversed(messages) if m["role"] == "user")
                if required.action == "open-round" and required.verified_move is None:
                    instructions = [m for m in messages if m["role"] in ("system", "developer")]
                    data["messages"] = [*instructions, user, *messages[-2:]]
                else:
                    payload = repair_request(data, required)
        self.reply_error(422, "The native model did not deliver the verified referee action")

    def do_GET(self):
        if self.path not in ("/referee-native/api/tags", "/referee-native/api/version") or self.server.native_prefix is None:
            return self.send_error(501, "Unsupported method ('GET')")
        if not self.server.local_no_auth and not self.headers.get("Authorization"):
            return self.reply_error(401, "The client must supply its provider credential")
        self.sent_headers = False
        try:
            self.forward(None, self.path.removeprefix("/referee-native"), False, next(self.server.sequence), native=True)
        except (OSError, http.client.HTTPException):
            if not self.sent_headers and not self.disconnected():
                self.reply_error(502, "The table could not reach the local model server")

    def do_POST(self):
        native = self.server.native_prefix is not None and self.path in (
            "/referee-native/api/chat", "/referee-native/api/show")
        referee_route = self.path == "/referee/v1/chat/completions"
        model_route = self.path == "/referee-model/v1/chat/completions"
        text_player = self.path == "/text-player/v1/chat/completions"
        short_player_route = self.path == "/players/v1/chat/completions" or text_player
        route = "/chat/completions" if referee_route or model_route or short_player_route else ROUTES.get(self.path)
        if native:
            route = self.path.removeprefix("/referee-native")
        if route is None:
            return self.reply_error(404, "Unknown model endpoint")
        if not self.server.local_no_auth and not self.headers.get("Authorization"):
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
        required_call = None
        if native and route == "/api/chat":
            kind, required_call = prepare_native(data) or (None, None)
            if kind:
                log_event("native_referee_context", request=request_id, kind=kind)
                body = json.dumps(data, ensure_ascii=False).encode()
        elif referee_route:
            move = next_move(data)
            if move:
                self.send_move(data, move, "local/referee-continuation")
                log_event("referee_continuation", request=request_id, action=move.name)
                return
        elif short_player_route:
            if text_player:
                # The four stock game players specify one text artifact per activation.
                for field in ("tools", "tool_choice", "parallel_tool_calls", "functions", "function_call"):
                    data.pop(field, None)
            if not any(key in data for key in ("reasoning_effort", "thinking", "enable_thinking")):
                log_event("chat_reasoning_default", request=request_id, effort="none")
                data["reasoning_effort"] = "none"
            body = json.dumps(data, ensure_ascii=False).encode()
        try:
            facts = observation(data) if model_route else None
        except ValueError:
            return self.reply_error(422, "The current referee tool receipt is unconfirmed")
        if not self.server.slots.acquire(blocking=False):
            log_event("model_queued", request=request_id, route=route)
            while not self.server.slots.acquire(timeout=1):
                if self.disconnected():
                    log_event("model_disconnected", request=request_id)
                    return
        self.sent_headers = False
        try:
            log_event("model_slot", request=request_id, route=route, wait_ms=round(1000 * (time.monotonic() - started)))
            if required_call:
                self.request_native_call(data, required_call, request_id)
            elif facts is None:
                self.forward(body, route, replayable_request(data), request_id, native=native)
            else:
                self.request_decision(data, facts, request_id)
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
    parser.add_argument("--local-no-auth", action="store_true",
                        help="Accept calls without Authorization for a local model server on loopback")
    args = parser.parse_args()
    try:
        with TableGateway(args.port, args.upstream, args.max_in_flight, local_no_auth=args.local_no_auth) as gateway:
            log_event("table_gateway_ready", port=gateway.server_port, max_in_flight=args.max_in_flight)
            gateway.serve_forever()
    except (ValueError, OSError) as error:
        parser.exit(2, f"{error}\n")
    except KeyboardInterrupt:
        pass
