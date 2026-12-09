# /// script
# requires-python = ">=3.11"
# dependencies = ["opentelemetry-proto==1.42.1"]
# ///
"""Compare V1 response trace IDs to OTLP spans exported by the standalone BCS."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import sys
from threading import Thread
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1.trace_pb2 import Span

from sqlite_story_server import sqlite_server


ROUTE = "/collaboration/user/me"


def verify_traces(binary):
    batches = []

    class Collector(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != "/v1/traces":
                self.send_error(404)
                return
            batches.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.send_header("Content-Length", "0")
            self.end_headers()

    http = build_opener(ProxyHandler({}))
    expected_spans = {}
    with HTTPServer(("127.0.0.1", 0), Collector) as collector:
        thread = Thread(target=collector.serve_forever)
        thread.start()
        try:
            env = {
                "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"http://127.0.0.1:{collector.server_port}/v1/traces",
                "OTEL_SDK_DISABLED": "false",
                "NO_PROXY": "127.0.0.1",
                "no_proxy": "127.0.0.1",
            }
            with sqlite_server(binary, extra_env=env) as (base, _, _):
                for status, sampled in [(200, True), (401, True), (200, False)]:
                    trace_id = uuid4().hex
                    parent_id = uuid4().hex[:16]
                    headers = {"traceparent": f"00-{trace_id}-{parent_id}-{int(sampled):02x}"}
                    if status == 200:
                        headers["X-Mock-User-Id"] = "001"
                    else:
                        headers["Authorization"] = "Bearer rejected"
                    try:
                        response = http.open(Request(base + ROUTE, headers=headers), timeout=10)
                    except HTTPError as error:
                        response = error
                    with response:
                        assert response.status == status, (response.status, status)
                        body = json.load(response)
                    if sampled:
                        assert body["traceId"] == trace_id
                        expected_spans[trace_id] = (parent_id, status)
                    else:
                        assert "traceId" not in body
                        unsampled_id = trace_id
        finally:
            # Keep receiving until the BCS shutdown has flushed its batch exporter.
            collector.shutdown()
            thread.join()

    spans = [span for batch in batches
             for resource in ExportTraceServiceRequest.FromString(batch).resource_spans
             for scope in resource.scope_spans for span in scope.spans]
    assert all(span.trace_id.hex() != unsampled_id for span in spans), "unsampled trace exported"
    for trace_id, (parent_id, status) in expected_spans.items():
        matches = [span for span in spans if span.kind == Span.SPAN_KIND_SERVER
                   and span.trace_id.hex() == trace_id]
        assert len(matches) == 1, f"expected one server span for HTTP {status}, got {len(matches)}"
        span = matches[0]
        assert span.name == f"GET {ROUTE}" and span.parent_span_id.hex() == parent_id
        attrs = {attr.key: attr.value for attr in span.attributes}
        assert attrs["http.response.status_code"].int_value == status


if __name__ == "__main__":
    verify_traces(sys.argv[1])
