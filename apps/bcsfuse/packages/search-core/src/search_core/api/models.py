"""Business-neutral values. Identity is supplied by trusted composition."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from search_core.plugin_api.vector_search_hit import VectorSearchHit


@dataclass(frozen=True)
class VerifiedIdentity:
    subject: str

    def __post_init__(self):
        if not self.subject:
            raise ValueError("verified identity requires a subject")


@dataclass(frozen=True)
class SearchCommand:
    query: str
    limit: int
    operation: Literal["search", "recommend"]
    filters: dict[str, tuple[str, ...]] = field(default_factory=dict)
    scene: str = "default"
    extensions: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not self.query.strip() or self.limit <= 0:
            raise ValueError("query and a positive limit are required")
        if self.operation not in {"search", "recommend"}:
            raise ValueError("unsupported search operation")


@dataclass(frozen=True)
class StageScore:
    value: float
    rank: int

    def __post_init__(self):
        if not math.isfinite(self.value) or type(self.rank) is not int or self.rank < 1:
            raise ValueError("finite score and positive ordinal rank required")


@dataclass(frozen=True)
class ScoreDetails:
    # None means this item has no score from that stage, not a score of zero.
    keyword: StageScore | None = None
    vector: StageScore | None = None
    rrf: StageScore | None = None
    reranker: StageScore | None = None


@dataclass(frozen=True)
class SearchItem:
    item_id: str
    name: str
    summary: str
    score: float
    score_source: str
    extensions: dict[str, str] = field(default_factory=dict)
    score_details: ScoreDetails | None = None

    def __post_init__(self):
        if not self.item_id or not self.score_source or not math.isfinite(self.score):
            raise ValueError(
                "item identity, score source and finite score are required"
            )


@dataclass(frozen=True)
class EffectiveRetrieval:
    """Enabled policy, not evidence that a stage ran or succeeded."""

    keyword_enabled: bool
    vector_enabled: bool
    rerank_enabled: bool


@dataclass(frozen=True)
class EffectiveSearch:
    limit: int
    # Hosts without knowledge of provider configuration omit these switches.
    retrieval: EffectiveRetrieval | None = None


@dataclass(frozen=True)
class SearchResult:
    items: tuple[SearchItem, ...] = ()
    status: Literal["ok", "degraded"] = "ok"
    reasons: tuple[str, ...] = ()
    # Existing services need not expose configuration they cannot determine.
    effective: EffectiveSearch | None = None


@dataclass(frozen=True)
class PeerVisibilityFilter:
    """Index predicate built only from a trusted caller's resolved peer IDs."""

    common: dict[str, tuple[str, ...]]
    public: tuple[str, ...]
    restricted: tuple[str, ...]
    peer_ids: frozenset[str]

    @property
    def matches_nothing(self) -> bool:
        return not self.public and not (self.restricted and self.peer_ids)

    def filters_for(self, source_id: str) -> dict[str, tuple[str, ...]]:
        visibility = self.public
        if source_id in self.peer_ids:
            visibility += self.restricted
        return {**self.common, "labels.visibility": visibility}


@dataclass(frozen=True)
class RetrievalRequest:
    query: str
    limit: int
    filters: dict[str, tuple[str, ...]]
    peer_ids: frozenset[str] | None = None

    @cached_property
    def index_filters(self) -> dict[str, tuple[str, ...]] | PeerVisibilityFilter:
        if self.peer_ids is None:
            return self.filters
        requested = self.filters.get("labels.visibility", ())
        return PeerVisibilityFilter(
            {k: v for k, v in self.filters.items() if k != "labels.visibility"},
            ("public",) if "public" in requested else (),
            tuple(value for value in ("protected", "private") if value in requested),
            self.peer_ids,
        )

    def filters_for(self, source_id: str) -> dict[str, tuple[str, ...]]:
        constraints = self.index_filters
        if isinstance(constraints, PeerVisibilityFilter):
            return constraints.filters_for(source_id)
        return constraints

    def cache_scope(self):
        return [
            {key: sorted(values) for key, values in self.filters.items()},
            sorted(self.peer_ids) if self.peer_ids is not None else None,
        ]


@dataclass(frozen=True)
class RecallResult:
    """Staged recall output; available distinguishes a valid empty from outage."""

    vector_hits: tuple[VectorSearchHit, ...] = ()
    keyword_hits: tuple[VectorSearchHit, ...] = ()
    query_vector: tuple[float, ...] = ()
    reasons: tuple[str, ...] = ()
    available: bool = True
