"""GET /api/bots/by-ids — 按 botId 批量读 Bot 展示元数据(botName 补全).

契约(2026-12-10 与前端对齐):
- 仅登录态门槛,不按 owner/collaborator 过滤——补名对象常为非本人 Bot;
- 白名单展示字段;ext **不整包返回**,仅平铺 ``is_domain_bot``/``arch_domain``
  两个展示键;entity_id、engine_types、device/binding 仍永不透出;
- 解析不到的 id(不存在/软删/跨环境租户)缺席 items,调用方回落裸 botId;
- bot_ids 去重后 ≤100,空列表/超限 400。
"""
from __future__ import annotations

from agentclaw.community.core.repository.implementations.bot.bot import (
    BotRepository,
)
from tests.community.factories.access import make_staff_user
from tests.community.factories.bot_collaborator import make_bot
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)

# ============================================================================
# Test setup
# ============================================================================


def _seed_bots_for_meta(world):
    """一只域架构 Bot(ext.is_domain_bot) + 一只普通 Bot + 一只待删除 Bot."""
    make_staff_user(world, user_id="u_meta")
    bot_repo = world.get(BotRepository)
    base = {
        "owner_id": "u_meta",
        "bot_type": "personal",
        "status": "ACTIVE",
        "entity_id": "u_meta",
        "entity_type": "user",
        "creator_id": "u_meta",
    }
    bot_repo.insert({
        **base,
        "bot_id": "bot_arch",
        "bot_name": "中心架构师",
        "template_type": "architect",
        "active_engine": "claude_code",
        "owner_name": "子贱",
        "ext": {"is_domain_bot": True, "arch_domain": "智能研发"},
    })
    bot_repo.insert({
        **base,
        "bot_id": "bot_app",
        "bot_name": "支付应用",
        "active_engine": "openclaw",
        "owner_name": "子贱",
    })
    make_bot(world, bot_id="bot_deleteme", owner_id="u_meta", status="ACTIVE")


def _assert_meta_projection(response, world):
    """白名单投影 + 缺席 id 不产错误行 + 敏感字段永不出现."""
    data = response.json()["data"]
    items = {bot["bot_id"]: bot for bot in data["items"]}
    assert set(items) == {"bot_arch", "bot_app"}, (
        f"unresolved ids must be absent, got {sorted(items)}"
    )
    arch = items["bot_arch"]
    assert arch["bot_name"] == "中心架构师"
    assert arch["template_type"] == "architect"
    assert arch["is_domain_bot"] is True
    assert arch["bot_type"] == "personal"
    assert arch["status"] == "ACTIVE"
    assert arch["owner_id"] == "u_meta"
    # 未归属业务空间的 bot space_id 为 None——键恒在、值可空。
    assert arch["space_id"] is None
    assert arch["owner_name"] == "子贱"
    assert arch["active_engine"] == "claude_code"
    assert arch["bot_desc"] is None, "bot_desc must be projected (nullable)"
    assert arch["gmt_create"], "gmt_create must be projected"
    assert items["bot_app"]["is_domain_bot"] is False
    assert items["bot_app"].get("arch_domain") is None, (
        "non-domain bot has no arch_domain"
    )
    assert arch["arch_domain"] == "智能研发", "ext.arch_domain must be lifted"
    forbidden = {
        "entity_id": None,
        "engine_types": None,
        "device_id": None,
        "binding_id": None,
        "ext": None,
    }
    for bot in items.values():
        for field in forbidden:
            assert field not in bot, f"{field} must never be served, got {bot}"
    assert data["total"] == 2


def _assert_missing_bot_absent(response, world):
    data = response.json()["data"]
    bot_ids = {bot["bot_id"] for bot in data["items"]}
    assert "bot_deleteme" not in bot_ids, "soft-deleted bot must be absent"
    assert "bot_arch" in bot_ids, "live sibling must still resolve"


# ============================================================================
# GET /api/bots/by-ids
# ============================================================================


@endpoint_test(
    method="GET",
    path="/api/bots/by-ids",
    scenario="ok_meta_projection",
    input=CaseInput(
        headers={"x-user-id": "u_meta"},
        # 重复 + 空格 + 不存在 id:服务端去重、忽略空白、缺席不报错。
        query_params={"bot_ids": "bot_arch, bot_app,,bot_arch,bot_missing"},
    ),
    seed=_seed_bots_for_meta,
    expect=ExpectSuccess(
        status=200,
        json_contains={"success": True},
    ),
    extra_assertions=(_assert_meta_projection,),
)
def bots_by_ids_meta_projection():
    """Whitelisted display metadata for resolved ids; unresolved ids absent."""


@endpoint_test(
    method="GET",
    path="/api/bots/by-ids",
    scenario="ok_foreign_ids_without_ownership",
    input=CaseInput(
        headers={"x-user-id": "u_other"},
        query_params={"bot_ids": "bot_arch,bot_app"},
    ),
    seed=_seed_bots_for_meta,
    expect=ExpectSuccess(
        status=200,
        json_contains={"success": True},
    ),
    extra_assertions=(_assert_meta_projection,),
)
def bots_by_ids_foreign_user_reads_meta():
    """非 owner 登录用户也能补名——这正是本端点相对 by-owner 的语义差."""


@endpoint_test(
    method="GET",
    path="/api/bots/by-ids",
    scenario="ok_soft_deleted_excluded",
    input=CaseInput(
        headers={"x-user-id": "u_meta"},
        query_params={"bot_ids": "bot_arch,bot_deleteme"},
    ),
    seed=lambda world: (
        _seed_bots_for_meta(world),
        world.get(BotRepository).soft_delete_by_owner(
            "bot_deleteme", "u_meta"
        ),
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={"success": True},
    ),
    extra_assertions=(_assert_missing_bot_absent,),
)
def bots_by_ids_excludes_soft_deleted():
    """Soft-deleted rows stay invisible to the id batch read."""


@endpoint_test(
    method="GET",
    path="/api/bots/by-ids",
    scenario="err_empty_ids",
    input=CaseInput(
        headers={"x-user-id": "u_meta"},
        query_params={"bot_ids": " ,"},
    ),
    expect=ExpectError(
        status=200,
        json_contains={"success": False, "message": "bot_ids 不能为空"},
    ),
)
def bots_by_ids_rejects_empty():
    """Blank id list is a 400-shaped envelope, not an unfiltered full read."""


@endpoint_test(
    method="GET",
    path="/api/bots/by-ids",
    scenario="err_over_limit",
    input=CaseInput(
        headers={"x-user-id": "u_meta"},
        query_params={"bot_ids": ",".join(f"bot_{i}" for i in range(101))},
    ),
    expect=ExpectError(
        status=200,
        json_contains={"success": False, "message": "bot_ids 去重后最多 100 个"},
    ),
)
def bots_by_ids_rejects_over_100():
    """Over-cap batch is rejected at the boundary before any DB read."""
