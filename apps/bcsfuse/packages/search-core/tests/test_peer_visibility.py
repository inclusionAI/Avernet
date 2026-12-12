from types import SimpleNamespace

import pytest
from search_core.api.models import SearchItem, SearchResult, VerifiedIdentity
from search_core.application.cache import CachedRetrieval, SearchCaches
from search_core.application.catalog_retrieval import CatalogRetrieval
from search_core.application.default_candidates import (
    DefaultCandidates,
    FilteredIndexFallback,
)
from search_core.application.emergency import CachePolicy, SearchCachePolicy
from search_core.application.search import (
    CatalogSearchApplication,
    CatalogSearchCommand,
)


class Execution:
    async def call(self, func, *args):
        return func(*args)


class Catalog:
    def __init__(self):
        self.visibility = {"first": "private", "second": "protected", "open": "public"}

    def eligible(self, key, filters):
        return self.visibility[key] in filters["labels.visibility"]


def command(peers, visibility=("private", "protected", "public")):
    return CatalogSearchCommand(
        "invoice",
        1,
        "search",
        {"labels.visibility": visibility},
        peer_ids=peers,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("all_off", [False, True])
async def test_cache_reuses_only_identical_scopes_and_final_check_can_revoke(all_off):
    catalog = Catalog()
    state = SearchCaches(
        result_entries=10,
        result_bytes=10000,
        embedding_entries=10,
        embedding_bytes=10000,
    )
    result_cache, _, _ = state.configure(
        SearchCachePolicy(result=CachePolicy(ttl_ms=60000))
    )
    loads = []

    def page_states(after, limit):
        loads.append("all_off")
        return [(key, 1, False) for key in catalog.visibility]

    class Recall:
        async def retrieve(self, request):
            loads.append("normal")
            key = next(
                key
                for key in catalog.visibility
                if catalog.eligible(key, request.filters_for(key))
            )
            return SearchResult((SearchItem(key, "", "", 1, "rrf"),))

    if all_off:
        retrieval = DefaultCandidates(
            SimpleNamespace(page_states=page_states),
            catalog,
            state.candidate_ids,
            state,
            Execution(),
        )
    else:
        retrieval = CachedRetrieval(Recall(), result_cache, state)
    service = CatalogSearchApplication(CatalogRetrieval(retrieval, catalog))
    identity = VerifiedIdentity("viewer")
    for peers, expected in [
        (("first",), "first"),
        (("second",), "second"),
        ((), "open"),
        (None, "first"),
        (("first", "first"), "first"),
    ]:
        result = await service.execute(command(peers), identity)
        assert [item.item_id for item in result.items] == [expected]
    assert len(loads) == 4
    catalog.visibility["first"] = "test"
    assert not (await service.execute(command(("first",)), identity)).items
    assert len(loads) == 4


@pytest.mark.asyncio
async def test_empty_fallback_checks_visibility_before_and_after_hydration():
    catalog = Catalog()
    identity = VerifiedIdentity("viewer")

    class Empty:
        async def retrieve(self, request):
            return SearchResult()

    def read_candidates(scoped, limit):
        assert limit == 5 and scoped.peer_ids == {"second"}
        return ["first", "second", "open"]

    class Metadata:
        async def enrich(self, result, *, request, allow_timeout_projection):
            assert [item.item_id for item in result.items] == ["second", "open"]
            assert not allow_timeout_projection
            catalog.visibility["second"] = "test"
            return result

    fallback = FilteredIndexFallback(
        read_candidates,
        Execution(),
        catalog,
        lambda: SimpleNamespace(retrieval=Metadata()),
    )
    service = CatalogSearchApplication(Empty(), empty_search_fallback=fallback)
    result = await service.execute(command(("second",)), identity)
    assert [item.item_id for item in result.items] == ["open"]


@pytest.mark.asyncio
@pytest.mark.parametrize("visibility", [("private", "protected"), ("test",), ()])
async def test_unreachable_scoped_search_skips_dependencies_and_fallback(visibility):
    app = CatalogSearchApplication(object(), empty_search_fallback=object())
    result = await app.execute(command((), visibility), VerifiedIdentity("viewer"))
    assert result.items == ()
