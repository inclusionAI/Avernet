"""Small HTTP helpers shared by the BaaS journeys."""

from typing import Any

import httpx


def expect_json(response: httpx.Response, status: int = 200) -> dict[str, Any]:
    request = response.request
    assert response.status_code == status, (
        f"{request.method} {request.url.path}: expected {status}, got {response.status_code}"
    )
    return response.json()


def bearer(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}
