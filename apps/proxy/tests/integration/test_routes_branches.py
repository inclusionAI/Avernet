"""Integration tests for proxypass route error/edge branches (bare resolver)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time

import pytest


def _sign(secret: str, payload: dict) -> str:
    def _b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    header_b64 = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload_b64 = _b64(json.dumps(payload).encode())
    sig = hmac.new(
        secret.encode(), f"{header_b64}.{payload_b64}".encode(), hashlib.sha256
    ).digest()
    return f"{header_b64}.{payload_b64}.{_b64(sig)}"


@pytest.fixture
def app(tmp_path, monkeypatch):
    secret = "route-secret"
    monkeypatch.setenv("SANDBOXPROXY_JWT_SECRET", secret)
    cfg = tmp_path / "application.yaml"
    cfg.write_text(
        "app_name: sandboxproxy\n"
        "user_config:\n"
        "  plugins:\n"
        "    resolver: prefix\n"
        "    relay_client: stub\n"
        "  jwt:\n"
        f"    secret: {secret}\n"
        "  aliyun_ack_cluster:\n"
        "    api_server: https://ack.internal.example\n"
        "  baas:\n"
        "    host: http://baas.internal.example\n"
        "  teclaw:\n"
        "    host: http://teclaw.internal.example\n"
    )
    monkeypatch.setenv("SANDBOXPROXY_CONFIG_PATH", str(cfg))

    from sandboxproxy.community.adapters.web import build_app
    from sandboxproxy.community.api.identity import resolve_instance_id
    from sandboxproxy.community.bootstrap import (
        ApplicationContainer,
        initialize_services,
    )
    from sandboxproxy.community.config import ConfigLoader

    loaded = ConfigLoader.load()
    container = ApplicationContainer()
    container.config.from_dict(
        {
            "user_config": loaded.user_config.model_dump(),
            "plugins": {"resolver": "prefix", "relay_client": "stub"},
            "instance": resolve_instance_id(),
        }
    )
    initialize_services(container)
    return build_app(container, loaded)


@pytest.fixture
def client(app):
    from starlette.testclient import TestClient

    with TestClient(app) as c:
        yield c


def _auth(token: str) -> dict:
    return {"X-PROXYPASS-TOKEN": token}


@pytest.mark.integration
class TestProxypassBranches:
    def test_options_preflight(self, client) -> None:
        token = _sign("route-secret", {"target": "ARCA_1", "exp": time.time() + 3600})
        resp = client.options("/proxypass/ARCA_1", headers=_auth(token))
        assert resp.status_code == 204

    def test_options_preflight_mismatched_target_403(self, client) -> None:
        token = _sign(
            "route-secret", {"target": "ARCA_OTHER", "exp": time.time() + 3600}
        )
        resp = client.options("/proxypass/ARCA_1", headers=_auth(token))
        assert resp.status_code == 403

    def test_unrouted_path_404(self, client) -> None:
        resp = client.get("/nonexistent")
        assert resp.status_code == 404

    def test_unsupported_target_400(self, client) -> None:
        token = _sign("route-secret", {"target": "FOO_123", "exp": time.time() + 3600})
        resp = client.get("/proxypass/FOO_123", headers=_auth(token))
        assert resp.status_code == 400

    def test_bad_arca_target_400(self, client) -> None:
        token = _sign("route-secret", {"target": "ARCA_", "exp": time.time() + 3600})
        resp = client.get("/proxypass/ARCA_", headers=_auth(token))
        assert resp.status_code == 400


@pytest.mark.integration
class TestLocalPathRewritingAndTraversal:
    """Verify LOCAL_ targets rewrite paths onto invoke-http and block traversal."""

    @staticmethod
    def _patch_forwarding(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
        import httpx

        from sandboxproxy.community.core.forwarding import ForwardingProxy

        calls: list[dict[str, object]] = []

        class _AsyncBody(httpx.AsyncByteStream):
            def __init__(self, body: bytes) -> None:
                self._body = body

            async def __aiter__(self):
                yield self._body

            async def aclose(self) -> None:
                pass

        async def _fake_forward(
            self,
            request,
            upstream_url: str,
            target_path: str,
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> httpx.Response:
            calls.append(
                {
                    "upstream_url": upstream_url,
                    "target_path": target_path,
                    "extra_headers": dict(extra_headers or {}),
                }
            )
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                stream=_AsyncBody(b'{"ok": true}'),
            )

        monkeypatch.setattr(ForwardingProxy, "forward", _fake_forward)
        return calls

    def test_local_target_rewrites_path_and_omits_prefix_header(
        self, client, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = self._patch_forwarding(monkeypatch)
        target = "LOCAL_dev1@tpl1:8080"
        token = _sign("route-secret", {"target": target, "exp": time.time() + 3600})

        resp = client.get(f"/proxypass/{target}/v1/chat", headers=_auth(token))
        assert resp.status_code == 200
        assert len(calls) == 1
        assert calls[0]["upstream_url"] == "http://baas.internal.example"
        assert (
            calls[0]["target_path"]
            == "/api/v1/paas/devices/dev1@tpl1/invoke-http/8080/v1/chat"
        )
        assert "x-local-path-prefix" not in calls[0]["extra_headers"]  # type: ignore[operator]

    @pytest.mark.parametrize(
        ("url_suffix", "expected_tail"),
        [
            ("/static/app.v1.js", "/static/app.v1.js"),
            ("/static/app%2Ev1.js", "/static/app.v1.js"),
            ("/static/app%2ev1.js", "/static/app.v1.js"),
            ("/files/report..2026.pdf", "/files/report..2026.pdf"),
            ("/files/report%2E2026.pdf", "/files/report.2026.pdf"),
            ("/", "/"),
            ("", "/"),
        ],
    )
    def test_local_target_allows_safe_paths(
        self,
        client,
        monkeypatch: pytest.MonkeyPatch,
        url_suffix: str,
        expected_tail: str,
    ) -> None:
        calls = self._patch_forwarding(monkeypatch)
        target = "LOCAL_dev1@tpl1:8080"
        token = _sign("route-secret", {"target": target, "exp": time.time() + 3600})

        resp = client.get(f"/proxypass/{target}{url_suffix}", headers=_auth(token))
        assert resp.status_code == 200
        assert len(calls) == 1
        assert (
            calls[0]["target_path"]
            == f"/api/v1/paas/devices/dev1@tpl1/invoke-http/8080{expected_tail}"
        )

    @pytest.mark.parametrize(
        "malicious_suffix",
        [
            "/%2e%2e/api/v1/secret",
            "/%2E%2E/api/v1/secret",
            "/a/%2e%2e/%2e%2e/secret",
            "/%2e./secret",
            "/.%2e/secret",
            "/%252e%252e/secret",
            "/%252525252561",
            "/..%2fsecret",
            "/..%2Fsecret",
            "/%2e%2e%2fsecret",
            "/..;foo/secret",
            "/..%23foo",
            "/..%3ffoo",
            "/foo%5cbar",
            "/foo%5Cbar",
            "/foo%00bar",
            "/foo%0dbar",
            "/foo%250dbar",
        ],
    )
    def test_local_target_rejects_encoded_traversal_400(
        self,
        client,
        monkeypatch: pytest.MonkeyPatch,
        malicious_suffix: str,
    ) -> None:
        calls = self._patch_forwarding(monkeypatch)
        target = "LOCAL_dev1@tpl1:8080"
        token = _sign("route-secret", {"target": target, "exp": time.time() + 3600})

        resp = client.get(
            f"/proxypass/{target}{malicious_suffix}", headers=_auth(token)
        )
        assert resp.status_code == 400
        assert calls == []

    @pytest.mark.parametrize(
        "raw_subpath",
        [
            "/../api/v1/secret",
            "/a/b/../../secret",
            "/a/..",
            "/..;foo/secret",
            "/..#foo",
            "/..?foo",
            "/foo\\bar",
            "/foo\x00bar",
            "/foo\rbar",
            "/foo%0abar",
            "/foo%0d%0abar",
        ],
    )
    async def test_local_target_rejects_literal_traversal_over_asgi_400(
        self,
        app,
        monkeypatch: pytest.MonkeyPatch,
        raw_subpath: str,
    ) -> None:
        """Exercise ASGI directly so client-side URL normalization cannot hide ``..``."""
        calls = self._patch_forwarding(monkeypatch)
        target = "LOCAL_dev1@tpl1:8080"
        token = _sign("route-secret", {"target": target, "exp": time.time() + 3600})
        full_path = f"/proxypass/{target}{raw_subpath}"

        status_codes: list[int] = []

        async def _receive() -> dict[str, object]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def _send(message: dict[str, object]) -> None:
            if message["type"] == "http.response.start":
                status_codes.append(int(message["status"]))  # type: ignore[arg-type]

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": full_path,
            "raw_path": full_path.encode("latin-1"),
            "query_string": b"",
            "headers": [(b"x-proxypass-token", token.encode("ascii"))],
        }
        await app(scope, _receive, _send)
        assert status_codes == [400]
        assert calls == []

    def test_local_target_rejects_encoded_hostport_and_dotdot_bypass_400(
        self, client, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = self._patch_forwarding(monkeypatch)
        target = "LOCAL_dev1@tpl1:8080"
        token = _sign("route-secret", {"target": target, "exp": time.time() + 3600})

        resp = client.get(
            "/proxypass/LOCAL_dev1%40tpl1:8080%2f%2e%2e/secret",
            headers=_auth(token),
        )
        assert resp.status_code == 400
        assert calls == []
