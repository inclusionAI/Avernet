"""Exercise the optional shared model endpoint over real loopback HTTP."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
import time
import unittest
from unittest.mock import patch

from table_gateway import TableGateway


@contextmanager
def serving(server):
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def request(port, path="/v1/responses", body=b'{"model":"fixture"}', key="fixture"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + key}
    try:
        conn.request("POST", path, body=body, headers=headers)
        response = conn.getresponse()
        return response.status, response.read(), response.getheader("Retry-After")
    finally:
        conn.close()


class TableGatewayTest(unittest.TestCase):
    def setUp(self):
        self.seen = []
        self.replies = []
        case = self

        class Provider(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                case.seen.append((self.path, self.headers.get("Authorization"), body))
                status, headers, data = case.replies.pop(0)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        self.origin = self.enter_server(ThreadingHTTPServer(("127.0.0.1", 0), Provider))
        self.gateway = TableGateway(0, f"http://127.0.0.1:{self.origin}/account/v1", 2)
        self.port = self.enter_server(self.gateway)

    def enter_server(self, server):
        context = serving(server)
        port = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        return port

    def test_transient_rejection_replays_identical_request_at_most_once(self):
        for status, route in [(429, "responses"), (502, "chat/completions")]:
            with self.subTest(status=status):
                self.seen.clear()
                data = b'data: {"piece":1}\n\ndata: [DONE]\n\n'
                self.replies[:] = [(status, {"Retry-After": "0"}, b"busy"),
                                   (200, {"Content-Type": "text/event-stream"}, data)]
                body = b'{"model":"fixture","stream":true,"tools":[{"type":"function","name":"local"}]}'
                self.assertEqual(request(self.port, "/v1/" + route, body)[:2], (200, data))
                self.assertEqual(self.seen, [("/account/v1/" + route, "Bearer fixture", body)] * 2)

    def test_second_rejection_and_long_retry_after_reach_client(self):
        self.replies[:] = [(503, {"Retry-After": "0"}, b"busy"), (502, {}, b"still busy")]
        self.assertEqual(request(self.port)[:2], (502, b"still busy"))
        self.replies[:] = [(429, {"Retry-After": "180"}, b"wait")]
        self.assertEqual(request(self.port), (429, b"wait", "180"))
        self.assertEqual(len(self.seen), 3)

    def test_quota_auth_hosted_tools_and_accepted_stream_are_never_replayed(self):
        for status, body, reply in [
            (429, {}, b'{"error":{"type":"insufficient_quota"}}'),
            (401, {}, b"unauthorized"),
            (502, {"tools": [{"type": "web_search"}]}, b"unknown outcome"),
            (502, {"background": True}, b"unknown outcome"),
            (200, {"stream": True}, b'data: {"type":"response.failed"}\n\n'),
        ]:
            with self.subTest(status=status, body=body):
                previous = len(self.seen)
                self.replies[:] = [(status, {"Retry-After": "0"}, reply)]
                self.assertEqual(request(self.port, body=json.dumps(body).encode())[:2], (status, reply))
                self.assertEqual(len(self.seen), previous + 1)

    def test_unavailable_model_in_a_503_stops_sdk_and_gateway_retries(self):
        error = b'{"error":{"type":"new_api_error","code":"model_not_found"}}'
        self.replies[:] = [(503, {}, error)]
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("POST", "/v1/responses", b"{}", {"Authorization": "Bearer fixture"})
            response = conn.getresponse()
            self.assertEqual((response.status, response.read()), (503, error))
            self.assertEqual(response.getheader("x-should-retry"), "false")
        finally:
            conn.close()
        self.assertEqual(len(self.seen), 1)

    def test_four_seats_share_slots_and_keep_their_own_response(self):
        lock = threading.Lock()
        active = peak = 0

        class Limited(BaseHTTPRequestHandler):
            def do_POST(self):
                nonlocal active, peak
                body = self.rfile.read(int(self.headers["Content-Length"]))
                with lock:
                    active += 1
                    peak = max(peak, active)
                    status = 429 if active > 2 else 200
                try:
                    time.sleep(0.08)
                    self.send_response(status)
                    self.end_headers()
                    self.wfile.write(body)
                finally:
                    with lock:
                        active -= 1

            def log_message(self, *_):
                pass

        with serving(ThreadingHTTPServer(("127.0.0.1", 0), Limited)) as provider:
            with serving(TableGateway(0, f"http://127.0.0.1:{provider}/v1", 2)) as port:
                payloads = [json.dumps({"seat": seat}).encode() for seat in range(4)]
                with ThreadPoolExecutor(4) as callers:
                    results = list(callers.map(lambda body: request(port, body=body)[:2], payloads))
        self.assertEqual(results, [(200, body) for body in payloads])
        self.assertEqual(peak, 2)

    def test_stream_delivers_first_event_before_provider_finishes(self):
        release = threading.Event()
        first = b"data: first\n\n"
        last = b"data: [DONE]\n\n"

        class Streaming(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(first)
                release.wait(3)
                self.wfile.write(last)

            def log_message(self, *_):
                pass

        with serving(ThreadingHTTPServer(("127.0.0.1", 0), Streaming)) as origin:
            with serving(TableGateway(0, f"http://127.0.0.1:{origin}/v1", 2)) as port:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
                try:
                    conn.request("POST", "/v1/responses", b'{"stream":true}', {"Authorization": "Bearer fixture"})
                    response = conn.getresponse()
                    self.assertEqual(response.read(len(first)), first)
                    release.set()
                    self.assertEqual(response.read(), last)
                finally:
                    release.set()
                    conn.close()

    def test_short_chat_setting_only_fills_an_unset_player_option(self):
        with serving(TableGateway(0, f"http://127.0.0.1:{self.origin}/v1", 1)) as port:
            for route, payload, expected in [
                ("/players/v1/chat/completions", {}, {"reasoning_effort": "none"}),
                ("/players/v1/chat/completions", {"reasoning_effort": "low"}, {"reasoning_effort": "low"}),
                ("/players/v1/chat/completions", {"thinking": {"type": "enabled"}}, {"thinking": {"type": "enabled"}}),
                ("/v1/chat/completions", {}, {}), ("/referee/v1/chat/completions", {}, {}), ("/v1/responses", {}, {}),
            ]:
                with self.subTest(route=route, payload=payload):
                    self.replies.append((200, {}, b"ok"))
                    self.assertEqual(request(port, route, json.dumps(payload).encode())[0], 200)
                    self.assertEqual(json.loads(self.seen[-1][2]), expected)

    def test_provider_can_decline_retry_and_requests_use_only_model_endpoints(self):
        self.replies[:] = [(502, {"x-should-retry": "false"}, b"provider declined")]
        self.assertEqual(request(self.port)[:2], (502, b"provider declined"))
        self.assertEqual(request(self.port, "/v1/models")[0], 404)
        self.assertEqual(len(self.seen), 1)

    def test_slow_table_keeps_a_connected_seat_queued_until_a_slot_opens(self):
        self.replies[:] = [(200, {}, b"ballot")]
        acquire = self.gateway.slots.acquire
        elapsed = 0
        def slow_slot(blocking=True, timeout=None):
            nonlocal elapsed
            if not blocking:
                return False
            if timeout is not None:
                elapsed += timeout
                if elapsed < 90:
                    return False
            return acquire()
        with patch.object(self.gateway.slots, "acquire", side_effect=slow_slot):
            self.assertEqual(request(self.port)[:2], (200, b"ballot"))
        self.assertEqual(len(self.seen), 1)

    def test_abandoned_queued_call_never_reaches_provider(self):
        self.assertTrue(self.gateway.slots.acquire(timeout=1))
        self.assertTrue(self.gateway.slots.acquire(timeout=1))
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=1) as client:
                client.sendall(b"POST /v1/responses HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer fixture\r\nContent-Length: 2\r\n\r\n{}")
        finally:
            self.gateway.slots.release()
            self.gateway.slots.release()
        self.replies[:] = [(200, {}, b"available")]
        self.assertEqual(request(self.port)[:2], (200, b"available"))
        self.assertEqual(len(self.seen), 1)
