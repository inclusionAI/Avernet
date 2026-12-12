"""Safe legacy envelopes and disposable Bot cleanup shared by P1-C cases."""


def checked(response):
    status, payload = response
    assert status == 200, f"legacy HTTP status {status}"
    assert payload.get("success") is True, f"legacy business code {payload.get('error_code')}"
    return payload.get("data")


def rejected(payload, code):
    assert payload.get("success") is False
    assert payload.get("error_code") == code
    assert payload.get("data") is None


def track_legacy_bot(client, registry, bot_id):
    path = "/api/bots/" + bot_id
    query = {"owner_id": client.staff_id}

    def remove():
        status, _ = client.get_bot(bot_id)
        if status != 404:
            checked(client.request("DELETE", path, query=query))
        assert client.get_bot(bot_id)[0] == 404
        rows = checked(client.request("GET", "/api/bots/by-owner"))["items"]
        assert bot_id not in [row["bot_id"] for row in rows]
        assert checked(client.request("GET", "/api/bots/by-ids", query={"bot_ids": bot_id}))["items"] == []

    registry.register("legacy Bot", bot_id, remove)


def track_personal_baas(client, registry, recorder):
    """Destroy only BaaS identities linked to this case after Backend deletion."""
    import os

    import httpx
    import pytest

    url, tenant = os.environ.get("SIM_BAAS_URL"), os.environ.get("SIM_BAAS_TENANT")
    if not url or not tenant:
        reason = "SIM_BAAS_URL and SIM_BAAS_TENANT required for personal Bot runtime cleanup"
        recorder.mark_blocked(reason)
        pytest.fail(reason)
    bot_ids = set()
    baas = httpx.Client(base_url=url, params={"tenant": tenant}, timeout=60, trust_env=False)

    def cleanup():
        try:
            handles: set[str] = set()
            page = 1
            while True:
                response = baas.get("/api/v1/bots", params={"page": page, "page_size": 100})
                assert response.status_code == 200
                page_data = response.json()["data"]
                rows = page_data["items"]
                handles.update(
                    row["bot_uuid"] for row in rows
                    if row["name"] in bot_ids or client.run_id in row["name"]
                )
                if not rows or page * 100 >= page_data.get("total", 0):
                    break
                page += 1

            def absent():
                pending = 0
                for handle in handles:
                    path = "/api/v1/bots/" + handle
                    detail, devices = baas.get(path), baas.get(path + "/devices")
                    if detail.status_code == devices.status_code == 404:
                        continue
                    assert detail.status_code in (200, 404) and devices.status_code in (200, 404)
                    pending += 1
                    if detail.status_code == 200 and detail.json()["data"]["status"] != "DESTROYING":
                        result = baas.post(path + "/destroy", json={
                            "operator": client.staff_id,
                            "request_id": client.run_id + handle,
                            "auto_approve_publish": True,
                        })
                        assert result.status_code in (200, 202, 400, 404, 409)
                return pending == 0, pending

            assert client.wait_until(absent, timeout=420, desc="personal BaaS Bot and devices absent") == 0
        finally:
            baas.close()

    registry.register("personal BaaS runtimes", client.run_id, cleanup)
    return bot_ids
