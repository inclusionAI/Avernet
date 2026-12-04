"""Decorator and metadata model for Code-First OpenAPI/API E2E cases."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, TypeVar

import pytest

VALID_LAYERS = frozenset({"service-api", "simulator"})
VALID_STATES = frozenset({"draft", "ready", "retired"})

F = TypeVar("F", bound=Callable[..., object])


@dataclass(frozen=True)
class E2ECaseMeta:
    """Structured metadata attached to an E2E test function."""

    id: str
    layer: str
    suite: str
    covers: tuple[str, ...]
    state: str = "draft"
    summary: str = ""


def e2e_case(
    *,
    id: str,
    layer: str,
    suite: str,
    covers: Iterable[str],
    state: str = "draft",
    summary: str = "",
) -> Callable[[F], F]:
    """Attach canonical E2E metadata and pytest marks to a test function."""
    if not id or not id.strip():
        raise ValueError("e2e_case id must be non-empty")
    if layer not in VALID_LAYERS:
        raise ValueError(f"Invalid layer {layer!r}; expected one of {sorted(VALID_LAYERS)}")
    if state not in VALID_STATES:
        raise ValueError(f"Invalid state {state!r}; expected one of {sorted(VALID_STATES)}")
    covers_tuple = tuple(c.strip() for c in covers if c and c.strip())
    if not covers_tuple:
        raise ValueError("e2e_case covers must contain at least one API/OpenAPI contract")

    meta = E2ECaseMeta(
        id=id.strip(),
        layer=layer,
        suite=suite.strip(),
        covers=covers_tuple,
        state=state,
        summary=summary.strip(),
    )

    def decorator(fn: F) -> F:
        marked = pytest.mark.e2e_case(meta=meta)(fn)
        setattr(marked, "__e2e_case__", meta)
        return marked  # type: ignore[return-value]

    return decorator
