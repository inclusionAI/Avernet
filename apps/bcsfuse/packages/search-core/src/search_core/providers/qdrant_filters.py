"""Compile payload constraints for dense, BM25, and filtered index reads."""

from qdrant_client import models

from search_core.api.models import PeerVisibilityFilter


def _condition(key, value):
    if isinstance(value, (list, tuple)):
        match = models.MatchAny(any=list(value))
    else:
        match = models.MatchValue(value=value)
    return models.FieldCondition(key=key, match=match)


def filter_conditions(filters):
    if not isinstance(filters, PeerVisibilityFilter):
        return [_condition(k, v) for k, v in (filters or {}).items()]
    conditions = [_condition(k, v) for k, v in filters.common.items()]
    branches = []
    if filters.public:
        branches.append(_condition("labels.visibility", filters.public))
    if filters.peer_ids and filters.restricted:
        branches.append(
            models.Filter(
                must=[
                    _condition("labels.visibility", filters.restricted),
                    _condition("source_id", sorted(filters.peer_ids)),
                ]
            )
        )
    # An empty should-list is not a portable match-nothing predicate.
    visibility = (
        models.Filter(should=branches)
        if branches
        else _condition("labels.visibility", [])
    )
    return [*conditions, visibility]
