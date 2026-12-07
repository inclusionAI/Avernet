"""Open API error codes.

Error code ranges (modeled after HTTP status):
- 0       : Success (HTTP 200)
- 40xxx   : Client parameter / request-processing error (HTTP 400)
- 401xx   : Authentication failure (HTTP 401)
- 403xx   : Authorization failure (HTTP 403)
- 50xxx   : **retired** — BaaS never answers with HTTP 5xx (ADR-0020), so a
            server-internal failure is reported as 400 + ``40009``
- 60xxx   : Business-defined error (HTTP 4xx)
"""


class OpenAPICode:
    """Error code constants."""

    SUCCESS = 0
    INVALID_PARAM = 40001
    PARAM_MISSING = 40002
    # Formerly 50001. BaaS never returns a 5xx status (ADR-0020), so the
    # code's leading digits now match the 400 it is returned with.
    INTERNAL_ERROR = 40009
    TOKEN_MISSING = 40101
    TOKEN_EXPIRED = 40102
    TOKEN_INVALID = 40103
    FORBIDDEN = 40301
    BUSINESS_ERROR = 60001
    RESULT_NOT_READY = 60101


# Retired code kept only so operators can recognise old log lines. It is not
# emitted by any endpoint.
RETIRED_INTERNAL_ERROR_50001 = 50001


OPEN_API_CODE_MESSAGES: dict[int, str] = {
    0: "Success",
    40001: "Invalid parameter",
    40002: "Missing parameter",
    40009: "Internal error",
    40101: "Token missing",
    40102: "Token expired",
    40103: "Token invalid",
    40301: "Forbidden",
    50001: "Internal error (retired code; always returned as HTTP 400)",
    60001: "Business error",
    60101: "Result not ready",
}


def get_code_message(code: int) -> str:
    """Get the message for an error code."""
    return OPEN_API_CODE_MESSAGES.get(code, "Unknown error")
