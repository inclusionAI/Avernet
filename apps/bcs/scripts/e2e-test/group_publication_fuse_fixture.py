#!/usr/bin/env python3
"""The temporary generic Fuse v2 catalog for the group publication story.

Builds the REAL card-management surface of
``apps/bcsfuse/packages/search-core`` — ``create_card_router`` over
``sqlite_card_repository`` — with only harness-injected temporary
identities: one Bearer token admits the operator (BCS's writer and the
story's operator probe); every other caller is rejected 401 on the card
management interface, which is what keeps the operator plane separate from
the anonymous Gateway plane. Every request is appended to a JSONL log so
the story can prove exactly which catalog writes did and did NOT happen.
No business application, search mock, or recording peer is involved.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from search_core.adapters.http.cards import create_card_router
from search_core.api.models import VerifiedIdentity
from search_core.core.card_management import CardManagementService
from search_core.providers.sql_cards import sqlite_card_repository


class Management(CardManagementService):
    """The sqlite-backed card management of the generic catalog."""

    def status(self, agent_id):
        row = self.read(agent_id)
        return {
            "agent_id": agent_id,
            "saved_revision": row.revision,
            "deleted": row.card.deleted,
            "prepared": False,
            "preparation_error": "",
            "instance_id": "story",
            "environment": self.repository.environment,
            "index_key": "story",
            "local_applied_revision": 0,
            "local_error": "",
            "operations_text_revision": 0,
        }


def build_app(bearer_token: str, database: str, request_log: Path) -> FastAPI:
    repo = sqlite_card_repository(database)
    app = FastAPI()
    token = f"Bearer {bearer_token}"

    # The operator identity is exactly the injected temporary token: without
    # it the catalog management interface refuses to even read a card —
    # the identity separation the story asserts (anonymous callers must go
    # through the Gateway's public Card plane instead).
    async def operator_from(authorization: str | None = None) -> VerifiedIdentity:
        if authorization != token:
            raise HTTPException(status_code=401, detail="operator token required")
        return VerifiedIdentity("story-operator")

    def make_operator():
        async def authorize(
            request: Request,
        ) -> VerifiedIdentity:
            return await operator_from(request.headers.get("authorization"))

        return authorize

    app.include_router(create_card_router(Management(repo), make_operator()))

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "database": database}

    log = request_log.open("a", encoding="utf-8")

    @app.middleware("http")
    async def record(request: Request, call_next):
        started = time.time()
        response = await call_next(request)
        log.write(
            json.dumps(
                {
                    "at": round(started * 1000),
                    "method": request.method,
                    "path": request.url.path,
                    "authorization": bool(request.headers.get("authorization")),
                    "status": response.status_code,
                    "seconds": round(time.time() - started, 4),
                }
            )
            + "\n"
        )
        log.flush()
        return response

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--bearer-token", required=True)
    parser.add_argument("--request-log", type=Path, required=True)
    args = parser.parse_args()
    args.request_log.parent.mkdir(parents=True, exist_ok=True)
    args.request_log.write_text("")
    import uvicorn

    uvicorn.run(
        build_app(args.bearer_token, args.database, args.request_log),
        host="127.0.0.1",
        port=args.port,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
