"""The Open API internal-error code lives in the 40xxx class (ADR-0020).

A ``400`` response carrying a ``50xxx`` body code reads as two contradicting
classes to a client, so the former ``50001`` moved to ``40009``.
"""

from secbaas.community.api.open_api._codes import (
    OPEN_API_CODE_MESSAGES,
    RETIRED_INTERNAL_ERROR_50001,
    OpenAPICode,
    get_code_message,
)


def test_internal_error_is_in_the_40xxx_class() -> None:
    assert 40000 <= OpenAPICode.INTERNAL_ERROR <= 40999


def test_internal_error_is_no_longer_50001() -> None:
    assert OpenAPICode.INTERNAL_ERROR != RETIRED_INTERNAL_ERROR_50001


def test_internal_error_message_resolves() -> None:
    assert get_code_message(OpenAPICode.INTERNAL_ERROR) == "Internal error"
    assert OpenAPICode.INTERNAL_ERROR in OPEN_API_CODE_MESSAGES


def test_retired_code_is_documented_as_retired() -> None:
    """Old log lines stay recognisable, and the message says it is retired."""
    assert "retired" in get_code_message(RETIRED_INTERNAL_ERROR_50001).lower()


def test_no_emitted_code_is_in_the_500xx_class() -> None:
    """Guard: every live code class matches the status BaaS returns."""
    live = [v for k, v in vars(OpenAPICode).items() if not k.startswith("_")]
    offenders = [c for c in live if isinstance(c, int) and 50000 <= c <= 59999]
    assert not offenders, f"Open API codes in the retired 50xxx class: {offenders}"
