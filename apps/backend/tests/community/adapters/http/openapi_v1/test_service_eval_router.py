from starlette.requests import Request

import pytest

from agentclaw.community.adapters.http.openapi_v1.service_eval.router import (
    _environment_selector,
)
from agentclaw.community.core.service_bot.errors import ServicePublicationConflictError


def test_environment_selector_rejects_conflicting_duplicate_headers():
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [
                (b"x-eval-env-id", b"env-a"),
                (b"x-eval-env-id", b"env-b"),
            ],
        }
    )

    with pytest.raises(ServicePublicationConflictError):
        _environment_selector(request, None)
