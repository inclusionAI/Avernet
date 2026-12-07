"""Meta-tests for the no-outbound-5xx scanner (ADR-0020).

The architecture rule is only as good as its scanner, so the scanner is fed
synthetic source containing each violation form. This is what makes the guard
test's own lines meaningful rather than "ran against a clean tree".
"""

import textwrap

import pytest

from tests.architecture._no_5xx_scanner import scan_source


def _scan(src: str, **kwargs) -> list[tuple[int, str]]:
    return scan_source(textwrap.dedent(src), **kwargs)


class TestKeywordStatus:
    def test_literal_500_is_flagged(self):
        findings = _scan(
            """
            def f():
                raise HTTPException(status_code=500, detail="boom")
            """
        )
        assert findings and "status_code=<5xx>" in findings[0][1]

    def test_status_constant_501_is_flagged(self):
        findings = _scan(
            """
            def f():
                raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED)
            """
        )
        assert findings

    @pytest.mark.parametrize("code", [502, 503, 504, 599])
    def test_every_5xx_is_flagged(self, code):
        findings = _scan(f"def f():\n    return JSONResponse(status_code={code})\n")
        assert findings

    def test_400_is_accepted(self):
        findings = _scan(
            """
            def f():
                raise HTTPException(status_code=400, detail="bad")
            """
        )
        assert findings == []


class TestResponseConstructorPositions:
    def test_positional_5xx_to_streaming_response_is_flagged(self):
        findings = _scan(
            """
            def f(status_code):
                return StreamingResponse(body, 503)
            """
        )
        assert findings and "positional" in findings[0][1]

    def test_4xx_positional_is_accepted(self):
        findings = _scan(
            """
            def f():
                return StreamingResponse(body, 404)
            """
        )
        assert findings == []

    def test_non_status_literal_is_not_flagged(self):
        """A chunk-size literal must not be mistaken for a status."""
        findings = _scan(
            """
            def f():
                return StreamingResponse(body, 4096)
            """
        )
        assert findings == []


class TestStatusTableDefaults:
    def test_get_default_500_is_flagged_by_default(self):
        findings = _scan(
            """
            STATUS = {}
            code = STATUS.get("X", 500)
            """
        )
        assert findings and ".get(" in findings[0][1]

    def test_get_default_allowed_when_explicitly_clamped(self):
        findings = _scan(
            """
            STATUS = {}
            code = STATUS.get("X", 500)
            """,
            allow_clamped_defaults=True,
        )
        assert findings == []

    def test_get_default_400_is_accepted(self):
        findings = _scan(
            """
            STATUS = {}
            code = STATUS.get("X", 400)
            """
        )
        assert findings == []


class TestClassAttributes:
    def test_http_status_5xx_is_flagged(self):
        findings = _scan(
            """
            class MyError(Exception):
                http_status = 500
            """
        )
        assert findings and "class default" in findings[0][1]

    def test_http_status_400_is_accepted(self):
        findings = _scan(
            """
            class MyError(Exception):
                http_status = 400
            """
        )
        assert findings == []


class TestRobustness:
    def test_comparison_literals_are_not_flagged(self):
        """Upstream mapping like ``status in (500, 502)`` is not a response."""
        findings = _scan(
            """
            def f(status):
                if status in (500, 502, 503):
                    return 1
            """
        )
        assert findings == []

    def test_unparseable_source_is_reported(self):
        findings = scan_source("def broken(:\n")
        assert findings and "could not parse" in findings[0][1]

    def test_findings_are_sorted_by_line(self):
        findings = _scan(
            """
            def a():
                raise HTTPException(status_code=500)

            def b():
                raise HTTPException(status_code=502)
            """
        )
        assert [line for line, _ in findings] == sorted(line for line, _ in findings)
