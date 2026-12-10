"""Caller scopes expire independently of catalog changes and result caches."""

from search_core.application.cache import SearchCaches
from search_core.application.emergency import SearchCachePolicy


def test_relation_cache_expiry_capacity_and_retirement(monkeypatch):
    caches = SearchCaches(
        result_entries=1, result_bytes=4096, embedding_entries=1, embedding_bytes=4096
    )
    caches.configure(SearchCachePolicy())
    cache = caches.discovery_relations
    now = [0.0]
    monkeypatch.setattr(cache, "_clock", lambda: now[0])
    cache.put("A", ("B",))
    with caches.changing():
        pass
    now[0] = 14.99
    assert cache.get("A") == ("B",)
    now[0] = 15
    assert cache.get("A") is None
    cache.put("A", ("B",))
    cache.put("C", ())
    assert cache.get("A") is None and cache.get("C") == ()
    caches.configure(SearchCachePolicy(discovery_relations={"ttl_ms": 0}))
    assert not cache.enabled and not caches.discovery_relations.enabled
    cache.put("A", ("late",))
    assert cache.stats()["entries"] == 0
    caches.configure(SearchCachePolicy(enabled=False))
    assert not caches.discovery_relations.enabled
