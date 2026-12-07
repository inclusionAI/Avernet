"""DELETE /api/sessions/{id}: disambiguate missing session from delete failure.

The plugin ``delete`` contract returns ``False`` both for a session that does
not exist and for an operational failure. The router previously mapped both to
one ambiguous 404 ``"Session not found or delete failed"``; the OCB backend
cannot tell the cases apart, so every idempotent re-delete surfaced as an
online ERROR and a user-visible failure. These tests pin the re-list
disambiguation: still listed → 500, already gone → unambiguous 404, deleted →
200 unchanged.
"""
from datetime import datetime
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI

from engine.community.api.session import router as session_router
from engine.community.core.session.models import (
    Session,
    SessionDeleteRequest,
    SessionListRequest,
)

_SESSION_ID = "agent:main:session:71280276-0844-4801-9a6c-139a15386e8c:user:wb499845"


class _FakeSessionApi:
    def __init__(self, delete_ok: bool, listed_sessions: list[Session]):
        self.delete_ok = delete_ok
        self.listed_sessions = listed_sessions
        self.delete_requests: list[SessionDeleteRequest] = []
        self.list_requests: list[SessionListRequest] = []

    async def delete(self, request: SessionDeleteRequest) -> bool:
        self.delete_requests.append(request)
        return self.delete_ok

    async def list(self, request: SessionListRequest) -> list[Session]:
        self.list_requests.append(request)
        return self.listed_sessions


def _session(session_id: str) -> Session:
    now = datetime(2026, 12, 7, 10, 53, 45)
    return Session(
        id=session_id,
        key=session_id,
        user_id="wb499845",
        title="owned chat",
        created_at=now,
        updated_at=now,
    )


def _app(api: _FakeSessionApi, monkeypatch) -> FastAPI:
    monkeypatch.setattr(session_router, "_get_session_api", lambda engine: api)
    monkeypatch.setattr(session_router, "check_capability", lambda capability: None)
    app = FastAPI()
    app.include_router(session_router.router)
    return app


@pytest.mark.parametrize(
    "path_session_id",
    # The OCB backend quotes the session key with safe="", so the encoded
    # path is the production wire form; the raw form stays covered too.
    [_SESSION_ID, quote(_SESSION_ID, safe="")],
)
async def test_delete_failure_with_session_still_listed_returns_500(monkeypatch, path_session_id):
    api = _FakeSessionApi(delete_ok=False, listed_sessions=[_session(_SESSION_ID)])
    app = _app(api, monkeypatch)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        response = await http.delete(f"/api/sessions/{path_session_id}")

    assert response.status_code == 500
    assert response.json()["detail"] == "Session delete failed"


async def test_delete_failure_with_session_gone_returns_unambiguous_404(monkeypatch):
    api = _FakeSessionApi(delete_ok=False, listed_sessions=[])
    app = _app(api, monkeypatch)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        response = await http.delete(f"/api/sessions/{_SESSION_ID}")

    assert response.status_code == 404
    detail = response.json()["detail"]
    assert detail == "Session not found"
    # The ambiguous old wording must be gone: the OCB backend keys its
    # benign-vs-retryable classification on the exact 404 detail.
    assert "or delete failed" not in detail


async def test_delete_failure_recheck_lists_by_session_key(monkeypatch):
    api = _FakeSessionApi(delete_ok=False, listed_sessions=[])
    app = _app(api, monkeypatch)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        response = await http.delete(f"/api/sessions/{_SESSION_ID}", params={"force": "true"})

    assert response.status_code == 404
    assert len(api.delete_requests) == 1
    assert api.delete_requests[0].session_id == _SESSION_ID
    assert api.delete_requests[0].force is True
    assert len(api.list_requests) == 1
    assert api.list_requests[0].session_key == _SESSION_ID
    assert api.list_requests[0].limit == 100
    assert api.list_requests[0].offset == 0


async def test_successful_delete_returns_200_without_recheck(monkeypatch):
    api = _FakeSessionApi(delete_ok=True, listed_sessions=[_session(_SESSION_ID)])
    app = _app(api, monkeypatch)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        response = await http.delete(f"/api/sessions/{_SESSION_ID}")

    assert response.status_code == 200
    assert response.json()["success"] is True
    assert response.json()["message"] == "Session deleted"
    # Happy path unchanged: no extra listing round trip.
    assert api.list_requests == []


async def test_recheck_matching_is_agent_scoped_key_aware(monkeypatch):
    # The OCB backend may hold the relative key while the engine reports the
    # agent-scoped form; both mean the session still exists.
    relative = "session:71280276-0844-4801-9a6c-139a15386e86:user:wb499845"
    engine_scoped = _session(f"agent:main:{relative}")
    api = _FakeSessionApi(
        delete_ok=False,
        listed_sessions=[engine_scoped],
    )
    app = _app(api, monkeypatch)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        response = await http.delete(f"/api/sessions/{relative}")

    assert response.status_code == 500
    assert api.list_requests[0].session_key == relative
