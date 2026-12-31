"""Authorization and path-safety regression tests for ``/api/harness/*``.

Covers:
1. Unauthenticated callers receive 401 across all 15 newly protected routes.
2. Non-owner / non-collaborator callers receive 403 across all 10 bot-scoped
   routes (including spoofed entity_id and cross-user scan_id/record_id IDOR).
3. Non-admin callers receive 403 on template write routes (POST/PUT/DELETE).
4. Authorized callers (owner, admin collaborator, authenticated reader, harness
   admin) succeed with 200 across the corresponding endpoints.
5. Offline-batch endpoints reject dangerous ``update_file`` paths with 400 and
   accept valid workspace/skill paths.
"""
from __future__ import annotations

import json

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from agentclaw.community.adapters.http.harness.router import (
    _ScanProgress,
    _extract_from_patch_record_id,
    _extract_from_scan_id,
    _progress_store,
    _resolve_authoritative_owner,
)
from agentclaw.community.api.patch_engine_service import PatchEngineProtocol
from agentclaw.community.api.patch_planner_service import PatchPlannerProtocol
from agentclaw.community.core.bot_collaborator.services.collaborator_lock_service import (
    CollaboratorLockService,
)
from agentclaw.community.core.harness.models import (
    FindingsReport,
    Layer,
    PatchDefinition,
    PatchRecord,
    PatchStatus,
    PatchTarget,
)
from agentclaw.community.core.repository.protocols.bot import (
    BotRepository,
    CollaboratorRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.harness import (
    HarnessPatchRecordRepository,
    HarnessPatchRepository,
    HarnessScanRecordRepository,
)
from tests.community.factories.access import make_staff_user
from tests.community.factories.bot_collaborator import make_bot
from tests.community.framework import bind_method


_OWNER = "u_owner"
_COLLAB = "u_collab"
_STRANGER = "u_stranger"
_ADMIN = "100000"
_BOT_ID = "bot_harness_authz"
_OTHER_BOT_ID = "bot_other_authz"


@pytest.fixture(autouse=True)
def _isolate_harness_progress_store():
    """Clear the module-level scan progress store before and after each test.

    Prevents stale in-memory ``scan_id`` entries left by prior tests on the
    same xdist worker (e.g. ``test_harness_admin_router.py``) from colliding
    with freshly auto-incremented SQLite scan IDs in this module.
    """
    for key in list(_progress_store.keys()):
        _progress_store.pop(key, None)
    yield
    for key in list(_progress_store.keys()):
        _progress_store.pop(key, None)


@pytest.fixture
def client(app_with_testing_modules):
    return TestClient(app_with_testing_modules)


def _seed_harness_world(world) -> dict[str, int]:
    """Seed users, bot, collaborator, scan record, patch, and patch record."""
    for uid in (_OWNER, _COLLAB, _STRANGER, _ADMIN):
        make_staff_user(world, user_id=uid)

    make_bot(world, bot_id=_BOT_ID, owner_id=_OWNER)
    make_bot(world, bot_id=_OTHER_BOT_ID, owner_id=_STRANGER)

    bot = world.get(BotRepository).get_by_id(_BOT_ID)
    world.get(CollaboratorRepositoryProtocol).insert(
        {
            "bot_pk": bot["id"],
            "bot_id": _BOT_ID,
            "owner_id": _OWNER,
            "user_id": _COLLAB,
            "user_name": _COLLAB,
            "role": "admin",
            "operator_id": _OWNER,
        }
    )

    scan_repo = world.get(HarnessScanRecordRepository)
    scan_id = scan_repo.create(
        FindingsReport(
            bot_id=_BOT_ID,
            entity_id=_OWNER,
            scan_type="full",
            layer=Layer.L1,
            health_score=88,
            score_grade="good",
            status="completed",
        )
    )
    other_scan_id = scan_repo.create(
        FindingsReport(
            bot_id=_OTHER_BOT_ID,
            entity_id=_STRANGER,
            scan_type="full",
            layer=Layer.L1,
            health_score=91,
            score_grade="excellent",
            status="completed",
        )
    )

    patch_repo = world.get(HarnessPatchRepository)
    patch_id = patch_repo.create(
        PatchDefinition(
            template_id=0,
            name="AGENTS.md",
            layer=Layer.L1,
            content=json.dumps(
                [
                    {
                        "op": "update_md",
                        "target": "AGENTS.md",
                        "detail": {"src_content": "old", "dst_content": "new"},
                    }
                ]
            ),
        )
    )

    patch_record_repo = world.get(HarnessPatchRecordRepository)
    applied_record_id = patch_record_repo.create(
        PatchRecord(
            bot_id=_BOT_ID,
            entity_id=_OWNER,
            patch_id=patch_id,
            layer=Layer.L1,
            target=PatchTarget(files=["AGENTS.md"]),
            status=PatchStatus.APPLIED,
        )
    )
    planned_record_id = patch_record_repo.create(
        PatchRecord(
            bot_id=_BOT_ID,
            entity_id=_OWNER,
            patch_id=patch_id,
            layer=Layer.L1,
            target=PatchTarget(files=["AGENTS.md"]),
            status=PatchStatus.PLANNED,
        )
    )

    async def _preview(_self, **_kwargs):
        return "AGENTS.md", [("update_md", "AGENTS.md", "diff", "new")]

    async def _rollback_by_patch(_self, **_kwargs):
        return True, "Rollback successful"

    async def _rollback(_self, *, record, **_kwargs):
        record.status = PatchStatus.ROLLED_BACK
        return record

    async def _generate_patches(_self, **_kwargs):
        return []

    bind_method(world, PatchEngineProtocol, "preview", _preview)
    bind_method(world, PatchEngineProtocol, "rollback_by_patch", _rollback_by_patch)
    bind_method(world, PatchEngineProtocol, "rollback", _rollback)
    bind_method(world, PatchPlannerProtocol, "generate_and_save_patches", _generate_patches)

    return {
        "scan_id": scan_id,
        "other_scan_id": other_scan_id,
        "patch_id": patch_id,
        "applied_record_id": applied_record_id,
        "planned_record_id": planned_record_id,
    }


def _acquire_edit_lock(world, *, user_id: str) -> None:
    lock_svc = world.get(CollaboratorLockService)
    lock_svc.acquire_lock(bot_id=_BOT_ID, owner_id=_OWNER, user_id=user_id)


# ── 1. Unauthenticated requests return 401 across all 15 endpoints ──


@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    [
        ("POST", "/api/harness/preview", {"json": {"bot_id": _BOT_ID, "entity_id": _OWNER, "patch_id_list": [1]}}),
        ("POST", "/api/harness/rollback", {"json": {"bot_id": _BOT_ID, "entity_id": _OWNER, "patch_id": 1}}),
        ("POST", "/api/harness/patch-records/1/rollback", {"params": {"entity_id": _OWNER}}),
        ("POST", "/api/harness/generate-patches", {"json": {"bot_id": _BOT_ID, "entity_id": _OWNER}}),
        ("GET", "/api/harness/patch-records", {"params": {"bot_id": _BOT_ID, "entity_id": _OWNER}}),
        ("GET", "/api/harness/patches", {"params": {"bot_id": _BOT_ID, "entity_id": _OWNER}}),
        ("GET", "/api/harness/diagnose/1", {}),
        ("GET", "/api/harness/diagnose/1/report", {}),
        ("GET", "/api/harness/diagnose/recent", {"params": {"bot_id": _BOT_ID, "entity_id": _OWNER}}),
        ("GET", "/api/harness/diagnose/records", {"params": {"bot_id": _BOT_ID, "entity_id": _OWNER}}),
        ("POST", "/api/harness/templates", {"json": {"name": "tpl-unauth"}}),
        ("GET", "/api/harness/templates", {}),
        ("GET", "/api/harness/templates/1", {}),
        ("PUT", "/api/harness/templates/1", {"json": {"description": "x"}}),
        ("DELETE", "/api/harness/templates/1", {}),
    ],
)
def test_unauthenticated_requests_return_401(client, method, path, kwargs):
    resp = client.request(method, path, **kwargs)
    assert resp.status_code == 401, f"{method} {path} returned {resp.status_code}: {resp.text}"


# ── 2. Non-owner / non-collaborator returns 403 on all 10 bot-scoped endpoints ──


def test_stranger_gets_403_on_all_bot_scoped_endpoints(client, world):
    ids = _seed_harness_world(world)
    headers = {"x-user-id": _STRANGER}

    cases = [
        ("POST", "/api/harness/preview", {"json": {"bot_id": _BOT_ID, "entity_id": _OWNER, "patch_id_list": [ids["patch_id"]]}}),
        # Spoofed entity_id matching attacker must STILL be rejected for an existing victim bot.
        ("POST", "/api/harness/preview", {"json": {"bot_id": _BOT_ID, "entity_id": _STRANGER, "patch_id_list": [ids["patch_id"]]}}),
        # Omitted entity_id with unknown bot_id must fail closed (cannot preview other users' patches).
        ("POST", "/api/harness/preview", {"json": {"bot_id": "nonexistent_bot_x", "patch_id_list": [ids["patch_id"]]}}),
        ("POST", "/api/harness/rollback", {"json": {"bot_id": _BOT_ID, "entity_id": _OWNER, "patch_id": ids["patch_id"]}}),
        ("POST", "/api/harness/rollback", {"json": {"bot_id": _BOT_ID, "entity_id": _STRANGER, "patch_id": ids["patch_id"]}}),
        ("POST", f"/api/harness/patch-records/{ids['applied_record_id']}/rollback", {"params": {"entity_id": _STRANGER}}),
        ("POST", "/api/harness/generate-patches", {"json": {"bot_id": _BOT_ID, "entity_id": _OWNER}}),
        # Cross-bot scan_id IDOR on generate-patches.
        ("POST", "/api/harness/generate-patches", {"json": {"bot_id": _OTHER_BOT_ID, "entity_id": _STRANGER, "scan_id": ids["scan_id"]}}),
        # Cross-bot record_id IDOR on apply.
        ("POST", "/api/harness/apply", {"json": {"bot_id": _OTHER_BOT_ID, "entity_id": _STRANGER, "record_id": ids["planned_record_id"]}}),
        ("GET", "/api/harness/patch-records", {"params": {"bot_id": _BOT_ID, "entity_id": _OWNER}}),
        ("GET", "/api/harness/patches", {"params": {"bot_id": _BOT_ID, "entity_id": _OWNER}}),
        ("GET", f"/api/harness/diagnose/{ids['scan_id']}", {}),
        ("GET", f"/api/harness/diagnose/{ids['scan_id']}/report", {}),
        ("GET", "/api/harness/diagnose/recent", {"params": {"bot_id": _BOT_ID, "entity_id": _OWNER}}),
        ("GET", "/api/harness/diagnose/records", {"params": {"bot_id": _BOT_ID, "entity_id": _OWNER}}),
    ]

    for method, path, kwargs in cases:
        resp = client.request(method, path, headers=headers, **kwargs)
        assert resp.status_code == 403, f"{method} {path} {kwargs} returned {resp.status_code}: {resp.text}"


# ── 3. Owner and collaborator succeed with 200 on bot-scoped endpoints ──


@pytest.mark.parametrize("actor", [_OWNER, _COLLAB])
def test_owner_and_collaborator_succeed_on_bot_scoped_endpoints(client, world, actor):
    ids = _seed_harness_world(world)
    _acquire_edit_lock(world, user_id=actor)
    headers = {"x-user-id": actor}

    resp = client.post(
        "/api/harness/preview",
        headers=headers,
        json={"bot_id": _BOT_ID, "entity_id": _OWNER, "patch_id_list": [ids["patch_id"]]},
    )
    assert resp.status_code == 200, resp.text

    resp = client.post(
        "/api/harness/rollback",
        headers=headers,
        json={"bot_id": _BOT_ID, "entity_id": _OWNER, "patch_id": ids["patch_id"]},
    )
    assert resp.status_code == 200, resp.text

    resp = client.post(
        f"/api/harness/patch-records/{ids['applied_record_id']}/rollback",
        headers=headers,
        params={"entity_id": _OWNER},
    )
    assert resp.status_code == 200, resp.text

    resp = client.post(
        "/api/harness/generate-patches",
        headers=headers,
        json={"bot_id": _BOT_ID, "entity_id": _OWNER, "scan_id": ids["scan_id"]},
    )
    assert resp.status_code == 200, resp.text

    for method, path, params in [
        ("GET", "/api/harness/patch-records", {"bot_id": _BOT_ID, "entity_id": _OWNER}),
        ("GET", "/api/harness/patches", {"bot_id": _BOT_ID, "entity_id": _OWNER}),
        ("GET", f"/api/harness/diagnose/{ids['scan_id']}", None),
        ("GET", f"/api/harness/diagnose/{ids['scan_id']}/report", None),
        ("GET", "/api/harness/diagnose/recent", {"bot_id": _BOT_ID, "entity_id": _OWNER}),
        ("GET", "/api/harness/diagnose/records", {"bot_id": _BOT_ID, "entity_id": _OWNER}),
    ]:
        resp = client.request(method, path, headers=headers, params=params)
        assert resp.status_code == 200, f"{actor} {method} {path} -> {resp.status_code}: {resp.text}"


# ── 4. Template CRUD authorization (admin writes, authenticated reads) ──


def test_templates_write_requires_admin_and_read_allows_logged_in_user(client, world):
    _seed_harness_world(world)

    # Non-admin writes are rejected with 403.
    r = client.post("/api/harness/templates", headers={"x-user-id": _OWNER}, json={"name": "non-admin-tpl"})
    assert r.status_code == 403

    # Admin creates a valid template -> 200.
    r = client.post(
        "/api/harness/templates",
        headers={"x-user-id": _ADMIN},
        json={
            "name": "admin-tpl",
            "layer": "L1",
            "target": {"files": ["AGENTS.md"], "sections": []},
            "operations": [{"op": "update_file", "target": "skills/demo/SKILL.md"}],
        },
    )
    assert r.status_code == 200, r.text
    tpl_id = r.json()["id"]

    # Admin cannot create a template with an unsafe update_file target -> 400.
    r = client.post(
        "/api/harness/templates",
        headers={"x-user-id": _ADMIN},
        json={
            "name": "unsafe-tpl",
            "layer": "L1",
            "target": {"files": [], "sections": []},
            "operations": [{"op": "update_file", "target": "/etc/passwd"}],
        },
    )
    assert r.status_code == 400

    # Authenticated non-admin can read list & detail -> 200.
    assert client.get("/api/harness/templates", headers={"x-user-id": _OWNER}).status_code == 200
    assert client.get(f"/api/harness/templates/{tpl_id}", headers={"x-user-id": _OWNER}).status_code == 200

    # Non-admin PUT / DELETE -> 403.
    assert client.put(
        f"/api/harness/templates/{tpl_id}",
        headers={"x-user-id": _OWNER},
        json={"description": "hijack"},
    ).status_code == 403
    assert client.delete(
        f"/api/harness/templates/{tpl_id}",
        headers={"x-user-id": _OWNER},
    ).status_code == 403

    # Admin PUT / DELETE -> 200.
    assert client.put(
        f"/api/harness/templates/{tpl_id}",
        headers={"x-user-id": _ADMIN},
        json={"description": "updated by admin"},
    ).status_code == 200
    assert client.delete(
        f"/api/harness/templates/{tpl_id}",
        headers={"x-user-id": _ADMIN},
    ).status_code == 200


# ── 5. Offline batch path validation guardrails ──


@pytest.mark.parametrize(
    "unsafe_target",
    [
        "../../etc/passwd",
        "/etc/passwd",
        "/app/sitecustomize.py",
        "skills/evil\x00.md",
        "skills\\evil.md",
    ],
)
def test_offline_batch_rejects_unsafe_update_file_patch_paths(client, world, unsafe_target):
    resp = client.post(
        "/api/harness/diagnose/records/offline-batch",
        json={
            "bot_id": _BOT_ID,
            "entity_id": _OWNER,
            "records": [
                {
                    "scan_dim": "capability",
                    "health_score": 80,
                    "duration_ms": 10,
                    "scan_type": "offline_20261231",
                    "patches": [
                        {
                            "template_id": 1,
                            "name": "bad-patch",
                            "content": json.dumps(
                                [
                                    {
                                        "op": "update_file",
                                        "target": unsafe_target,
                                        "detail": {"src_content": "a", "dst_content": "b"},
                                    }
                                ]
                            ),
                        }
                    ],
                }
            ],
        },
    )
    assert resp.status_code == 400, resp.text
    # Rejected payload must not persist scan records.
    records, total = world.get(HarnessScanRecordRepository).list_records(
        bot_id=_BOT_ID, entity_id=_OWNER,
    )
    assert total == 0 and records == []


def test_offline_batch_accepts_safe_update_file_patch_path(client, world):
    resp = client.post(
        "/api/harness/diagnose/records/offline-batch",
        json={
            "bot_id": _BOT_ID,
            "entity_id": _OWNER,
            "records": [
                {
                    "scan_dim": "capability",
                    "health_score": 92,
                    "duration_ms": 15,
                    "scan_type": "offline_20261231",
                    "patches": [
                        {
                            "template_id": 1,
                            "name": "safe-skill-patch",
                            "content": json.dumps(
                                [
                                    {
                                        "op": "update_file",
                                        "target": "/home/admin/.openclaw/workspace/skills/demo/SKILL.md",
                                        "detail": {"src_content": "a", "dst_content": "b"},
                                    }
                                ]
                            ),
                        }
                    ],
                }
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["inserted"] == 1
    assert resp.json()["patch_inserted"] == 1


def test_batch_create_scan_records_rejects_malformed_patch_ids(client):
    for bad_patch_ids in ("not-json", '["str-id"]', "[true]", '{"a": 1}'):
        resp = client.post(
            "/api/harness/diagnose/records",
            json={
                "bot_id": _BOT_ID,
                "entity_id": _OWNER,
                "records": [
                    {
                        "scan_dim": "capability",
                        "health_score": 90,
                        "duration_ms": 12,
                        "patch_ids": bad_patch_ids,
                    }
                ],
            },
        )
        assert resp.status_code == 400, f"patch_ids={bad_patch_ids!r} -> {resp.status_code}"

    ok_resp = client.post(
        "/api/harness/diagnose/records",
        json={
            "bot_id": _BOT_ID,
            "entity_id": _OWNER,
            "records": [
                {
                    "scan_dim": "capability",
                    "health_score": 90,
                    "duration_ms": 12,
                    "patch_ids": "[1, 2]",
                }
            ],
        },
    )
    assert ok_resp.status_code == 200, ok_resp.text


# ── 6. Edge-case coverage for extractors, preview/apply guards, template updates ──


def test_empty_bot_id_on_patches_returns_400_and_missing_records_return_404(client, world):
    _seed_harness_world(world)
    headers = {"x-user-id": _OWNER}

    # Empty bot_id reaches handler validation (400) rather than crashing in extractor.
    resp = client.get(
        "/api/harness/patches",
        headers=headers,
        params={"bot_id": "", "entity_id": _OWNER},
    )
    assert resp.status_code == 400

    # Non-existent scan_id and patch record_id return 404 (not 403/500).
    assert client.get("/api/harness/diagnose/999999", headers=headers).status_code == 404
    assert (
        client.post(
            "/api/harness/patch-records/999999/rollback",
            headers=headers,
            params={"entity_id": _OWNER},
        ).status_code
        == 404
    )


def test_in_memory_progress_store_scan_authz_and_preview_scan_id_checks(client, world):
    ids = _seed_harness_world(world)
    _progress_store[501] = _ScanProgress(
        scan_id=501,
        bot_id=_BOT_ID,
        entity_id=_OWNER,
    )
    _progress_store[502] = _ScanProgress(
        scan_id=502,
        bot_id=_OTHER_BOT_ID,
        entity_id=_STRANGER,
    )

    # Owner can poll in-memory scan; stranger gets 403.
    assert client.get("/api/harness/diagnose/501", headers={"x-user-id": _OWNER}).status_code == 200
    assert client.get("/api/harness/diagnose/501", headers={"x-user-id": _STRANGER}).status_code == 403

    # Preview with missing scan_id -> 404; cross-bot scan_id -> 403; matching scan_id -> 200.
    resp = client.post(
        "/api/harness/preview",
        headers={"x-user-id": _OWNER},
        json={"bot_id": _BOT_ID, "entity_id": _OWNER, "scan_id": 999999, "patch_id_list": [ids["patch_id"]]},
    )
    assert resp.status_code == 404

    resp = client.post(
        "/api/harness/preview",
        headers={"x-user-id": _OWNER},
        json={"bot_id": _BOT_ID, "entity_id": _OWNER, "scan_id": 502, "patch_id_list": [ids["patch_id"]]},
    )
    assert resp.status_code == 403

    resp = client.post(
        "/api/harness/preview",
        headers={"x-user-id": _OWNER},
        json={"bot_id": _BOT_ID, "entity_id": _OWNER, "scan_id": 501, "patch_id_list": [ids["patch_id"]]},
    )
    assert resp.status_code == 200


def test_admin_apply_rejects_mismatched_record_bot_id(client, world):
    ids = _seed_harness_world(world)
    resp = client.post(
        "/api/harness/admin/apply",
        headers={"x-user-id": _ADMIN},
        json={
            "bot_id": _OTHER_BOT_ID,
            "entity_id": _ADMIN,
            "record_id": ids["planned_record_id"],
        },
    )
    assert resp.status_code == 403


def test_admin_update_template_validates_operations_paths(client, world):
    _seed_harness_world(world)
    headers = {"x-user-id": _ADMIN}
    created = client.post(
        "/api/harness/templates",
        headers=headers,
        json={"name": "tpl-update-guard", "layer": "L1", "target": {"files": [], "sections": []}},
    )
    assert created.status_code == 200
    tpl_id = created.json()["id"]

    bad = client.put(
        f"/api/harness/templates/{tpl_id}",
        headers=headers,
        json={"operations": [{"op": "update_file", "target": "../../etc/passwd"}]},
    )
    assert bad.status_code == 400

    good = client.put(
        f"/api/harness/templates/{tpl_id}",
        headers=headers,
        json={"operations": [{"op": "update_file", "target": "skills/demo/SKILL.md"}]},
    )
    assert good.status_code == 200


@pytest.mark.asyncio
async def test_permission_extractors_fail_closed_on_repo_errors_and_missing_injector():
    # Non-dict bot object with owner_id attribute is resolved accurately.
    obj_repo = MagicMock()
    obj_repo.get_by_id.return_value = SimpleNamespace(owner_id=_OWNER)
    ctx_obj = SimpleNamespace(injector=MagicMock(get=MagicMock(return_value=obj_repo)))
    params = _resolve_authoritative_owner(_BOT_ID, _STRANGER, ctx_obj)
    assert params.owner_id == _OWNER

    # BotRepository error fails closed (sentinel owner, never caller-spoofed owner).
    failing_repo = MagicMock()
    failing_repo.get_by_id.side_effect = RuntimeError("db down")
    ctx_fail = SimpleNamespace(injector=MagicMock(get=MagicMock(return_value=failing_repo)))
    params = _resolve_authoritative_owner(_BOT_ID, _STRANGER, ctx_fail)
    assert params.owner_id != _STRANGER
    assert params.owner_id is not None

    # _extract_from_scan_id edge cases: None, invalid int, missing injector, DB error.
    ctx_no_inj = SimpleNamespace(injector=None)
    assert (await _extract_from_scan_id(None, ctx_no_inj)).bot_id is None
    assert (await _extract_from_scan_id("not-an-int", ctx_no_inj)).bot_id is None
    assert (await _extract_from_scan_id(7, ctx_no_inj)).owner_id is not None
    assert (await _extract_from_scan_id(7, ctx_fail)).owner_id is not None

    # _extract_from_patch_record_id edge cases: None, invalid int, missing injector, DB error.
    assert (await _extract_from_patch_record_id(None, ctx_no_inj)).bot_id is None
    assert (await _extract_from_patch_record_id("not-an-int", ctx_no_inj)).bot_id is None
    assert (await _extract_from_patch_record_id(9, ctx_no_inj)).owner_id is not None
    assert (await _extract_from_patch_record_id(9, ctx_fail)).owner_id is not None
