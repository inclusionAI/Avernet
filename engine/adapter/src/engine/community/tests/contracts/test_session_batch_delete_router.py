"""POST /api/sessions/batch-delete: ownership scope + strict dry_run contract.

Bulk cleanup is destructive, so the HTTP boundary must be fail-closed:

* ``user_id`` / ``agent_id`` are mandatory — a missing scope is a 400, never an
  unscoped sweep across other users' sessions;
* ``dry_run`` must be a real JSON boolean — ``"false"`` / ``0`` / ``null`` are
  rejected with a 400 instead of being coerced into an executable delete;
* the validated scope is forwarded to the engine request unchanged.
"""
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from engine.community.api.session import router as session_router
from engine.community.core.session.models import SessionBatchDeleteRequest


class _FakeSessionApi:
    def __init__(self) -> None:
        self.requests: list[SessionBatchDeleteRequest] = []

    async def batch_delete(self, request: SessionBatchDeleteRequest) -> dict:
        self.requests.append(request)
        return {
            "ok": True,
            "dryRun": request.dry_run,
            "scanned": 1,
            "matched": 1,
            "candidates": 1,
            "deleted": 0,
            "failed": 0,
            "skippedActive": 0,
            "skippedSystem": 0,
            "skippedNonMatch": 0,
            "skippedOutOfScope": 0,
            "limitReached": False,
            "maxDeletes": request.max_deletes,
            "failures": [],
        }


def _app(api: Any, monkeypatch) -> FastAPI:
    monkeypatch.setattr(session_router, "_get_session_api", lambda engine: api)
    monkeypatch.setattr(session_router, "check_capability", lambda capability: None)
    app = FastAPI()
    app.include_router(session_router.router)
    return app


async def _post(app: FastAPI, body: dict) -> httpx.Response:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        return await http.post("/api/sessions/batch-delete", json=body)


def _valid_body(**overrides: Any) -> dict:
    body = {
        "user_id": "user-1",
        "agent_id": "agent-1",
        "query": "temp",
        "dry_run": True,
    }
    body.update(overrides)
    return body


@pytest.mark.parametrize("missing", ["user_id", "agent_id"])
async def test_missing_scope_is_rejected_before_dispatch(monkeypatch, missing):
    api = _FakeSessionApi()
    app = _app(api, monkeypatch)
    body = _valid_body()
    body.pop(missing)

    response = await _post(app, body)

    assert response.status_code == 400
    assert missing in response.json()["detail"]
    assert api.requests == []


@pytest.mark.parametrize("dry_run", ["false", "true", 0, 1, None, [], {}])
async def test_non_boolean_dry_run_is_rejected_fail_closed(monkeypatch, dry_run):
    api = _FakeSessionApi()
    app = _app(api, monkeypatch)

    response = await _post(app, _valid_body(dry_run=dry_run))

    assert response.status_code == 400
    assert response.json()["detail"] == "dry_run must be a boolean"
    # Never reach the engine: a non-boolean must not be coerced into a delete.
    assert api.requests == []


async def test_scope_and_boolean_dry_run_are_forwarded(monkeypatch):
    api = _FakeSessionApi()
    app = _app(api, monkeypatch)

    response = await _post(
        app,
        _valid_body(dry_run=False, keys=["agent:agent-1:session:s1:user:user-1"]),
    )

    assert response.status_code == 200
    assert response.json()["success"] is True
    assert len(api.requests) == 1
    forwarded = api.requests[0]
    assert forwarded.user_id == "user-1"
    assert forwarded.agent_id == "agent-1"
    assert forwarded.dry_run is False
    assert forwarded.keys == ["agent:agent-1:session:s1:user:user-1"]


class _FakeSession:
    """Minimal session stand-in; ``has_active_run`` is engine-specific."""

    def __init__(self, session_id: str, has_active_run: bool | None = True) -> None:
        self.id = session_id
        self.title = session_id
        self.user_id = "user-1"
        self.agent_id = "agent-1"
        self.model = None
        self.permission_mode = None
        self.cwd = None
        self.created_at = None
        self.updated_at = None
        self.message_count = 0
        self.runtime = None
        self.last_message = None
        self.ext_info = None
        if has_active_run is not None:
            self.has_active_run = has_active_run


class _FakeListApi:
    def __init__(self, sessions: list[_FakeSession]) -> None:
        self.sessions = sessions

    async def list(self, request):
        return list(self.sessions)


async def _get(app: FastAPI, params: dict) -> httpx.Response:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        return await http.get("/api/sessions", params=params)


async def test_fuzzy_search_exposes_has_active_run_only_on_query_path(monkeypatch):
    api = _FakeListApi([_FakeSession("s1", has_active_run=True)])
    app = _app(api, monkeypatch)

    plain = await _get(app, {"limit": 10})
    assert plain.status_code == 200
    assert "has_active_run" not in plain.json()["data"][0]

    searched = await _get(app, {"limit": 10, "q": "s1"})
    assert searched.status_code == 200
    assert searched.json()["data"][0]["has_active_run"] is True


async def test_fuzzy_search_tolerates_sessions_without_the_attribute(monkeypatch):
    api = _FakeListApi([_FakeSession("s1", has_active_run=None)])
    app = _app(api, monkeypatch)

    response = await _get(app, {"limit": 10, "q": "s1"})

    assert response.status_code == 200
    assert "has_active_run" not in response.json()["data"][0]


class _NoBatchApi:
    """Engine that does not implement bulk cleanup at all."""


class _NonDictApi:
    async def batch_delete(self, request):
        return ["not", "a", "dict"]


class _HttpErrorApi:
    async def batch_delete(self, request):
        from fastapi import HTTPException

        raise HTTPException(status_code=409, detail="conflict from engine")


class _RaisingApi:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    async def batch_delete(self, request):
        raise self.exc


async def test_engine_without_batch_delete_returns_501(monkeypatch):
    app = _app(_NoBatchApi(), monkeypatch)

    response = await _post(app, _valid_body())

    assert response.status_code == 501
    assert response.json()["detail"] == "Session engine does not support bulk cleanup"


async def test_non_dict_result_returns_501(monkeypatch):
    app = _app(_NonDictApi(), monkeypatch)

    response = await _post(app, _valid_body())

    assert response.status_code == 501


async def test_missing_criteria_returns_400(monkeypatch):
    app = _app(_FakeSessionApi(), monkeypatch)

    response = await _post(
        app,
        {"user_id": "user-1", "agent_id": "agent-1", "dry_run": True},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "query or keys is required for batch delete"


@pytest.mark.parametrize("max_deletes", [0, -1, 1001])
async def test_out_of_range_max_deletes_returns_400(monkeypatch, max_deletes):
    api = _FakeSessionApi()
    app = _app(api, monkeypatch)

    response = await _post(app, _valid_body(max_deletes=max_deletes))

    assert response.status_code == 400
    assert response.json()["detail"] == "max_deletes must be between 1 and 1000"
    assert api.requests == []


@pytest.mark.parametrize("exc", [ConnectionError("down"), TimeoutError("slow")])
async def test_gateway_unavailable_returns_503(monkeypatch, exc):
    app = _app(_RaisingApi(exc), monkeypatch)

    response = await _post(app, _valid_body())

    assert response.status_code == 503
    assert response.json()["detail"] == "Session gateway unavailable"


async def test_unexpected_engine_error_returns_500(monkeypatch):
    app = _app(_RaisingApi(RuntimeError("boom")), monkeypatch)

    response = await _post(app, _valid_body())

    assert response.status_code == 500
    assert "boom" in response.json()["detail"]


async def test_engine_http_exception_is_passed_through(monkeypatch):
    app = _app(_HttpErrorApi(), monkeypatch)

    response = await _post(app, _valid_body())

    assert response.status_code == 409
    assert response.json()["detail"] == "conflict from engine"
