"""Shared constraints for approved releases, repository scope and execution identity."""

import re
from dataclasses import dataclass

_REF = re.compile(
    r"([a-z0-9][a-z0-9_-]*(?:/[a-z0-9][a-z0-9_-]*)*)@([0-9]+\.[0-9]+\.[0-9]+(?:-[a-z0-9.-]+)?)"
)


def release_path(ref: str) -> str:
    match = _REF.fullmatch(ref)
    if not match or len(ref) > 180:
        raise ValueError("invalid strategy name@version")
    return "/".join(match.groups())


@dataclass(frozen=True)
class Release:
    ref: str
    protocol: str
    digest: str

    def __post_init__(self):
        release_path(self.ref)
        if (
            not isinstance(self.protocol, str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", self.protocol)
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", self.digest)
        ):
            raise ValueError("invalid strategy release")

    @property
    def directory(self) -> str:
        return f"/rsi/plugins/strategy/{release_path(self.ref)}/{self.digest[7:]}"


def identity_owner(address: str, operator: str) -> str:
    source, _, owner = address.partition(":")
    if (
        not source
        or not owner
        or ":" in owner
        or owner != operator
        or any(c.isspace() for c in address)
    ):
        raise ValueError(
            "strategy Bot identity requires its configured owner as operator"
        )
    return owner
