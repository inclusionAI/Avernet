"""Architecture rule: BaaS never emits an outbound 5xx status (ADR-0020).

Scans the HTTP delivery surface — ``adapters/web/**`` and the exception-status
modules — for any literal ``5xx`` that could become a response status. The two
retained ``.get(..., 500)`` table defaults are allowed only because the value
is immediately clamped by ``client_error_from_server_condition``; the check
verifies the clamp is actually present rather than trusting a comment.

Internal upstream mapping (``core/service/paas/_k8s_paas_service.py``) is not
scanned: it converts an upstream ``5xx`` into an internal error code and never
returns the status itself.
"""

from pathlib import Path

import pytest

from tests.architecture._no_5xx_scanner import scan_source

BAAS_ROOT = Path(__file__).resolve().parents[2]
SCRC = BAAS_ROOT / "src" / "secbaas" / "community"

SCANNED_ROOTS = [
    SCRC / "adapters" / "web",
    SCRC / "api",
    SCRC / "core" / "service" / "bot_session",
]

# Exact files that keep a literal 5xx lookup default. Each must also contain
# the clamp call, asserted below, so the allowance cannot silently go stale.
CLAMPED_DEFAULT_FILES = {
    SCRC / "adapters" / "web" / "routers" / "paas_service" / "paas_facade_router.py",
    SCRC / "adapters" / "web" / "app.py",
}

# The one sibling of the scanner helper module to skip (it is a test fixture,
# not source), plus caches.
_SKIP_PARTS = {"__pycache__"}


def _module_files() -> list[Path]:
    files: list[Path] = []
    for root in SCANNED_ROOTS:
        for path in sorted(root.rglob("*.py")):
            if _SKIP_PARTS & set(path.parts):
                continue
            files.append(path)
    return files


def test_scanner_finds_the_known_surfaces() -> None:
    """Guard against a bad root path silently scanning nothing."""
    files = _module_files()
    assert len(files) > 30, f"expected the web surface, found {len(files)} files"
    assert any(f.name == "app.py" for f in files)


def test_retained_defaults_are_really_clamped() -> None:
    """A literal 5xx default is only acceptable behind the clamp helper."""
    for path in CLAMPED_DEFAULT_FILES:
        source = path.read_text()
        assert "client_error_from_server_condition" in source, (
            f"{path.relative_to(BAAS_ROOT)} keeps a 5xx default without the clamp"
        )


def test_no_outbound_5xx_status() -> None:
    offenders: list[str] = []
    for path in _module_files():
        allow_defaults = path in CLAMPED_DEFAULT_FILES
        findings = scan_source(path.read_text(), allow_clamped_defaults=allow_defaults)
        for lineno, reason in findings:
            offenders.append(f"{path.relative_to(BAAS_ROOT)}:{lineno}: {reason}")

    assert not offenders, "outbound 5xx status found:\n" + "\n".join(offenders)


@pytest.mark.parametrize(
    "snippet",
    [
        "def f():\n    raise HTTPException(status_code=500)\n",
        "def f():\n    return StreamingResponse(body, 503)\n",
        "STATUS = {}\ncode = STATUS.get('X', 502)\n",
        "class E(Exception):\n    http_status = 500\n",
    ],
)
def test_guard_would_fail_on_injected_violation(snippet: str) -> None:
    """Demonstrates the guard's teeth without mutating the tree on disk."""
    assert scan_source(snippet), "scanner missed an injected violation"
