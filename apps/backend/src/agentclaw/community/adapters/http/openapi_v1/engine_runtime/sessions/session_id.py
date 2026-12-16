"""Explicit, reversible path transport for session IDs containing separators."""

import base64
import binascii
from typing import Annotated, Literal

from fastapi import Depends, HTTPException, Path, Query


def resolve_session_id(
    session_id: Annotated[
        str,
        Path(description="Raw session ID, or URL-safe unpadded Base64 when session_id_encoding=base64url."),
    ],
    session_id_encoding: Annotated[
        Literal["raw", "base64url"],
        Query(description="Path transport only; decoded IDs still require normal Bot and session authorization."),
    ] = "raw",
) -> str:
    if session_id_encoding == "raw":
        return session_id
    try:
        decoded = base64.b64decode(
            session_id + "=" * (-len(session_id) % 4),
            altchars=b"-_",
            validate=True,
        ).decode("utf-8")
        # Canonical URL-safe form prevents ambiguous or partially decoded keys.
        canonical = base64.urlsafe_b64encode(decoded.encode()).decode().rstrip("=")
        if not decoded or canonical != session_id:
            raise ValueError("Non-canonical session ID")
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise HTTPException(status_code=422, detail="Invalid base64url session ID") from exc
    return decoded


SessionIdPath = Annotated[str, Depends(resolve_session_id)]
