"""Default catalog search policy and request execution."""

import logging
import math
import time
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field, replace

from search_core.api.errors import UnsupportedSearchOption
from search_core.api.models import (
    EffectiveRetrieval,
    EffectiveSearch,
    PeerVisibilityFilter,
    RetrievalRequest,
    SearchCommand,
    SearchResult,
    VerifiedIdentity,
)
from search_core.api.services import RetrievalService
from search_core.application.emergency import EmergencyControl
from search_core.catalog.cards import is_label_filter
from search_core.core.log_context import log_text, received_body_fields
from search_core.core.observation import (
    events,
    logger,
    request_budget,
    search_load_test,
    search_transport,
)
from search_core.core.timing import request_timing, stage_timing


def _log_filters(filters, allowed):
    visible = {}
    truncated = False
    for key, values in filters.items():
        if key not in allowed:
            truncated = True
            continue
        logged = [log_text(value) for value in values[:20]]
        visible[key] = logged
        if tuple(logged) != tuple(values[:20]) or len(values) > 20:
            truncated = True
    return visible, truncated


@dataclass(frozen=True)
class CatalogSearchCommand(SearchCommand):
    retrieval: dict[str, bool] = field(default_factory=dict)
    peer_ids: tuple[str, ...] | None = None


class CatalogSearchApplication:
    def __init__(
        self,
        retrieval: RetrievalService,
        *,
        filter_fields: frozenset[str] = frozenset(),
        request_timeout: float = 4.0,
        emergency: EmergencyControl | None = None,
        trace_id_provider: Callable[[], str] | None = None,
        empty_search_fallback=None,
        index_identity: tuple[str, str] | None = None,
    ):
        if not math.isfinite(request_timeout) or request_timeout <= 0:
            raise ValueError("positive finite request timeout required")
        self._empty_search_fallback = empty_search_fallback
        self._trace_id_provider = trace_id_provider
        self._index_identity = index_identity
        self._budget = request_timeout
        self._retrieval = retrieval
        self._filter_fields = filter_fields
        self._emergency = emergency

    async def execute(
        self, command: SearchCommand, identity: VerifiedIdentity
    ) -> SearchResult:
        trace_id = self._trace_id_provider() if self._trace_id_provider else ""
        with (
            request_budget(self._budget),
            request_timing(command.operation, trace_id) as timing,
        ):
            detail = {}
            logged_filters = None
            if logger.isEnabledFor(logging.INFO):
                if self._index_identity is not None:
                    detail["index_environment"], detail["index_key"] = (
                        self._index_identity
                    )
                load_test = search_load_test.get()
                if load_test is not None:
                    detail["is_load_test"] = load_test
                timing["detail"] = detail
                logged_filters = _log_filters(
                    command.filters, self._filter_fields | {"labels.visibility"}
                )
                events.record_progress(
                    "received",
                    trace_id,
                    transport=search_transport.get(),
                    operation=command.operation,
                    query=log_text(command.query),
                    limit=command.limit,
                    filters=logged_filters[0],
                    **({"is_load_test": load_test} if load_test is not None else {}),
                    retrieval={
                        key: value
                        for key, value in getattr(command, "retrieval", {}).items()
                        if key
                        in {"keyword_enabled", "vector_enabled", "rerank_enabled"}
                        and isinstance(value, bool)
                    },
                    **received_body_fields(self._filter_fields | {"labels.visibility"}),
                )
            started = time.monotonic()
            with stage_timing("configuration"):
                overrides = command.retrieval if isinstance(command, CatalogSearchCommand) else {}
                if overrides and self._emergency is None:
                    raise UnsupportedSearchOption("request retrieval switches unavailable")
                snapshot = (
                    self._emergency.for_request(overrides)
                    if self._emergency is not None else None
                )
                maximum = snapshot.policy.max_results if snapshot is not None else 20
                if command.limit > maximum:
                    events.record(
                        "search_request",
                        "validation",
                        "limit_clamped",
                        requested_limit=command.limit,
                        effective_limit=maximum,
                    )
                    command = replace(command, limit=maximum)
                timing["effective_limit"] = command.limit
                if snapshot is not None:
                    timing.update(
                        config_version=snapshot.version,
                        retrieval=snapshot.policy.retrieval.model_dump(),
                    )
            binding = (
                self._emergency.bind(snapshot)
                if self._emergency is not None
                else nullcontext()
            )
            with binding:
                try:
                    result = await self._validated_execute(
                        command, detail, logged_filters
                    )
                except Exception as error:
                    events.record(
                        "search_request",
                        "request",
                        type(error).__name__,
                        elapsed_ms=round((time.monotonic() - started) * 1000, 2),
                    )
                    raise
                # Request-specific denials must never be stored in the shared result cache.
                denials = snapshot.emergency_reasons if snapshot is not None else ()
                reasons = result.reasons + denials
                failures = tuple(
                    reason
                    for reason in reasons
                    if reason
                    not in {
                        "keyword_disabled",
                        "vector_disabled",
                        "reranker_disabled",
                        "default_candidates",
                    }
                )
                outcome = result.status
                if denials:
                    outcome = "degraded"
                elif outcome == "degraded" and reasons and not failures:
                    outcome = "ok"
                if outcome == "degraded":
                    for reason in failures:
                        # Detail codes explain the same failure, not another event.
                        if (
                            not reason.endswith("_unavailable")
                            and reason.split("_", 1)[0] + "_unavailable" in failures
                        ):
                            continue
                        events.record(
                            "search_degraded",
                            "request",
                            reason,
                            elapsed_ms=round((time.monotonic() - started) * 1000, 2),
                            result_count=len(result.items),
                        )
                timing.update(
                    outcome=outcome,
                    result_count=len(result.items),
                    reasons=reasons,
                )
                if logger.isEnabledFor(logging.INFO):
                    timing["results"] = [
                        {
                            "rank": rank,
                            "item_id": item.item_id[:256],
                            "score": item.score,
                            "score_source": item.score_source,
                            "score_details": (
                                asdict(item.score_details)
                                if item.score_details is not None
                                else None
                            ),
                        }
                        for rank, item in enumerate(result.items[:20], 1)
                    ]
                # Attach after retrieval/cache lookup, using this request's snapshot.
                # Enabled switches describe policy, not model execution or success.
                return replace(
                    result,
                    status=outcome,
                    reasons=reasons,
                    effective=EffectiveSearch(
                        limit=command.limit,
                        retrieval=(
                            EffectiveRetrieval(
                                **snapshot.policy.retrieval.pipeline_switches()
                            )
                            if snapshot is not None
                            else None
                        ),
                    ),
                )

    async def _validated_execute(self, command, detail, logged_filters):
        with stage_timing("validation"):
            if command.scene != "default" or command.extensions:
                raise UnsupportedSearchOption(
                    "only the default catalog policy is configured"
                )
            if any(
                not is_label_filter(k)
                for k in command.filters.keys() - self._filter_fields
            ):
                raise UnsupportedSearchOption("unsupported catalog filter")
            if any(not values for values in command.filters.values()):
                return SearchResult()
        if logged_filters is not None:
            detail["effective_filters"], detail["effective_filters_truncated"] = (
                logged_filters
            )
        return await self._execute(command)

    async def _execute(self, command):
        peers = command.peer_ids if isinstance(command, CatalogSearchCommand) else None
        request = RetrievalRequest(
            command.query,
            command.limit,
            dict(command.filters),
            frozenset(peers) if peers is not None else None,
        )
        constraints = request.index_filters
        if isinstance(constraints, PeerVisibilityFilter) and constraints.matches_nothing:
            return SearchResult()
        result = await self._retrieval.retrieve(request)
        if (
            command.operation == "search"
            and not result.items
            and self._empty_search_fallback is not None
            and "default_candidates" not in result.reasons
            and (
                self._emergency is None
                or self._emergency.snapshot().policy.retrieval.empty_result_fallback_enabled
            )
        ):
            result = await self._empty_search_fallback(request, result)
        return replace(result, items=result.items[: command.limit])
