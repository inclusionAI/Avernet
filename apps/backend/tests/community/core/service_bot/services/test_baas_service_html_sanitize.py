"""Tests for _is_html_response and _sanitize_baas_error_text helpers.

These helpers detect and sanitise HTML response bodies returned by the BaaS
gateway before they reach the downstream application, preventing raw HTML from
being embedded into error messages and log lines.
"""

from __future__ import annotations

import pytest

from agentclaw.community.core.service_bot.services.baas_service import (
    _is_html_response,
    _sanitize_baas_error_text,
)


class TestIsHtmlResponse:
    @pytest.mark.parametrize(
        "text,expected",
        [
            ("<!DOCTYPE html>...", True),
            ("<!doctype HTML PUBLIC ...>", True),
            ("<html><body>...</body></html>", True),
            ("<HTML>...</HTML>", True),
            ("\n  <!DoCtYpE html>\n<html>...</html>", True),
            ('{"error": "not found"}', False),
            ("plain text error message", False),
            ("", False),
            ("   ", False),
            ("<not-html>something</not-html>", False),
        ],
    )
    def test_is_html_response(self, text: str, expected: bool):
        assert _is_html_response(text) == expected


class TestSanitizeBaasErrorText:
    def test_html_body_is_replaced_with_gateway_message(self):
        body = "<!DOCTYPE html><html><head><title>400</title></head><body>Bad Request</body></html>"
        result = _sanitize_baas_error_text(400, body)
        assert "HTML response from gateway" in result
        assert "400" in result
        assert "BaaS may be unreachable" in result
        # The raw HTML is wrapped in a repr preview; the message itself is
        # never bare HTML.
        assert not result.startswith("<!DOCTYPE"), "error must not be raw HTML"

    def test_html_body_includes_truncated_preview(self):
        body = "<!DOCTYPE html><html><body>specific rejection message</body></html>"
        result = _sanitize_baas_error_text(502, body)
        assert "specific rejection message" in result, (
            "preview must contain the short HTML body content"
        )

    def test_long_html_body_preview_is_capped_at_200_chars(self):
        body = "<!DOCTYPE html><html><body>" + ("a" * 500) + "</body></html>"
        result = _sanitize_baas_error_text(400, body)
        assert "HTML response from gateway" in result
        assert "</body></html>" not in result
        assert len(result) < 350

    def test_custom_prefix_is_respected(self):
        html_result = _sanitize_baas_error_text(
            400, "<html><body>Bad Request</body></html>", prefix="HTTP error"
        )
        assert html_result.startswith("HTTP error: 400 (HTML response from gateway")
        text_result = _sanitize_baas_error_text(
            400, '{"detail": "bad"}', prefix="HTTP error"
        )
        assert text_result == 'HTTP error: 400 - {"detail": "bad"}'

    def test_short_non_html_body_passed_through(self):
        body = '{"code": -1, "message": "invalid request"}'
        result = _sanitize_baas_error_text(400, body)
        assert body in result
        assert "HTML response from gateway" not in result

    def test_long_non_html_body_truncated(self):
        body = "x" * 600
        result = _sanitize_baas_error_text(400, body)
        assert result.endswith("...")
        assert len(result) < len(f"BaaS API error: 400 - {body}")
