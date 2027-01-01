"""BCSFuse Simulator black-box smoke E2E cases."""

from __future__ import annotations

from uuid import uuid4

import httpx

from avernet_e2e.marker import e2e_case


def _delete_worker_idempotent(
    base_url: str,
    headers: dict[str, str],
    worker_id: str,
) -> None:
    """Idempotently delete a disposable BCSFuse worker during cleanup."""
    with httpx.Client(
        base_url=base_url,
        headers=headers,
        trust_env=False,
        timeout=15.0,
    ) as client:
        resp = client.delete(f"/v1/workers/{worker_id}")
        assert resp.status_code in (200, 404), (
            f"Cleanup DELETE /v1/workers/{worker_id} failed: "
            f"{resp.status_code} {resp.text}"
        )


@e2e_case(
    id="BCSFUSE-HEALTH-001",
    layer="simulator",
    suite="bcsfuse-simulator",
    covers=["GET /health", "GET /ready", "GET /providers"],
    state="ready",
    summary="Verify BCSFuse live health, card index readiness, and provider registry",
)
def test_bcsfuse_health_and_readiness(bcsfuse_sim_client, e2e_recorder) -> None:
    health_resp = bcsfuse_sim_client.get("/health")
    e2e_recorder.expect("health_status", health_resp.status_code, 200)
    health_body = health_resp.json()
    e2e_recorder.expect(
        "health_payload",
        (health_body.get("status"), health_body.get("process_health")),
        ("ok", "alive"),
    )

    ready_resp = bcsfuse_sim_client.get("/ready")
    e2e_recorder.expect("ready_status", ready_resp.status_code, 200)
    ready_body = ready_resp.json()
    e2e_recorder.expect(
        "ready_payload",
        (ready_body.get("ready"), ready_body.get("card_ready")),
        (True, True),
    )

    providers_resp = bcsfuse_sim_client.get("/providers")
    e2e_recorder.expect("providers_status", providers_resp.status_code, 200)
    providers_body = providers_resp.json()
    providers = providers_body.get("providers")
    e2e_recorder.expect(
        "providers_non_empty",
        isinstance(providers, list) and len(providers) > 0,
        True,
    )
    e2e_recorder.expect(
        "providers_mode_present",
        isinstance(providers_body.get("mode"), str) and bool(providers_body["mode"]),
        True,
    )


@e2e_case(
    id="BCSFUSE-WORKER-001",
    layer="simulator",
    suite="bcsfuse-simulator",
    covers=[
        "POST /v1/workers/{worker_id}/sync",
        "GET /v1/workers/{worker_id}",
        "GET /v1/workers/{worker_id}/config",
        "PUT /v1/workers/{worker_id}/config",
        "PUT /v1/workers/{worker_id}/offline",
        "PUT /v1/workers/{worker_id}/online",
        "DELETE /v1/workers/{worker_id}",
    ],
    state="ready",
    summary="Verify BCSFuse worker sync, config versioning, online/offline transitions, and delete lifecycle",
)
def test_bcsfuse_worker_lifecycle(
    bcsfuse_sim_client,
    resource_registry,
    e2e_recorder,
) -> None:
    suffix = uuid4().hex[:8]
    worker_id = f"sim-wrk-{suffix}"
    worker_name = f"Simulator Worker {suffix}"
    base_url = str(bcsfuse_sim_client.base_url)
    headers = dict(bcsfuse_sim_client.headers)

    resource_registry.register(
        "bcsfuse_worker",
        worker_id,
        lambda: _delete_worker_idempotent(base_url, headers, worker_id),
    )

    sync_resp = bcsfuse_sim_client.post(
        f"/v1/workers/{worker_id}/sync",
        json={
            "name": worker_name,
            "description": f"Disposable simulator worker {suffix}",
            "availability": "public",
            "runtime_state": "online",
            "profile": {
                "profile_id": "default",
                "display_name": worker_name,
            },
        },
    )
    e2e_recorder.expect("sync_status", sync_resp.status_code, 200)
    sync_body = sync_resp.json()
    e2e_recorder.expect(
        "sync_created",
        (
            sync_body.get("success"),
            sync_body.get("worker_id"),
            sync_body.get("created"),
            sync_body.get("runtime_state"),
        ),
        (True, worker_id, True, "online"),
    )

    get_resp = bcsfuse_sim_client.get(f"/v1/workers/{worker_id}")
    e2e_recorder.expect("get_status", get_resp.status_code, 200)
    get_body = get_resp.json()
    e2e_recorder.expect(
        "get_worker_fields",
        (
            get_body.get("success"),
            get_body.get("id"),
            get_body.get("name"),
            get_body.get("availability"),
            get_body.get("runtime_state"),
        ),
        (True, worker_id, worker_name, "public", "online"),
    )

    cfg_get_resp = bcsfuse_sim_client.get(f"/v1/workers/{worker_id}/config")
    e2e_recorder.expect("config_get_status", cfg_get_resp.status_code, 200)
    cfg_before = cfg_get_resp.json()
    initial_version = cfg_before.get("version")
    initial_fusion = bool(cfg_before.get("fusion_enable", False))
    target_fusion = not initial_fusion
    e2e_recorder.expect(
        "config_initial_version_int",
        isinstance(initial_version, int),
        True,
    )

    cfg_put_resp = bcsfuse_sim_client.put(
        f"/v1/workers/{worker_id}/config",
        json={"fusion_enable": target_fusion, "version": initial_version},
    )
    e2e_recorder.expect("config_put_status", cfg_put_resp.status_code, 200)
    cfg_after = cfg_put_resp.json()
    e2e_recorder.expect(
        "config_updated",
        (
            cfg_after.get("success"),
            cfg_after.get("fusion_enable"),
            cfg_after.get("version") > initial_version,
        ),
        (True, target_fusion, True),
    )

    cfg_recheck = bcsfuse_sim_client.get(f"/v1/workers/{worker_id}/config")
    e2e_recorder.expect("config_recheck_status", cfg_recheck.status_code, 200)
    e2e_recorder.expect(
        "config_persisted",
        cfg_recheck.json().get("fusion_enable"),
        target_fusion,
    )

    offline_resp = bcsfuse_sim_client.put(f"/v1/workers/{worker_id}/offline")
    e2e_recorder.expect("offline_status", offline_resp.status_code, 200)
    e2e_recorder.expect(
        "runtime_offline",
        offline_resp.json().get("runtime_state"),
        "offline",
    )

    online_resp = bcsfuse_sim_client.put(f"/v1/workers/{worker_id}/online")
    e2e_recorder.expect("online_status", online_resp.status_code, 200)
    e2e_recorder.expect(
        "runtime_online",
        online_resp.json().get("runtime_state"),
        "online",
    )

    del_resp = bcsfuse_sim_client.delete(f"/v1/workers/{worker_id}")
    e2e_recorder.expect("delete_status", del_resp.status_code, 200)
    e2e_recorder.expect(
        "delete_payload",
        (del_resp.json().get("success"), del_resp.json().get("worker_id")),
        (True, worker_id),
    )

    after_del = bcsfuse_sim_client.get(f"/v1/workers/{worker_id}")
    e2e_recorder.expect("deleted_get_404", after_del.status_code, 404)


@e2e_case(
    id="BCSFUSE-SEARCH-001",
    layer="simulator",
    suite="bcsfuse-simulator",
    covers=[
        "POST /v1/workers/{worker_id}/sync",
        "POST /v1/workers/batch",
        "POST /v1/recommend",
        "DELETE /v1/workers/{worker_id}",
    ],
    state="ready",
    summary="Verify BCSFuse batch worker lookup and recommendation recall for a synced public worker",
)
def test_bcsfuse_batch_and_recommend(
    bcsfuse_sim_client,
    resource_registry,
    e2e_recorder,
) -> None:
    suffix = uuid4().hex[:8]
    worker_id = f"sim-search-{suffix}"
    missing_id = f"sim-missing-{suffix}"
    worker_name = f"SimSearch {suffix}"
    base_url = str(bcsfuse_sim_client.base_url)
    headers = dict(bcsfuse_sim_client.headers)

    resource_registry.register(
        "bcsfuse_worker",
        worker_id,
        lambda: _delete_worker_idempotent(base_url, headers, worker_id),
    )

    sync_resp = bcsfuse_sim_client.post(
        f"/v1/workers/{worker_id}/sync",
        json={
            "name": worker_name,
            "description": f"Simulator search specialist tag {suffix}",
            "availability": "public",
            "runtime_state": "online",
            "profile": {
                "profile_id": "default",
                "display_name": worker_name,
            },
        },
    )
    e2e_recorder.expect("sync_status", sync_resp.status_code, 200)
    e2e_recorder.expect("sync_worker_id", sync_resp.json().get("worker_id"), worker_id)

    batch_resp = bcsfuse_sim_client.post(
        "/v1/workers/batch",
        json={"worker_ids": [worker_id, missing_id]},
    )
    e2e_recorder.expect("batch_status", batch_resp.status_code, 200)
    batch_body = batch_resp.json()
    e2e_recorder.expect(
        "batch_found_and_missing",
        (
            batch_body.get("success"),
            worker_id in (batch_body.get("data") or {}),
            missing_id in (batch_body.get("not_found_ids") or []),
            batch_body.get("total"),
        ),
        (True, True, True, 1),
    )

    recommend_resp = bcsfuse_sim_client.post(
        "/v1/recommend",
        json={
            "question": worker_id,
            "topK": 5,
            "enable_rerank": False,
            "type": "search",
        },
    )
    e2e_recorder.expect("recommend_status", recommend_resp.status_code, 200)
    rec_body = recommend_resp.json()
    recommendations = rec_body.get("recommendations") or []
    recalled_ids = [item.get("worker_id") for item in recommendations]
    e2e_recorder.expect(
        "recommend_contract_and_recall",
        (
            rec_body.get("type"),
            isinstance(recommendations, list),
            worker_id in recalled_ids,
        ),
        ("search", True, True),
    )

    del_resp = bcsfuse_sim_client.delete(f"/v1/workers/{worker_id}")
    e2e_recorder.expect("delete_status", del_resp.status_code, 200)
    e2e_recorder.expect(
        "deleted_get_404",
        bcsfuse_sim_client.get(f"/v1/workers/{worker_id}").status_code,
        404,
    )


def _create_worker(client, registry, description):
    worker_id = f"sim-p0-{uuid4().hex[:12]}"
    base_url, headers = str(client.base_url), dict(client.headers)
    registry.register(
        "bcsfuse_worker",
        worker_id,
        lambda: _delete_worker_idempotent(base_url, headers, worker_id),
    )
    response = client.post(
        f"/v1/workers/{worker_id}/sync",
        json={
            "name": worker_id,
            "description": description,
            "availability": "public",
            "runtime_state": "online",
            "profile": {"profile_id": "default", "display_name": worker_id},
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["worker_id"] == worker_id
    return worker_id


def _search(client, query, **filters):
    response = client.post(
        "/v1/search", json={"query": query, "top_k": 5, "filters": filters}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["query"] == query and body["top_k"] == 5
    assert body["results_count"] == len(body["results"]) <= 5
    return {item["worker_id"]: item for item in body["results"]}


def _recommended_ids(client, query):
    response = client.post(
        "/v1/recommend",
        json={"question": query, "topK": 5, "enable_rerank": False, "type": "search"},
    )
    assert response.status_code == 200, response.text
    return [item["worker_id"] for item in response.json()["recommendations"]]


@e2e_case(
    id="BCSFUSE-SEARCH-002",
    layer="simulator",
    suite="bcsfuse-simulator",
    covers=[
        "POST /v1/workers/{worker_id}/sync",
        "POST /v1/search",
        "DELETE /v1/workers/{worker_id}",
    ],
    state="ready",
    summary="Direct search recalls the newly indexed worker with its profile",
)
def test_direct_search(bcsfuse_sim_client, resource_registry, e2e_recorder):
    client = bcsfuse_sim_client
    query = f"specialty{uuid4().hex[:12]}"
    worker = _create_worker(client, resource_registry, query)
    hits = _search(client, query)
    e2e_recorder.expect("worker_recalled", worker in hits, True)
    e2e_recorder.expect("profile_id", hits[worker]["profile_id"], "default")
    e2e_recorder.expect("description", hits[worker]["short_profile"], query)


@e2e_case(
    id="BCSFUSE-SEARCH-003",
    layer="simulator",
    suite="bcsfuse-simulator",
    covers=[
        "POST /v1/workers/{worker_id}/sync",
        "POST /v1/search",
        "DELETE /v1/workers/{worker_id}",
    ],
    state="ready",
    summary="Worker ID filter excludes an equally relevant worker",
)
def test_search_filter(bcsfuse_sim_client, resource_registry, e2e_recorder):
    client = bcsfuse_sim_client
    query = f"specialty{uuid4().hex[:12]}"
    worker = _create_worker(client, resource_registry, query)
    other = _create_worker(client, resource_registry, query)
    hits = _search(client, query)
    e2e_recorder.expect("both_recalled", {worker, other} <= hits.keys(), True)
    filtered = _search(client, query, worker_id=[worker])
    e2e_recorder.expect("only_requested_worker", list(filtered), [worker])


@e2e_case(
    id="BCSFUSE-SEARCH-004",
    layer="simulator",
    suite="bcsfuse-simulator",
    covers=[
        "POST /v1/workers/{worker_id}/sync",
        "POST /v1/search",
        "PUT /v1/workers/{worker_id}/offline",
        "PUT /v1/workers/{worker_id}/online",
        "DELETE /v1/workers/{worker_id}",
    ],
    state="ready",
    summary="Default search follows offline and online transitions",
)
def test_search_online_state(bcsfuse_sim_client, resource_registry, e2e_recorder):
    client = bcsfuse_sim_client
    query = f"specialty{uuid4().hex[:12]}"
    worker = _create_worker(client, resource_registry, query)
    e2e_recorder.expect("initial", worker in _search(client, query), True)
    for state, visible in (("offline", False), ("online", True)):
        response = client.put(f"/v1/workers/{worker}/{state}")
        assert response.status_code == 200, response.text
        e2e_recorder.expect(state, worker in _search(client, query), visible)


@e2e_case(
    id="BCSFUSE-SEARCH-005",
    layer="simulator",
    suite="bcsfuse-simulator",
    covers=[
        "POST /v1/workers/{worker_id}/sync",
        "POST /v1/search",
        "PATCH /v1/workers/{worker_id}",
        "DELETE /v1/workers/{worker_id}",
    ],
    state="ready",
    summary="Fresh and repeated searches return current content after update",
)
def test_search_after_update(bcsfuse_sim_client, resource_registry, e2e_recorder):
    client = bcsfuse_sim_client
    query = f"specialty{uuid4().hex[:12]}"
    worker = _create_worker(client, resource_registry, query)
    original = _search(client, query)
    e2e_recorder.expect("before_update", original[worker]["short_profile"], query)
    updated = f"revised{uuid4().hex[:12]}"
    response = client.patch(f"/v1/workers/{worker}", json={"description": updated})
    assert response.status_code == 200, response.text
    current = _search(client, updated)
    e2e_recorder.expect("after_update", current[worker]["short_profile"], updated)
    # Hybrid retrieval may still match the old query, but never serve stale content.
    repeated = _search(client, query)
    e2e_recorder.expect(
        "old_query_fresh",
        worker not in repeated or repeated[worker]["short_profile"] == updated,
        True,
    )


@e2e_case(
    id="BCSFUSE-SEARCH-006",
    layer="simulator",
    suite="bcsfuse-simulator",
    covers=[
        "POST /v1/workers/{worker_id}/sync",
        "POST /v1/search",
        "POST /v1/recommend",
        "DELETE /v1/workers/{worker_id}",
    ],
    state="ready",
    summary="Deleted workers disappear from search and recommendation",
)
def test_search_after_delete(bcsfuse_sim_client, resource_registry, e2e_recorder):
    client = bcsfuse_sim_client
    query = f"specialty{uuid4().hex[:12]}"
    worker = _create_worker(client, resource_registry, query)
    e2e_recorder.expect("search_before", worker in _search(client, query), True)
    e2e_recorder.expect(
        "recommend_before", worker in _recommended_ids(client, query), True
    )
    response = client.delete(f"/v1/workers/{worker}")
    assert response.status_code == 200, response.text
    e2e_recorder.expect("search_after", worker in _search(client, query), False)
    e2e_recorder.expect(
        "recommend_after", worker in _recommended_ids(client, query), False
    )


@e2e_case(
    id="BCSFUSE-WORKER-002",
    layer="simulator",
    suite="bcsfuse-simulator",
    covers=[
        "POST /v1/workers/{worker_id}/sync",
        "GET /v1/workers/{worker_id}/config",
        "PUT /v1/workers/{worker_id}/config",
        "DELETE /v1/workers/{worker_id}",
    ],
    state="ready",
    summary="Stale writes cannot overwrite committed worker configuration",
)
def test_config_version_conflict(bcsfuse_sim_client, resource_registry, e2e_recorder):
    client = bcsfuse_sim_client
    query = f"specialty{uuid4().hex[:12]}"
    worker = _create_worker(client, resource_registry, query)
    path = f"/v1/workers/{worker}/config"
    initial = client.get(path).raise_for_status().json()
    version = initial["version"]
    target = not initial["fusion_enable"]
    saved = client.put(path, json={"version": version, "fusion_enable": target})
    assert saved.status_code == 200, saved.text
    committed = saved.json()["version"]
    e2e_recorder.expect("version_advanced", committed > version, True)
    stale = client.put(path, json={"version": version, "fusion_enable": not target})
    e2e_recorder.expect("conflict_status", stale.status_code, 409)
    e2e_recorder.expect(
        "conflict_code", stale.json()["detail"]["code"], "VERSION_CONFLICT"
    )
    current = client.get(path).raise_for_status().json()
    e2e_recorder.expect(
        "preserved", (current["version"], current["fusion_enable"]), (committed, target)
    )
