"""Private claim credentials; the existing worker wire format treats them as opaque."""

import hmac
import time
from dataclasses import dataclass, field

import jwt

_AUDIENCE = "evolution-sandbox-claim-v1"


class JobUnauthorized(Exception):
    """The credential does not authorize this worker operation."""


@dataclass(frozen=True)
class DispatchScope:
    job_id: str
    strategy_ref: str


@dataclass(frozen=True)
class JobTokenIssuer:
    secret: bytes = field(repr=False)

    def issue(self, worker_id: str) -> str:
        """Legacy local fixture credential, not valid on an isolated channel."""
        return hmac.digest(self.secret, worker_id.encode(), "sha256").hex()

    def verify(self, worker_id: str, token: str) -> bool:
        return hmac.compare_digest(self.issue(worker_id).encode(), token.encode())

    def _dispatch_key(self) -> bytes:
        # Different key from legacy worker identity HMAC, including for old persisted deployments.
        return hmac.digest(_AUDIENCE.encode(), self.secret, "sha256")

    def issue_dispatch(self, worker_id: str, job_id: str, strategy_ref: str) -> str:
        # Covers sandbox startup/claim only; subsequent operations use the job's lease and fence.
        return jwt.encode(
            {
                "aud": _AUDIENCE,
                "sub": worker_id,
                "job": job_id,
                "ref": strategy_ref,
                "exp": int(time.time()) + 900,
            },
            self._dispatch_key(),
            algorithm="HS256",
        )

    def dispatch_scope(self, worker_id: str, token: str) -> DispatchScope:
        if len(token) > 4096:
            raise JobUnauthorized(worker_id)
        try:
            claims = jwt.decode(
                token,
                self._dispatch_key(),
                algorithms=["HS256"],
                audience=_AUDIENCE,
                options={"require": ["sub", "job", "ref", "exp"]},
            )
            if claims["sub"] != worker_id or not all(
                isinstance(claims[k], str) and claims[k] for k in ("job", "ref")
            ):
                raise JobUnauthorized(worker_id)
            return DispatchScope(claims["job"], claims["ref"])
        except (jwt.PyJWTError, TypeError, ValueError) as exc:
            raise JobUnauthorized(worker_id) from exc
