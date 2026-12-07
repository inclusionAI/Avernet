"""Scanner behind the no-outbound-5xx architecture rule (ADR-0020).

Kept as a pure function so it can be unit-tested against synthetic source. A
test that only ever sees a clean tree proves nothing; feeding it known
violations does.

Detected forms
--------------
1. ``status_code=500`` / ``status_code=status.HTTP_500_INTERNAL_SERVER_ERROR``
   as a keyword argument (``HTTPException``, ``JSONResponse``, ...).
2. A ``5xx`` literal passed positionally or by keyword to a response
   constructor such as ``StreamingResponse(body, 503)`` or
   ``JSONResponse(..., status_code=502)``.
3. ``.get(<key>, 500)`` defaults on status lookup tables.
4. ``http_status = 500`` class attributes on exception classes.

Deliberately NOT flagged: numeric literals in comparisons (``status in (500,
502)``) and ``.get()`` defaults that are the *only* way to express a table
miss — the caller must clamp them, and the unit tests in
``test_server_condition_defaults.py`` pin that behaviour. Callers that want a
strict scan pass ``allow_clamped_defaults=False``.
"""

from __future__ import annotations

import ast

_STATUS_HTTP_CONSTANTS = {
    "HTTP_500_INTERNAL_SERVER_ERROR",
    "HTTP_501_NOT_IMPLEMENTED",
    "HTTP_502_BAD_GATEWAY",
    "HTTP_503_SERVICE_UNAVAILABLE",
    "HTTP_504_GATEWAY_TIMEOUT",
}

# Constructors whose status argument becomes an outbound response status.
_RESPONSE_CONSTRUCTORS = {
    "StreamingResponse",
    "JSONResponse",
    "Response",
    "PlainTextResponse",
    "RedirectResponse",
    "FileResponse",
}


def _is_5xx_literal(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, int):
        return 500 <= node.value <= 599
    return False


def _is_5xx_status_attribute(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr in _STATUS_HTTP_CONSTANTS
    if isinstance(node, ast.Name):
        return node.id in _STATUS_HTTP_CONSTANTS
    return False


def _is_5xx_status_node(node: ast.AST) -> bool:
    return _is_5xx_literal(node) or _is_5xx_status_attribute(node)


def scan_source(
    text: str,
    *,
    allow_clamped_defaults: bool = False,
) -> list[tuple[int, str]]:
    """Return ``(lineno, reason)`` for every outbound ``5xx`` found in ``text``.

    ``text`` is a Python module source string. Parse errors are returned as a
    single finding so the caller does not silently pass on unparseable input.

    ``allow_clamped_defaults`` relaxes rule 3 for call sites that immediately
    pass the value through ``client_error_from_server_condition``. The
    repository scan sets it per file, so a clamped default is allowed only
    where the clamp is actually present (see the architecture test).
    """
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return [(exc.lineno or 0, f"could not parse source: {exc.msg}")]

    findings: list[tuple[int, str]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func_name = _call_name(node.func)

            for kw in node.keywords:
                if kw.arg == "status_code" and _is_5xx_status_node(kw.value):
                    findings.append(
                        (node.lineno, f"{func_name}(status_code=<5xx>) outbound status")
                    )

            if func_name in _RESPONSE_CONSTRUCTORS:
                for arg in node.args:
                    if _is_5xx_status_node(arg):
                        findings.append(
                            (node.lineno, f"{func_name}(<5xx> positional status)")
                        )

            # 3: .get(<key>, 500) status-table default.
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and len(node.args) >= 2
                and _is_5xx_status_node(node.args[1])
                and not allow_clamped_defaults
            ):
                findings.append((node.lineno, ".get(<key>, <5xx>) status default"))

        # 4: class-level http_status = <5xx>.
        if isinstance(node, ast.ClassDef):
            for stmt in node.body:
                if (
                    isinstance(stmt, ast.Assign)
                    and any(
                        isinstance(t, ast.Name) and t.id == "http_status"
                        for t in stmt.targets
                    )
                    and _is_5xx_status_node(stmt.value)
                ):
                    findings.append(
                        (stmt.lineno, f"{node.name}.http_status = <5xx> class default")
                    )

    return sorted(findings)


def _call_name(func: ast.AST) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return "<call>"
