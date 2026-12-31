"""Unit tests for proxypass JWT target binding and LOCAL_ path validation helpers."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest


class TestCheckTarget:
    def test_exact_string_match(self) -> None:
        from sandboxproxy.community.adapters.web.routes import _check_target

        assert _check_target("ARCA_1", "ARCA_1") is True
        assert _check_target("LOCAL_dev@tpl:8080", "LOCAL_dev@tpl:8080") is True

    def test_string_mismatch_and_prefix_no_match(self) -> None:
        from sandboxproxy.community.adapters.web.routes import _check_target

        assert _check_target("ARCA_1", "ARCA_2") is False
        assert _check_target("ARCA_1", "ARCA_10") is False
        assert _check_target("ARCA_10", "ARCA_1") is False

    def test_empty_values_rejected(self) -> None:
        from sandboxproxy.community.adapters.web.routes import _check_target

        assert _check_target("", "") is False
        assert _check_target("", "ARCA_1") is False
        assert _check_target("ARCA_1", "") is False
        assert _check_target([""], "") is False

    def test_list_match_and_mismatch(self) -> None:
        from sandboxproxy.community.adapters.web.routes import _check_target

        assert _check_target(["ARCA_1", "ARCA_2"], "ARCA_2") is True
        assert _check_target(["ARCA_1", "ARCA_2"], "ARCA_3") is False
        assert _check_target([], "ARCA_1") is False

    def test_list_ignores_non_string_items(self) -> None:
        from sandboxproxy.community.adapters.web.routes import _check_target

        assert _check_target([123, None, True, {"a": 1}], "123") is False
        assert _check_target([123, None, "ARCA_1"], "ARCA_1") is True

    @pytest.mark.parametrize(
        "claim",
        [None, 123, True, {"ARCA_1": True}, ("ARCA_1",)],
    )
    def test_non_str_non_list_claims_rejected(self, claim: Any) -> None:
        from sandboxproxy.community.adapters.web.routes import _check_target

        assert _check_target(claim, "ARCA_1") is False


class TestLocalTargetPathValidation:
    @pytest.mark.parametrize(
        "safe_path",
        [
            "/",
            "",
            "/v1/chat",
            "/static/app.v1.js",
            "/static/app%2Ev1.js",
            "/static/app%2ev1.js",
            "/files/report..2026.pdf",
            "/files/report%2E2026.pdf",
            "/files/.well-known/openid-configuration",
            "/api/items/hello%20world",
            "/api/items/a%2fb",
        ],
    )
    def test_allows_safe_paths(self, safe_path: str) -> None:
        from sandboxproxy.community.adapters.web.routes import (
            _is_safe_local_target_path,
        )

        assert _is_safe_local_target_path(safe_path) is True

    @pytest.mark.parametrize(
        "unsafe_path",
        [
            "..",
            "/..",
            "/../",
            "/../api/v1/secret",
            "/a/../b",
            "/a/b/..",
            "/..;foo/secret",
            "/a/..;/b",
            "/..#foo",
            "/..?foo",
            "/%2e%2e/secret",
            "/%2E%2E/secret",
            "/%2e./secret",
            "/.%2e/secret",
            "/.%2E/secret",
            "/%252e%252e/secret",
            "/%25252e%25252e/secret",
            "/%25252525252e%25252525252e/secret",
            "/%252525252561",
            "/..%2fsecret",
            "/..%2Fsecret",
            "/%2e%2e%2fsecret",
            "/%2E%2E%2Fsecret",
            "/%2e%2e%3bfoo/secret",
            "/..%23foo",
            "/..%3ffoo",
            "LOCAL_dev1%40tpl1:8080%2f%2e%2e/secret",
            "/foo\\bar",
            "/foo\\..\\bar",
            "/foo%5cbar",
            "/foo%5Cbar",
            "/foo%255cbar",
            "/foo\x00bar",
            "/foo%00bar",
            "/foo%2500bar",
            "/foo\rbar",
            "/foo\nbar",
            "/foo%0dbar",
            "/foo%0abar",
            "/foo%0D%0Abar",
        ],
    )
    def test_rejects_traversal_and_unsafe_paths(self, unsafe_path: str) -> None:
        from sandboxproxy.community.adapters.web.routes import (
            _is_safe_local_target_path,
        )

        assert _is_safe_local_target_path(unsafe_path) is False


class TestLocalEffectivePath:
    def test_joins_prefix_and_path(self) -> None:
        from sandboxproxy.community.adapters.web.routes import (
            _build_local_effective_path,
        )

        prefix = "/api/v1/paas/devices/dev1@tpl1/invoke-http/8080"
        assert _build_local_effective_path(prefix, "/v1/chat") == (
            "/api/v1/paas/devices/dev1@tpl1/invoke-http/8080/v1/chat"
        )
        assert _build_local_effective_path(prefix + "/", "/v1/chat") == (
            "/api/v1/paas/devices/dev1@tpl1/invoke-http/8080/v1/chat"
        )
        assert _build_local_effective_path(prefix, "v1/chat") == (
            "/api/v1/paas/devices/dev1@tpl1/invoke-http/8080/v1/chat"
        )
        assert _build_local_effective_path(prefix, "/") == (
            "/api/v1/paas/devices/dev1@tpl1/invoke-http/8080/"
        )
        assert _build_local_effective_path(prefix, "") == (
            "/api/v1/paas/devices/dev1@tpl1/invoke-http/8080/"
        )


class TestExtractRawTarget:
    @staticmethod
    def _req(raw_path: Any) -> Any:
        return SimpleNamespace(scope={"raw_path": raw_path})

    def test_extracts_raw_target_stripping_query(self) -> None:
        from sandboxproxy.community.adapters.web.routes import _extract_raw_target

        req = self._req(b"/proxypass/LOCAL_dev@tpl:8080/%2e%2e/secret?x=1")
        assert _extract_raw_target(req) == "LOCAL_dev@tpl:8080/%2e%2e/secret"

    def test_preserves_encoded_target_and_slash(self) -> None:
        from sandboxproxy.community.adapters.web.routes import _extract_raw_target

        req = self._req(b"/proxypass/LOCAL_dev%40tpl:8080%2f%2e/secret")
        assert _extract_raw_target(req) == "LOCAL_dev%40tpl:8080%2f%2e/secret"

    def test_returns_none_when_raw_path_absent_or_unmatched(self) -> None:
        from sandboxproxy.community.adapters.web.routes import _extract_raw_target

        assert _extract_raw_target(self._req(None)) is None
        assert _extract_raw_target(self._req(b"/other/path")) is None
