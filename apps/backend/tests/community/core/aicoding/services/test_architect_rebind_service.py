"""Unit tests for the rebind-architect-bot feature.

Covers the new methods:
- ArchitectRebindService._get_architect_domain_or_raise
- ArchitectRebindService._rebind_coding_bot_to_architect
- ArchitectRebindService.rebind_architect_bot (single)
- ArchitectRebindService.rebind_architect_bot_batch

Contract pinned here (open source): the owner boundary lives on the architect
side (owner-scoped), and the per-coding-bot helper only validates existence +
type. The batch flow returns a per-item error_code map and never leaks the
template/token ciphertext.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from agentclaw.community.core.bot_management.services.bot_service import (
    BotNotFoundError,
    BotPermissionError,
    BotServiceError,
)

from agentclaw.community.core.aicoding.services.architect_rebind_service import (
    ArchitectRebindService,
)
from agentclaw.community.core.bot_management.services.accs_registry_service import (
    AccsBotRegistryService,
    AccsRegistryError,
)
from agentclaw.community.di.accs_registry_config import AccsRegistryConfig


ARCH_ID = "arch1"
OPERATOR = "u001"
TARGET_ID = "arch2"


def _make_service() -> ArchitectRebindService:
    svc = ArchitectRebindService.__new__(ArchitectRebindService)
    svc._repository = MagicMock()
    svc._template_service = MagicMock()
    svc._accs_registry = MagicMock()
    # 锁存直通：挂载点断言仍按行派生值比较（同秒递增行为在 service 侧测试）
    svc._accs_registry.reserve_revision = MagicMock(
        side_effect=lambda principals, base: base
    )
    return svc


def _architect_bot(bot_id: str = ARCH_ID, is_domain: bool = True) -> dict:
    return {
        "bot_id": bot_id,
        "owner_id": OPERATOR,
        "ext": {"is_domain_bot": True} if is_domain else {},
    }


def _coding_bot(bot_id: str = "c1", template_type: str = "applicationCoding") -> dict:
    return {
        "bot_id": bot_id,
        "template_type": template_type,
        "owner_id": OPERATOR,
        # bot 行时间早于换绑时刻：move 的 revision = max(bot 行, 模板行) 取模板
        "gmt_modified": "2026-11-01T00:00:00Z",
    }


def _template(bot_id: str = "c1", ext: dict | None = None) -> dict:
    return {"bot_id": bot_id, "ext": ext if ext is not None else {}}


# ===========================================================================
# _get_architect_domain_or_raise
# ===========================================================================
class TestGetArchitectDomainOrRaise:
    def test_not_owned_raises_permission_and_is_owner_scoped(self):
        svc = _make_service()
        svc._repository.get_by_id_and_owner.return_value = None
        with pytest.raises(BotPermissionError):
            svc._get_architect_domain_or_raise(ARCH_ID, OPERATOR)
        # owner-scoped, never the plain get_by_id (avoid enumeration leak)
        svc._repository.get_by_id_and_owner.assert_called_once_with(ARCH_ID, OPERATOR)
        svc._repository.get_by_id.assert_not_called()

    def test_not_a_domain_bot_raises_service_error(self):
        svc = _make_service()
        svc._repository.get_by_id_and_owner.return_value = _architect_bot(is_domain=False)
        with pytest.raises(BotServiceError):
            svc._get_architect_domain_or_raise(ARCH_ID, OPERATOR)

    def test_ext_none_raises_service_error(self):
        svc = _make_service()
        arch = _architect_bot()
        arch["ext"] = None
        svc._repository.get_by_id_and_owner.return_value = arch
        with pytest.raises(BotServiceError):
            svc._get_architect_domain_or_raise(ARCH_ID, OPERATOR)

    def test_is_domain_bot_not_boolean_raises_service_error(self):
        svc = _make_service()
        arch = _architect_bot()
        arch["ext"] = {"is_domain_bot": "true"}  # truthy string, but not boolean True
        svc._repository.get_by_id_and_owner.return_value = arch
        with pytest.raises(BotServiceError):
            svc._get_architect_domain_or_raise(ARCH_ID, OPERATOR)

    def test_success_returns_architect(self):
        svc = _make_service()
        arch = _architect_bot()
        svc._repository.get_by_id_and_owner.return_value = arch
        assert svc._get_architect_domain_or_raise(ARCH_ID, OPERATOR) is arch

    def test_ext_stored_as_json_string_is_deserialized_and_succeeds(self):
        svc = _make_service()
        arch = _architect_bot()
        arch["ext"] = '{"is_domain_bot": true}'
        svc._repository.get_by_id_and_owner.return_value = arch
        # ext stored as JSON string -> must be deserialized, then pass domain check
        assert svc._get_architect_domain_or_raise(ARCH_ID, OPERATOR) is arch

    def test_ext_invalid_json_string_is_coerced_and_raises(self):
        svc = _make_service()
        arch = _architect_bot()
        arch["ext"] = "not-json"
        svc._repository.get_by_id_and_owner.return_value = arch
        # broken JSON string -> coerced to {} -> not a domain bot -> service error
        with pytest.raises(BotServiceError):
            svc._get_architect_domain_or_raise(ARCH_ID, OPERATOR)



# ===========================================================================
# _get_architect_domain_by_id_or_raise (target side, not owner-scoped)
# ===========================================================================
class TestGetArchitectDomainByIdOrRaise:
    def test_not_found_raises_bot_not_found(self):
        svc = _make_service()
        svc._repository.get_by_id.return_value = None
        with pytest.raises(BotNotFoundError):
            svc._get_architect_domain_by_id_or_raise(TARGET_ID)
        # not owner-scoped: never calls get_by_id_and_owner
        svc._repository.get_by_id_and_owner.assert_not_called()

    def test_not_a_domain_bot_raises_service_error(self):
        svc = _make_service()
        svc._repository.get_by_id.return_value = _architect_bot(TARGET_ID, is_domain=False)
        with pytest.raises(BotServiceError):
            svc._get_architect_domain_by_id_or_raise(TARGET_ID)

    def test_success_returns_architect_without_owner_check(self):
        svc = _make_service()
        arch = _architect_bot(TARGET_ID)  # owner_id would be OPERATOR but irrelevant
        svc._repository.get_by_id.return_value = arch
        assert svc._get_architect_domain_by_id_or_raise(TARGET_ID) is arch
        svc._repository.get_by_id_and_owner.assert_not_called()

# ===========================================================================
# _rebind_coding_bot_to_architect
# ===========================================================================
class TestRebindCodingBotToArchitect:
    def test_coding_bot_not_found_raises_not_found(self):
        svc = _make_service()
        svc._repository.get_by_id.return_value = None
        with pytest.raises(BotNotFoundError):
            svc._rebind_coding_bot_to_architect("missing", ARCH_ID, OPERATOR, target_architect={"bot_id": TARGET_ID, "bot_name": "T", "owner_id": OPERATOR})
        # owner check moved to architect side -> not used here
        svc._repository.get_by_id_and_owner.assert_not_called()

    def test_wrong_template_type_raises_service_error(self):
        svc = _make_service()
        svc._repository.get_by_id.return_value = _coding_bot(template_type="other")
        with pytest.raises(BotServiceError):
            svc._rebind_coding_bot_to_architect("c1", ARCH_ID, OPERATOR, target_architect={"bot_id": TARGET_ID, "bot_name": "T", "owner_id": OPERATOR})
        svc._template_service.get_template.assert_not_called()

    def test_template_missing_raises_service_error(self):
        svc = _make_service()
        svc._repository.get_by_id.return_value = _coding_bot()
        svc._template_service.get_template.return_value = None
        with pytest.raises(BotServiceError):
            svc._rebind_coding_bot_to_architect("c1", ARCH_ID, OPERATOR, target_architect={"bot_id": TARGET_ID, "bot_name": "T", "owner_id": OPERATOR})

    def test_ext_not_dict_is_coerced_and_rebinds(self):
        svc = _make_service()
        svc._repository.get_by_id.return_value = _coding_bot()
        svc._template_service.get_template.return_value = {"bot_id": "c1", "ext": None}
        svc._template_service.update_template.return_value = {
            "bot_id": "c1", "ext": {"architect_bot_id": ARCH_ID}
        }
        result = svc._rebind_coding_bot_to_architect("c1", ARCH_ID, OPERATOR, target_architect={"bot_id": TARGET_ID, "bot_name": "T", "owner_id": OPERATOR})
        assert result["changed"] is True
        # ext None -> coerced to {} -> only architect_bot_id set
        new_ext = svc._template_service.update_template.call_args.args[1]
        assert new_ext == {"architect_bot_id": ARCH_ID}

    def test_idempotent_noop_does_not_persist(self):
        svc = _make_service()
        svc._repository.get_by_id.return_value = _coding_bot()
        svc._template_service.get_template.return_value = _template(
            ext={"architect_bot_id": ARCH_ID}
        )
        result = svc._rebind_coding_bot_to_architect("c1", ARCH_ID, OPERATOR, target_architect={"bot_id": TARGET_ID, "bot_name": "T", "owner_id": OPERATOR})
        assert result["changed"] is False
        assert result["previous_architect_bot_id"] == ARCH_ID
        svc._template_service.update_template.assert_not_called()

    def test_success_updates_ext_and_returns_changed_true(self):
        svc = _make_service()
        svc._repository.get_by_id.return_value = _coding_bot()
        svc._template_service.get_template.return_value = _template(
            ext={"architect_bot_id": "old", "token": "enc:v1:abc"}
        )
        updated = {"bot_id": "c1", "ext": {"architect_bot_id": ARCH_ID, "token": "enc:v1:abc"}}
        svc._template_service.update_template.return_value = updated
        result = svc._rebind_coding_bot_to_architect("c1", ARCH_ID, OPERATOR, target_architect={"bot_id": TARGET_ID, "bot_name": "T", "owner_id": OPERATOR})
        assert result["changed"] is True
        assert result["previous_architect_bot_id"] == "old"
        assert result["template"] is updated
        call = svc._template_service.update_template.call_args
        assert call.args[0] == "c1"
        assert call.args[1] == {"architect_bot_id": ARCH_ID, "token": "enc:v1:abc"}
        assert call.kwargs == {"template_type": "applicationCoding"}


# ===========================================================================
# rebind_architect_bot (single)
# ===========================================================================
class TestRebindArchitectBot:
    def _setup_source_target(self, svc):
        # SOURCE architect is owned by operator; TARGET architect exists as domain.
        svc._repository.get_by_id_and_owner.return_value = _architect_bot(ARCH_ID)
        svc._repository.get_by_id.return_value = _architect_bot(TARGET_ID)

    def test_empty_args_raises_service_error(self):
        svc = _make_service()
        with pytest.raises(BotServiceError):
            svc.rebind_architect_bot("", ARCH_ID, TARGET_ID, OPERATOR)
        with pytest.raises(BotServiceError):
            svc.rebind_architect_bot("c1", "", TARGET_ID, OPERATOR)
        with pytest.raises(BotServiceError):
            svc.rebind_architect_bot("c1", ARCH_ID, "", OPERATOR)

    def test_source_equals_target_raises(self):
        svc = _make_service()
        with pytest.raises(BotServiceError):
            svc.rebind_architect_bot("c1", ARCH_ID, ARCH_ID, OPERATOR)

    def test_coding_equals_architect_raises(self):
        svc = _make_service()
        with pytest.raises(BotServiceError):
            svc.rebind_architect_bot(ARCH_ID, ARCH_ID, TARGET_ID, OPERATOR)
        with pytest.raises(BotServiceError):
            svc.rebind_architect_bot(TARGET_ID, ARCH_ID, TARGET_ID, OPERATOR)

    def test_source_not_owned_raises_permission(self):
        svc = _make_service()
        svc._repository.get_by_id_and_owner.return_value = None
        with pytest.raises(BotPermissionError):
            svc.rebind_architect_bot("c1", ARCH_ID, TARGET_ID, OPERATOR)
        # must not reach target / coding-bot lookup
        svc._repository.get_by_id.assert_not_called()

    def test_target_not_found_raises_bot_not_found(self):
        svc = _make_service()
        svc._repository.get_by_id_and_owner.return_value = _architect_bot(ARCH_ID)
        svc._repository.get_by_id.return_value = None
        with pytest.raises(BotNotFoundError):
            svc.rebind_architect_bot("c1", ARCH_ID, TARGET_ID, OPERATOR)
        svc._template_service.get_template.assert_not_called()

    def test_success_returns_change(self):
        svc = _make_service()
        self._setup_source_target(svc)
        # _rebind path uses repository.get_by_id for coding-bot too; make coding distinct.
        coding = {TARGET_ID: _architect_bot(TARGET_ID), "c1": _coding_bot("c1")}
        svc._repository.get_by_id.side_effect = lambda bid: coding[bid]
        svc._template_service.get_template.return_value = _template(ext={"architect_bot_id": "old"})
        svc._template_service.update_template.return_value = {
            "bot_id": "c1", "ext": {"architect_bot_id": TARGET_ID}
        }
        result = svc.rebind_architect_bot("c1", ARCH_ID, TARGET_ID, OPERATOR)
        assert result["changed"] is True
        assert result["architect_bot_id"] == TARGET_ID
        # source owner check exactly once
        assert svc._repository.get_by_id_and_owner.call_count == 1

# ===========================================================================
# rebind_architect_bot_batch
# ===========================================================================
class TestRebindArchitectBotBatch:
    def test_empty_args_raises_service_error(self):
        svc = _make_service()
        with pytest.raises(BotServiceError):
            svc.rebind_architect_bot_batch(["c1"], "", TARGET_ID, OPERATOR)
        with pytest.raises(BotServiceError):
            svc.rebind_architect_bot_batch(["c1"], ARCH_ID, "", OPERATOR)

    def test_empty_coding_ids_raises(self):
        svc = _make_service()
        with pytest.raises(BotServiceError):
            svc.rebind_architect_bot_batch([], ARCH_ID, TARGET_ID, OPERATOR)

    def test_all_blank_coding_ids_raises(self):
        svc = _make_service()
        with pytest.raises(BotServiceError):
            svc.rebind_architect_bot_batch(["", ""], ARCH_ID, TARGET_ID, OPERATOR)

    def test_source_in_coding_ids_raises_before_lookup(self):
        svc = _make_service()
        with pytest.raises(BotServiceError):
            svc.rebind_architect_bot_batch(["c1", ARCH_ID], ARCH_ID, TARGET_ID, OPERATOR)
        svc._repository.get_by_id_and_owner.assert_not_called()

    def test_target_in_coding_ids_raises_before_lookup(self):
        svc = _make_service()
        with pytest.raises(BotServiceError):
            svc.rebind_architect_bot_batch(["c1", TARGET_ID], ARCH_ID, TARGET_ID, OPERATOR)
        svc._repository.get_by_id_and_owner.assert_not_called()

    def test_source_equals_target_raises(self):
        svc = _make_service()
        with pytest.raises(BotServiceError):
            svc.rebind_architect_bot_batch(["c1"], ARCH_ID, ARCH_ID, OPERATOR)

    def test_source_target_checks_each_called_once_for_n_items(self):
        svc = _make_service()
        svc._repository.get_by_id_and_owner.return_value = _architect_bot(ARCH_ID)
        # get_by_id used for BOTH target check (once) and per-coding-bot existence; first call = target
        coding = {TARGET_ID: _architect_bot(TARGET_ID), "c1": _coding_bot("c1")}
        svc._repository.get_by_id.side_effect = lambda bid: coding[bid]
        svc._template_service.get_template.return_value = _template(ext={"architect_bot_id": "old"})
        svc._template_service.update_template.return_value = {"bot_id": "x"}
        svc.rebind_architect_bot_batch(["c1"], ARCH_ID, TARGET_ID, OPERATOR)
        # source owner check once
        assert svc._repository.get_by_id_and_owner.call_count == 1

    def test_dedup_preserves_order(self):
        svc = _make_service()
        svc._repository.get_by_id_and_owner.return_value = _architect_bot(ARCH_ID)
        svc._repository.get_by_id.return_value = _architect_bot(TARGET_ID)
        svc._rebind_coding_bot_to_architect = MagicMock(
            return_value={"changed": True, "previous_architect_bot_id": "old"}
        )
        result = svc.rebind_architect_bot_batch(["b", "a", "b", "c", "a"], ARCH_ID, TARGET_ID, OPERATOR)
        called = [c.args[0] for c in svc._rebind_coding_bot_to_architect.call_args_list]
        assert called == ["b", "a", "c"]
        assert result["total"] == 3
        assert result["succeeded"] == 3

    def test_source_not_owned_whole_batch_rejected(self):
        svc = _make_service()
        svc._repository.get_by_id_and_owner.return_value = None
        with pytest.raises(BotPermissionError):
            svc.rebind_architect_bot_batch(["c1"], ARCH_ID, TARGET_ID, OPERATOR)

    def test_target_not_found_whole_batch_rejected(self):
        svc = _make_service()
        svc._repository.get_by_id_and_owner.return_value = _architect_bot(ARCH_ID)
        svc._repository.get_by_id.return_value = None
        with pytest.raises(BotNotFoundError):
            svc.rebind_architect_bot_batch(["c1"], ARCH_ID, TARGET_ID, OPERATOR)

    def test_mixed_results_per_item(self):
        svc = _make_service()
        svc._repository.get_by_id_and_owner.return_value = _architect_bot(ARCH_ID)
        # First get_by_id call = target (arch2 exists); subsequent = coding bots.
        coding = {
            TARGET_ID: _architect_bot(TARGET_ID),
            "c1": _coding_bot("c1"),
            "c2": None,
            "c3": _coding_bot("c3", template_type="other"),
            "c4": _coding_bot("c4"),
            "c5": _coding_bot("c5"),
        }
        svc._repository.get_by_id.side_effect = lambda bid: coding[bid]
        templates = {
            "c1": _template("c1", ext={"architect_bot_id": "old"}),
            "c4": _template("c4", ext={"architect_bot_id": "old"}),
            "c5": _template("c5", ext={"architect_bot_id": "old"}),
        }
        svc._template_service.get_template.side_effect = lambda bid: templates[bid]
        updated = {
            "bot_id": "x",
            "ext": {"architect_bot_id": TARGET_ID},
            "gmt_modified": "2026-12-01T00:00:00Z",
        }

        def _update(bid, ext, template_type=None):
            if bid == "c1":
                return updated
            if bid == "c4":
                raise BotPermissionError("forbidden-c4")
            if bid == "c5":
                raise ValueError("boom-c5")
            raise AssertionError(f"unexpected update call for {bid}")

        svc._template_service.update_template.side_effect = _update
        svc._accs_registry.move.return_value = True

        result = svc.rebind_architect_bot_batch(
            ["c1", "c2", "c3", "c4", "c5"], ARCH_ID, TARGET_ID, OPERATOR
        )

        assert result["total"] == 5
        assert result["succeeded"] == 1
        assert result["failed"] == 4
        by_id = {r["bot_id"]: r for r in result["results"]}
        assert by_id["c1"] == {
            "bot_id": "c1",
            "success": True,
            "changed": True,
            "previous_architect_bot_id": "old",
            "architect_bot_id": TARGET_ID,
            "accs_synced": True,
        }
        assert by_id["c2"]["success"] is False and by_id["c2"]["error_code"] == "not_found"
        assert by_id["c3"]["success"] is False and by_id["c3"]["error_code"] == "invalid"
        assert by_id["c4"]["success"] is False and by_id["c4"]["error_code"] == "forbidden"
        assert by_id["c5"]["success"] is False and by_id["c5"]["error_code"] == "error"
        assert "template" not in by_id["c1"]
        assert "token" not in by_id["c1"]
        # source owner-scoped check happened exactly once for the whole batch
        assert svc._repository.get_by_id_and_owner.call_count == 1


# ===========================================================================
# accs v2 rebind 同步（changed=True 后 memberships:change 整组移动，best-effort）
# ===========================================================================
class TestAccsRebindSync:
    def _rebind_with_related_bots(self, svc, target_architect=None, **ext_extra):
        svc._repository.get_by_id.return_value = _coding_bot()
        ext = {"architect_bot_id": "old"}
        ext.update(ext_extra)
        svc._template_service.get_template.return_value = _template(ext=ext)
        svc._template_service.update_template.return_value = {
            "ext": ext, "gmt_modified": "2026-12-01T00:00:00Z",
        }
        return svc._rebind_coding_bot_to_architect(
            "c1", TARGET_ID, OPERATOR,
            target_architect=target_architect
            or {"bot_id": TARGET_ID, "bot_name": "T", "owner_id": OPERATOR},
        )

    def test_changed_bot_moves_with_quality_children(self):
        svc = _make_service()
        result = self._rebind_with_related_bots(
            svc,
            related_bots=[
                {"bot_id": "qc-1", "template_key": "k"},
                {"bot_id": None, "template_key": "k", "pending": True},
                {"bot_id": "qc-2", "template_key": "k", "pending": True},
            ],
        )
        assert result["accs_synced"] is True
        kwargs = svc._accs_registry.move.call_args.kwargs
        assert kwargs["from_ref"] == "agent:old"
        assert kwargs["to_ref"] == f"agent:{TARGET_ID}"
        # 应用主体不传 role；质检子随行明传 role=quality
        # pending 槽位（bot_id 为空或显式 pending）不随父移动
        assert kwargs["members"] == [
            {"principalRef": "agent:c1"},
            {"principalRef": "agent:qc-1", "role": "quality"},
        ]

    def test_move_sends_stable_key_derived_from_group_route_and_row_revision(self):
        svc = _make_service()
        self._rebind_with_related_bots(
            svc, related_bots=[{"bot_id": "qc-1", "template_key": "k"}]
        )
        kwargs = svc._accs_registry.move.call_args.kwargs
        revision = AccsBotRegistryService.revision_from_timestamp(
            "2026-12-01T00:00:00Z"
        )
        assert kwargs["revision"] == revision
        # 键覆盖「成员集 + from→to 路由」：同组换不同目标绝不撞键
        assert kwargs["idempotency_key"] == AccsBotRegistryService.build_idempotency_key(
            "move",
            AccsBotRegistryService.build_group_fact_key(
                ["c1", "qc-1"], f"old->{TARGET_ID}"
            ),
            revision,
        )

    def test_move_skipped_when_bot_deleted_after_local_commit(self):
        # 交删竞态：软删落在「读 Bot → 改模板」之间时，move 若照发会拿到比
        # 注销更大的 revision，retire 被判 STALE_CHANGE 而 Bot 关系残留。
        # 屏障 = 提交后复查存活：已删则跳过 move，注销必然胜出。
        svc = _make_service()
        svc._accs_registry.is_configured = True
        svc._repository.get_by_id.side_effect = [_coding_bot(), None]
        ext = {"architect_bot_id": "old"}
        svc._template_service.get_template.return_value = _template(ext=ext)
        svc._template_service.update_template.return_value = {
            "ext": ext, "gmt_modified": "2026-12-01T00:00:00Z",
        }
        result = svc._rebind_coding_bot_to_architect(
            "c1", TARGET_ID, OPERATOR,
            target_architect={
                "bot_id": TARGET_ID, "bot_name": "T",
                "owner_id": OPERATOR, "gmt_modified": "2026-12-01T00:00:00Z",
            },
        )
        # 本地事实优先（changed=True），accs 侧未同步显式可见
        assert result["changed"] is True
        assert result["accs_synced"] is False
        svc._accs_registry.move.assert_not_called()

    def test_rebind_without_old_architect_joins_without_from(self):
        svc = _make_service()
        svc._repository.get_by_id.return_value = _coding_bot()
        svc._template_service.get_template.return_value = _template(ext={})
        svc._template_service.update_template.return_value = {
            "ext": {}, "gmt_modified": "2026-12-01T00:00:00Z",
        }
        result = svc._rebind_coding_bot_to_architect(
            "c1", TARGET_ID, OPERATOR,
            target_architect={"bot_id": TARGET_ID, "bot_name": "T", "owner_id": OPERATOR},
        )
        kwargs = svc._accs_registry.move.call_args.kwargs
        assert kwargs["from_ref"] is None
        assert kwargs["to_ref"] == f"agent:{TARGET_ID}"
        assert result["accs_synced"] is True

    def test_target_team_missing_ensures_then_retries_same_key(self):
        svc = _make_service()
        svc._accs_registry.is_configured = True
        svc._accs_registry.move.side_effect = [
            AccsRegistryError("move", 409, '{"code":"TARGET_TEAM_MISSING"}'),
            True,
        ]
        target_architect = {
            "bot_id": TARGET_ID, "bot_name": "T",
            "owner_id": OPERATOR, "gmt_modified": "2026-12-01T00:00:00Z",
        }
        self._rebind_with_related_bots(
            svc,
            target_architect=target_architect,
            related_bots=[{"bot_id": "qc-1", "template_key": "k"}],
        )
        # 兜底建队经由共享装配口：携带目标架构 Bot 的真实 owner 引用
        # （仅 owner；口径统一在 AccsBotRegistryService.ensure_team_for_architect）
        assert svc._accs_registry.ensure_team_for_architect.call_args.args[0] == (
            target_architect
        )
        # 原键原 revision 重试一次：两次 move 入参完全一致
        first, second = svc._accs_registry.move.call_args_list
        assert first.kwargs == second.kwargs

    def test_noop_rebind_never_touches_accs(self):
        svc = _make_service()
        svc._repository.get_by_id.return_value = _coding_bot()
        svc._template_service.get_template.return_value = _template(
            ext={"architect_bot_id": ARCH_ID}
        )
        result = svc._rebind_coding_bot_to_architect(
            "c1", ARCH_ID, OPERATOR,
            target_architect={"bot_id": TARGET_ID, "bot_name": "T", "owner_id": OPERATOR},
        )
        assert result["changed"] is False
        assert result["accs_synced"] is False
        svc._accs_registry.move.assert_not_called()

    def test_accs_failure_is_reported_not_raised(self):
        svc = _make_service()
        svc._accs_registry.move.side_effect = RuntimeError("accs down")
        result = self._rebind_with_related_bots(svc)
        # 本地 changed=True 的事实优先；accs 欠帐显式可见
        assert result["changed"] is True
        assert result["accs_synced"] is False

    def test_idempotency_conflict_is_not_retried_with_a_fresh_key(self):
        svc = _make_service()
        svc._accs_registry.is_configured = True
        svc._accs_registry.move.side_effect = AccsRegistryError(
            "move", 409, '{"code":"IDEMPOTENCY_CONFLICT"}'
        )
        result = self._rebind_with_related_bots(svc)
        assert result["accs_synced"] is False
        # 严禁造新 key 绕过：只发了一次
        assert svc._accs_registry.move.call_count == 1
        svc._accs_registry.ensure_team_for_architect.assert_not_called()

    def test_unconfigured_accs_reports_not_synced(self):
        svc = _make_service()
        svc._accs_registry.is_configured = False
        result = self._rebind_with_related_bots(svc)
        assert result["changed"] is True
        assert result["accs_synced"] is False
        svc._accs_registry.move.assert_not_called()


class _OrderAwareAccs:
    """判序感知的 accs 假体：per-principal 严格递增才收，否则回 409
    STALE_CHANGE（模拟 accs 判序面）；锁存委托真实服务实现——挂载点调用
    的正是同一 ``reserve_revision`` 入口。记录最终成员归属供终态断言。"""

    def __init__(self):
        self._latch = AccsBotRegistryService(
            http_client=MagicMock(),
            config=AccsRegistryConfig(base_url="https://accs.example"),
        )
        self.is_configured = True
        self.seen: dict = {}
        self.membership: dict = {}

    def reserve_revision(self, principals, base_revision):
        return self._latch.reserve_revision(principals, base_revision)

    def _admit(self, refs, revision):
        for ref in refs:
            if revision <= self.seen.get(ref, 0):
                raise AccsRegistryError("move", 409, '{"code":"STALE_CHANGE"}')
            self.seen[ref] = revision

    def ensure_team_for_architect(self, architect, caller_cookie=""):
        return True

    def move(self, *, from_ref, to_ref, members, idempotency_key="", revision=0, caller_cookie=""):
        refs = [m["principalRef"] for m in members]
        self._admit(refs, revision)
        for ref in refs:
            self.membership[ref] = to_ref
        return True

    def retire_principal(self, *, principal_ref, idempotency_key="", revision=0, caller_cookie=""):
        self._admit([principal_ref], revision)
        self.membership[principal_ref] = None
        return True


class TestRebindFinalMembership:
    """评审要求的终态断言：不只看 key 差异/是否发出，而看 accs 最终接受什么。"""

    def _rebind(self, svc, previous, target):
        svc._repository.get_by_id.return_value = _coding_bot()
        ext = {"architect_bot_id": previous}
        svc._template_service.get_template.return_value = _template(ext=ext)
        svc._template_service.update_template.return_value = {
            "ext": ext, "gmt_modified": "2026-12-01T00:00:00Z",
        }
        return svc._rebind_coding_bot_to_architect(
            "c1", target, OPERATOR,
            target_architect={
                "bot_id": target, "bot_name": "T",
                "owner_id": OPERATOR, "gmt_modified": "2026-12-01T00:00:00Z",
            },
        )

    def test_consecutive_same_second_rebinds_converge_to_last_target(self):
        # DB 秒级时间戳：A→B、B→C 的行派生 revision 相同。不锁存时
        # 第二次 move 被 accs 判 STALE_CHANGE，终态留在 B；锁存后终态为 C。
        svc = _make_service()
        accs = _OrderAwareAccs()
        svc._accs_registry = accs
        self._rebind(svc, "old", "B")
        self._rebind(svc, "B", "C")
        assert accs.membership["agent:c1"] == "agent:C"

    def test_retire_after_same_second_move_wins_final_state(self):
        # 同秒「移动后随即软删」：注销必须拿到比 move 更大的 revision——
        # 否则被拒，已删 Bot 留在新队里。
        svc = _make_service()
        accs = _OrderAwareAccs()
        svc._accs_registry = accs
        self._rebind(svc, "old", "B")
        # 挂载真实用法：retire 先锁存再送，软删行时间与 move 同秒
        revision = accs.reserve_revision(
            ["agent:c1"],
            AccsBotRegistryService.revision_from_timestamp("2026-12-01T00:00:00Z"),
        )
        assert accs.retire_principal(
            principal_ref="agent:c1", idempotency_key="k", revision=revision,
        ) is True
        assert accs.membership["agent:c1"] is None

    def test_liveness_recheck_failure_keeps_committed_rebind_successful(self):
        # 评审③：模板改写已提交、存活复查读超时——业务结果不得变成失败，
        # 只显式标 accs 未确认（accs_synced=False）。
        svc = _make_service()
        svc._accs_registry.is_configured = True
        svc._repository.get_by_id.side_effect = [
            _coding_bot(), RuntimeError("db read timeout"),
        ]
        ext = {"architect_bot_id": "old"}
        svc._template_service.get_template.return_value = _template(ext=ext)
        svc._template_service.update_template.return_value = {
            "ext": ext, "gmt_modified": "2026-12-01T00:00:00Z",
        }
        result = svc._rebind_coding_bot_to_architect(
            "c1", TARGET_ID, OPERATOR,
            target_architect={
                "bot_id": TARGET_ID, "bot_name": "T",
                "owner_id": OPERATOR, "gmt_modified": "2026-12-01T00:00:00Z",
            },
        )
        assert result["changed"] is True
        assert result["accs_synced"] is False
        svc._accs_registry.move.assert_not_called()
