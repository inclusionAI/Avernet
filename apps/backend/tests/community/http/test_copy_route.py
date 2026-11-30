"""Handler-unit tests for POST /openapi/v1/bots/copy step1a (submit_copy, Route B).

Route B: capture source's script → serialize a manifest document → persist under
dst key → apply Passport → hand off to create_job via manifest_seam.start_job.
Passes deps by keyword. Asserts source validation, manifest persist + hand-off,
the ledger write, and the success/auth_required split. Teclaw / no-perm /
not-found / non-copyable-lifecycle refused before any side effect.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException, Request

from agentclaw.community.adapters.http.openapi_v1.bots.copy import (
    BotCopyRequest,
    copy_bot,
    retry_copy_bot,
    submit_copy,
)
from agentclaw.community.core.bot_copy.types import BotCopyStatus
from agentclaw.community.core.bot_management.bot_quota import (
    BotQuotaExceededError,
    BotQuotaScope,
    BotQuotaSnapshot,
)
from agentclaw.community.core.bot_management.services.bot_service import (
    BotNameInvalidError,
)
from agentclaw.community.core.spaces.models import SpaceType

_OWNER = "u1"
_SOURCE_BOT_ID = "src_1"


def _source_bot(**over):
    base = {
        "id": 1,
        "bot_id": _SOURCE_BOT_ID,
        "active_engine": "openclaw",
        "status": "ACTIVE",
        "owner_id": _OWNER,
        "actions": ["edit", "chat"],
        "bot_type": "personal",
        "entity_id": _OWNER,
    }
    base.update(over)
    return base


def _quota_snapshot():
    # The concrete shape ``BotQuotaExceededError`` wraps — an opaque snapshot
    # whose only requirement is that ``scope.space_ref`` formats. Personal scope
    # is the openclaw-personal copy target's natural quota scope.
    return BotQuotaSnapshot(
        scope=BotQuotaScope(
            owner_id=_OWNER,
            space_id=None,
            space_name="Personal",
            space_type=SpaceType.PERSONAL,
        ),
        ceiling=5,
        used=5,
    )


def _mocks(script_body="echo hello", source_render_screens=None):
    bot_repo = MagicMock()
    bot_copy_repo = MagicMock()
    bot_script_service = MagicMock()
    bot_script_service.get_body.return_value = script_body
    manifest_seam = MagicMock()
    passport = MagicMock()
    space_context = MagicMock()
    space_context.resolve_current.return_value = SimpleNamespace(
        numeric_id=100, kind="personal"
    )
    render_screen_service = MagicMock()
    # Default to an empty list — a screenless source omits the ``render_screen``
    # kind but still emits ``task_nav`` (both live under ``bot_config``), the
    # path the existing tests exercise. Tests that carry screens pass rows.
    render_screen_service.list_render_screens.return_value = source_render_screens or []
    bot_service = MagicMock()
    bot_service.check_create_bot_preflight.return_value = None  # over-quota → raises
    # S2 — the source's capability-set state read by ``submit_copy``. The
    # skill-set snapshot returns an empty sets tuple so
    # ``_serialize_skill_sets`` returns None (omit segment, full new baseline).
    # Tests that exercise non-empty segments pass their own mocks.
    skill_set_service = MagicMock()
    skill_set_service.read_apply_snapshot.return_value = _empty_snapshot()
    # Collaborator repo: default returns None (caller is not a collaborator).
    # owner-path tests short-circuit before this lookup; the no-edit-permission
    # test relies on the None; collaborator-copy tests override it per-case.
    collaborator_repository = MagicMock()
    collaborator_repository.get_by_bot_and_user.return_value = None
    return bot_repo, bot_copy_repo, bot_script_service, manifest_seam, passport, space_context, render_screen_service, bot_service, skill_set_service, collaborator_repository


def _empty_snapshot():
    # Minimal ``SkillSetApplySnapshot`` whose ``sets`` is empty → serializer
    # returns None (brand-new baseline, no segment written).
    from agentclaw.community.core.skill_center.skill_set_apply import (
        BotCapabilityScope,
        SkillSetApplySnapshot,
    )

    return SkillSetApplySnapshot(
        scope=BotCapabilityScope(
            bot_id=_SOURCE_BOT_ID,
            owner_id=_OWNER,
            engine_type="openclaw",
            default_engine_types=("openclaw",),
            tenant="teamclaw",
            env="dev",
        ),
        sets=(),
        skill_exclusions=frozenset(),
        mcp_exclusions=frozenset(),
        installed_skill_ids=frozenset(),
        installed_mcp_codes=frozenset(),
        platform_default_codes=frozenset(),
        skills=(),
    )


def _call(body_over, source_over, mocks=None):
    mocks = mocks or _mocks()
    (
        bot_repo,
        bot_copy_repo,
        bot_script_service,
        manifest_seam,
        passport,
        space_context,
        render_screen_service,
        bot_service,
        skill_set_service,
        collaborator_repository,
    ) = mocks
    body_kwargs = {
        "source_bot_id": _SOURCE_BOT_ID,
        "source_owner_id": source_over.get("owner_id", _OWNER) if source_over else _OWNER,
        "bot_name": "copied",
    }
    body_kwargs.update(body_over)
    resp = submit_copy(
        body=BotCopyRequest(**body_kwargs),
        owner_id=_OWNER,
        owner_name="owner",
        bot_repo=bot_repo,
        bot_copy_repo=bot_copy_repo,
        bot_script_service=bot_script_service,
        manifest_seam=manifest_seam,
        passport_plugin=passport,
        space_context=space_context,
        render_screen_service=render_screen_service,
        bot_service=bot_service,
        skill_set_service=skill_set_service,
        collaborator_repository=collaborator_repository,
    )
    return resp, mocks


def test_submit_copy_oss_noop_persists_manifest_and_hands_off():
    mocks = _mocks(script_body="echo hello")
    bot_repo, bot_copy_repo, bot_script_service, manifest_seam, passport, _, _, _, _, _ = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot()
    passport.apply_agent_passport.return_value = {"token": "tok_1"}

    resp, _ = _call({}, {}, mocks=mocks)

    assert resp.type == "success"
    assert resp.operation_id and resp.bot_id

    # source's script read + manifest doc persisted under dst key
    bot_script_service.get_body.assert_called_once_with(
        entity_id=_OWNER, bot_id=_SOURCE_BOT_ID
    )
    persist_kwargs = manifest_seam.persist.call_args.kwargs
    assert persist_kwargs["bot_id"] == resp.bot_id
    assert persist_kwargs["modifier"] == _OWNER
    assert "echo hello" in persist_kwargs["document"]
    assert persist_kwargs["document"].startswith("schema_version: 1")  # manifest YAML

    # ledger row written INITIAL
    inserted = bot_copy_repo.insert.call_args.args[0]
    assert inserted.status == BotCopyStatus.INITIAL
    assert inserted.source_bot_id == _SOURCE_BOT_ID
    assert inserted.dst_bot_id == resp.bot_id

    # create_job handed off via start_job — payload spec carries source_bot_id,
    # NO state_ref (Route B uses manifest doc, not copy state)
    start_kwargs = manifest_seam.start_job.call_args.kwargs
    assert start_kwargs["bot_id"] == resp.bot_id
    assert start_kwargs["spec"]["source_bot_id"] == _SOURCE_BOT_ID
    assert "state_ref" not in start_kwargs["spec"]


def test_submit_copy_carries_caller_excludes_into_the_manifest_entry():
    # The caller's excludes ride both the ledger (request_detail) and the
    # manifest resources entry, so the compiler and the sync read one source of
    # truth. An empty document omits them entirely — the empty branch.
    mocks = _mocks()
    bot_repo, bot_copy_repo, _bot_script_service, manifest_seam, _passport, _, _, _, _, _ = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot()

    body, _ = _call(
        {"request_detail": {"excludes": ["secrets/", "large/tmp"]}},
        {},
        mocks=mocks,
    )
    assert body.type == "success"
    document = manifest_seam.persist.call_args.kwargs["document"]
    assert "excludes:" in document
    assert "secrets/" in document
    assert "large/tmp" in document
    # The ledger row keeps the caller's intent too.
    inserted = bot_copy_repo.insert.call_args.args[0]
    assert inserted.request_detail == {"excludes": ["secrets/", "large/tmp"]}


def test_submit_copy_an_empty_excludes_list_is_omitted_from_the_manifest():
    # No excludes → the entry carries no 'excludes' key at all (the falsy branch
    # of the serializer), so the compiler never sees an empty list.
    mocks = _mocks()
    bot_repo, _bot_copy_repo, _bot_script_service, manifest_seam, _passport, _, _, _, _, _ = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot()

    _call({"request_detail": {"excludes": []}}, {}, mocks=mocks)
    document = manifest_seam.persist.call_args.kwargs["document"]
    assert "excludes" not in document


def _record(name, cdn_url):
    from agentclaw.community.core.bot_management.render_screen.models import (
        RenderScreenRecord,
    )
    from datetime import datetime

    return RenderScreenRecord(
        id=1, bot_id=_SOURCE_BOT_ID, owner_id=_OWNER, name=name, cdn_url=cdn_url,
        env="dev", creator_id=_OWNER, is_delete=0,
        gmt_create=datetime(2026, 1, 1), gmt_modified=datetime(2026, 1, 1),
    )


def test_submit_copy_serializes_source_render_screens_into_bot_config():
    # The source's render-screen set is the v1 ``bot_config.render_screen``
    # kind: each (name, cdn_url) row serialised verbatim into the manifest
    # document the compiler reads — one source of truth, the source's live rows.
    mocks = _mocks(
        source_render_screens=[_record("lib-a", "https://cdn/a.js"), _record("lib-b", "https://cdn/b.js")],
    )
    bot_repo, _bot_copy_repo, _bot_script_service, manifest_seam, _passport, _, render_screen_service, _, _, _ = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot()

    resp, _ = _call({}, {}, mocks=mocks)
    assert resp.type == "success"

    # The service was read with the source's owner + the caller as the reader.
    list_kwargs = render_screen_service.list_render_screens.call_args.kwargs
    assert list_kwargs["bot_id"] == _SOURCE_BOT_ID
    document = manifest_seam.persist.call_args.kwargs["document"]
    assert "bot_config:" in document
    assert "render_screen:" in document
    # task_nav is always-emit alongside render_screen (both bot_config kinds).
    assert "task_nav:" in document
    assert "lib-a" in document
    assert "https://cdn/a.js" in document
    assert "lib-b" in document


def test_submit_copy_a_screenless_source_emits_task_nav_but_omits_render_screen():
    # No render screens → the ``render_screen`` kind is omitted (untouched, not
    # overwrite-to-empty); the ``task_nav`` kind is still emitted, because every
    # copy converges the destination's workflow-permission grants from the
    # source (always-emit — clawweb clone handles a grant-less source itself).
    mocks = _mocks(source_render_screens=[])
    bot_repo, _bot_copy_repo, _bot_script_service, manifest_seam, _passport, _, _, _, _, _ = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot()

    _call({}, {}, mocks=mocks)
    document = manifest_seam.persist.call_args.kwargs["document"]
    assert "bot_config:" in document
    assert "task_nav:" in document
    assert "render_screen:" not in document


def test_submit_copy_always_emits_task_nav_referencing_the_source_bot():
    # ``bot_config.task_nav`` is always-emit: one ``type: "bot"`` row referencing
    # the copy's source bot, so the destination's workflow-permission grants
    # converge from the source regardless of what else the source carries.
    mocks = _mocks(source_render_screens=[])
    bot_repo, _bot_copy_repo, _bot_script_service, manifest_seam, _passport, _, _, _, _, _ = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot()

    _call({}, {}, mocks=mocks)
    document = manifest_seam.persist.call_args.kwargs["document"]
    assert "task_nav:" in document
    assert "type: bot" in document
    assert _SOURCE_BOT_ID in document
    assert _OWNER in document


def test_submit_copy_internal_pending_returns_auth_required_with_iframe():
    mocks = _mocks()
    bot_repo, _, _, _, passport, _, _, _, _, _ = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot()
    passport.apply_agent_passport.return_value = {"iframe_url": "https://auth/iframe", "redirect_url": ""}

    resp, _ = _call({}, {}, mocks=mocks)
    assert resp.type == "auth_required"
    assert resp.iframe_url == "https://auth/iframe"
    assert resp.operation_id and resp.bot_id


def test_submit_copy_accepts_teclaw_source():
    """Teclaw bots are now accepted for copy (``_COPYABLE_ENGINES`` includes
    ``"teclaw"``). The script is skipped for teclaw (``engine_type`` flows into
    ``_build_manifest_document``), but the copy flow proceeds — the
    ``BotFileSyncRegistry``'s ``TeclawBotFileSyncPort`` handles workspace sync."""
    mocks = _mocks()
    bot_repo, bot_copy_repo, bot_script_service, manifest_seam, passport, _, _, _, _, _ = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot(active_engine="teclaw")

    resp, _ = _call({}, {}, mocks=mocks)
    assert resp.type == "success"
    # get_body is NOT called for teclaw — the serializer skips script
    bot_script_service.get_body.assert_not_called()


def test_submit_copy_rejects_over_quota_before_passport_or_manifest_side_effects():
    # The quota / name / reserved-engine pre-flight runs before Passport auth,
    # manifest serialization or the ledger write — the same window ordinary
    # creation narrows. An over-quota copy must propagate the platform error
    # without minting an AgentPassport identity or leaving a ledger row the FE
    # detail poll would chase into a 60s timeout.
    mocks = _mocks()
    bot_repo, bot_copy_repo, _bot_script_service, manifest_seam, passport, _, _, bot_service, _, _ = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot()
    bot_service.check_create_bot_preflight.side_effect = BotQuotaExceededError(
        _quota_snapshot()
    )

    with pytest.raises(BotQuotaExceededError):
        _call({}, {}, mocks=mocks)
    bot_copy_repo.insert.assert_not_called()
    manifest_seam.persist.assert_not_called()
    manifest_seam.start_job.assert_not_called()
    passport.apply_agent_passport.assert_not_called()
    bot_script_service = mocks[2]
    bot_script_service.get_body.assert_not_called()


def test_submit_copy_rejects_invalid_bot_name_before_passport_or_manifest_side_effects():
    # The dst name is validated up front — ``validate_bot_name``, the same call
    # plain create runs ahead of Passport (``create_authorization``). Copy
    # otherwise reaches the manifest async flow whose ``submit_copy`` had no name
    # check: an invalid name was accepted, persisted the manifest and applied
    # AgentPassport, then the async ``create_bot`` task failed its
    # ``validate_bot_name`` deep inside, retried to the deadline, ended
    # TIMED_OUT, and the dst ``ac_bots`` row was never written (FE detail poll
    # 404ed forever — pre-prod 20261126_6nn8w1xw / ko1k9i2y / ibrhyqz9).
    mocks = _mocks()
    bot_repo, bot_copy_repo, _bot_script_service, manifest_seam, passport, _, _, bot_service, _, _ = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot()

    with pytest.raises(BotNameInvalidError):
        _call({"bot_name": "copied v1.2"}, {}, mocks=mocks)  # '.' is rejected

    # No side effect: no manifest, no Passport identity, no ledger row, and the
    # platform pre-flight (quota/dup-name) never runs for a name already invalid.
    bot_copy_repo.insert.assert_not_called()
    manifest_seam.persist.assert_not_called()
    manifest_seam.start_job.assert_not_called()
    passport.apply_agent_passport.assert_not_called()
    bot_service.check_create_bot_preflight.assert_not_called()


def test_submit_copy_personal_source_resolves_caller_personal_space():
    # Same-space rule, personal case: a source with no recorded space_id (the
    # legacy personal-bot shape, ``ac_bots.space_id IS NULL``) resolves through
    # ``resolve_current(header_space_id=None)`` to the caller's own personal
    # space — so the dst quota preflight and creation spec run in the personal
    # (entity_type=staff) scope, exactly as the pre-feature behaviour.
    mocks = _mocks()
    (bot_repo, _bot_copy_repo, _bot_script_service, _manifest_seam, _passport,
     space_context, _, bot_service, _, _) = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot()  # no space_id key
    _call({}, {}, mocks=mocks)
    assert space_context.resolve_current.call_args.kwargs["header_space_id"] is None
    # _mocks stubs numeric_id=100 → flows into the preflight as the personal id.
    assert bot_service.check_create_bot_preflight.call_args.kwargs["space_id"] == 100


def test_submit_copy_team_source_inherits_same_team_space_for_team_quota():
    # Same-space rule, team case: a source in a team space (recorded numeric
    # ``space_id``) routes that id through ``resolve_current`` verbatim, so the
    # dst lands in the SAME team space and the quota preflight evaluates the team
    # (entity_type=space) ceiling — never the caller's personal ceiling. The
    # membership gate is ``resolve_current``'s own ``_require_member_space``
    # (tested separately); here we assert the team id is what flows into the
    # preflight and the durable creation spec the compiler reads.
    mocks = _mocks()
    (bot_repo, _bot_copy_repo, _bot_script_service, manifest_seam, _passport,
     space_context, _, bot_service, _, _) = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot(space_id="200")
    space_context.resolve_current.return_value = SimpleNamespace(
        numeric_id=200, kind="team"
    )
    resp, _ = _call({}, {}, mocks=mocks)
    assert resp.type == "success"
    assert space_context.resolve_current.call_args.kwargs["header_space_id"] == "200"
    # preflight sees the team space, not the caller's personal default
    assert bot_service.check_create_bot_preflight.call_args.kwargs["space_id"] == 200
    # the durable spec carries the team space_id + space_kind, so create_job's
    # downstream create_bot → guard_add re-evaluates quota in team scope rather
    # than silently re-routing to the owner's personal space.
    spec = manifest_seam.start_job.call_args.kwargs["spec"]
    assert spec["space_id"] == 200
    assert spec["space_kind"] == "team"


def test_submit_copy_stringifies_int_space_id_before_resolve_current():
    # Regression: ``ac_bots.space_id`` is a BigInt column, so the source row
    # carries an int (or NULL), not the str ``resolve_current`` expects — its
    # first line is ``header_space_id.strip()``, which AttributeErrors on an int.
    # submit_copy must stringify on the way in (same as retry_copy), else a team
    # source crashes before the membership/quota check runs. The mock here only
    # captures the argument; the assertion pins the int→str contract.
    mocks = _mocks()
    bot_repo, _bcr, _script, _ms, _pp, space_context, _rs, _bs, _ss, _cr = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot(space_id=200)  # int, like the DB
    _call({}, {}, mocks=mocks)
    passed = space_context.resolve_current.call_args.kwargs["header_space_id"]
    assert passed == "200"          # str, not the raw int 200
    assert isinstance(passed, str)  # pins the contract vs resolve_current's .strip()


def test_submit_copy_threads_owner_name_as_nick_name_into_creation_spec():
    # The dst's ``ac_bots.owner_name`` is written by create_bot from the worker's
    # nick_name (create_flow.py:735 ``spec.get("nick_name", user_id)``). submit_copy
    # must carry the verified display name (OwnerNameDep) into the durable spec as
    # ``nick_name`` -- like submit_manifest_creation:513 -- else the dst row is
    # stamped with the 工号 fallback instead of the real name, diverging from every
    # ordinary-create bot.
    mocks = _mocks()
    (bot_repo, _bot_copy_repo, _bot_script_service, manifest_seam, _passport,
     _space_context, _, _bot_service, _, _) = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot()
    passport = _passport
    passport.apply_agent_passport.return_value = {"token": "tok"}
    _call({}, {}, mocks=mocks)
    spec = manifest_seam.start_job.call_args.kwargs["spec"]
    assert spec["nick_name"] == "owner"   # the owner_name _call passes through


def test_submit_copy_non_member_of_team_source_propagates_space_denial():
    # Same-space rule, cross-space refusal: a team source whose space the caller
    # is not a member of is rejected by ``resolve_current``'s
    # ``_require_member_space`` (the same gate POST /openapi/v1/bots applies to a
    # team ``body.space_id``). submit_copy must propagate that denial — it does
    # NOT fall back to the caller's personal space for a team source, because
    # that would silently turn a cross-team copy into a personal copy and bypass
    # the same-space contract.
    from agentclaw.community.core.bot_inventory.errors import BotInventoryPermissionError
    mocks = _mocks()
    bot_repo, _bcr, _script, _ms, _pp, space_context, _rs, _bs, _ss, _cr = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot(space_id="200")
    space_context.resolve_current.side_effect = BotInventoryPermissionError(
        "business space is not available"
    )
    with pytest.raises(BotInventoryPermissionError):
        _call({}, {}, mocks=mocks)


def test_submit_copy_rejects_source_not_found():
    mocks = _mocks()
    bot_repo, bot_copy_repo, manifest_seam, _, _, _, _, _, _, _ = mocks
    bot_repo.get_by_id_and_owner.return_value = None
    with pytest.raises(HTTPException) as exc_info:
        _call({}, {}, mocks=mocks)
    assert exc_info.value.status_code == 409
    bot_copy_repo.insert.assert_not_called()
    manifest_seam.persist.assert_not_called()


def test_submit_copy_rejects_non_copyable_lifecycle():
    mocks = _mocks()
    bot_repo, bot_copy_repo, manifest_seam, _, _, _, _, _, _, _ = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot(status="FAILED")
    with pytest.raises(HTTPException) as exc_info:
        _call({}, {}, mocks=mocks)
    assert exc_info.value.status_code == 409
    bot_copy_repo.insert.assert_not_called()


def test_submit_copy_rejects_no_edit_permission_non_owner():
    mocks = _mocks()
    bot_repo, bot_copy_repo, manifest_seam, _, _, _, _, _, _, _ = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot(owner_id="other_owner", actions=["view"])
    with pytest.raises(HTTPException) as exc_info:
        _call({}, {}, mocks=mocks)
    assert exc_info.value.status_code == 403
    bot_copy_repo.insert.assert_not_called()


def test_submit_copy_locates_source_by_owner_for_shared_bot_id():
    # Regression:共享 bot_id(如 `default`,每用户一行)下,裸 get_by_id 的 .first()
    # 回取环境内任一 live 行 → owner_id 错配 → 误 403。submit_copy 现按
    # bot_id + source_owner_id 精确定位调用者自己的源行,owner==调用者 → 成功复制。
    mocks = _mocks()
    bot_repo, _bot_copy_repo, _bot_script_service, manifest_seam, _passport, _, _, _, _, _ = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot()  # owner_id == _OWNER == 调用者
    resp, _ = _call({}, {}, mocks=mocks)
    assert resp.type == "success"
    # 关键:源定位用的是 (bot_id, source_owner_id) 复合键,不是裸 bot_id。
    assert bot_repo.get_by_id_and_owner.call_args.args == (_SOURCE_BOT_ID, _OWNER)
    bot_repo.get_by_id.assert_not_called()


def test_submit_copy_collaborator_copy_hits_real_owners_source_row():
    # 非 owner 的协作者复制:source_owner_id 是源的**真实 owner**(非调用者),
    # get_by_id_and_owner 按 (bot_id, 真实 owner) 命中源行;权限校验 source.owner_id
    # != 调用者,但调用者在源 bot 的 ac_bot_collaborator 有行(任意 role)→ 放行复制
    # (恢复协作者复制能力,旧的 actions 判据因 ac_bots 无 actions 列恒空,挡死了协作者)。
    mocks = _mocks()
    bot_repo, _bot_copy_repo, _bot_script_service, manifest_seam, _passport, _, _, _, _, _ = mocks
    collaborator_repo = mocks[-1]
    real_owner = "source_owner_user"
    bot_repo.get_by_id_and_owner.return_value = _source_bot(
        owner_id=real_owner, actions=["edit", "chat"]
    )
    # 调用者是源 bot 的协作者(任意 role)→ get_by_bot_and_user 返回真值行。
    collaborator_repo.get_by_bot_and_user.return_value = object()
    # source_over 携带源真实 owner → _call 用它作 source_owner_id
    resp, _ = _call({}, {"owner_id": real_owner}, mocks=mocks)
    assert resp.type == "success"
    assert bot_repo.get_by_id_and_owner.call_args.args == (_SOURCE_BOT_ID, real_owner)
    # 权限走到了协作判定:用 source 的 ac_bots.id 查调用者协作行。
    assert collaborator_repo.get_by_bot_and_user.call_args.args[0] == 1
    assert collaborator_repo.get_by_bot_and_user.call_args.args[1] == _OWNER


def test_submit_copy_passport_no_token_no_url_is_500_after_persist():
    # Passport returning nothing usable is an internal error; the manifest doc +
    # ledger row were already written (compensation is the retry path's job),
    # but no create_job hand-off happens.
    mocks = _mocks()
    bot_repo, _, _, manifest_seam, passport, _, _, _, _, _ = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot()
    passport.apply_agent_passport.return_value = {}
    with pytest.raises(HTTPException) as exc_info:
        _call({}, {}, mocks=mocks)
    assert exc_info.value.status_code == 500
    manifest_seam.start_job.assert_not_called()


def _request():
    # A minimal ASGI request scope is enough for `envelope(result, request)`,
    # which reads only request_id and the app's envelope helper.
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/openapi/v1/bots/copy",
            "headers": [],
            "query_string": b"",
            "client": ("127.0.0.1", 8000),
        }
    )


def test_copy_bot_handler_returns_envelope_with_result():
    # Handler-level (not submit_copy-level): covers the `del caller` + the
    # `return envelope(result, request)` path the ASGI adapter answers with.
    mocks = _mocks()
    bot_repo, bot_copy_repo, _, manifest_seam, passport, space_context, render_screen_service, _, _, _ = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot()
    passport.apply_agent_passport.return_value = {"token": "tok_1"}

    result = asyncio.run(
        copy_bot(
            body=BotCopyRequest(
                source_bot_id=_SOURCE_BOT_ID, source_owner_id=_OWNER, bot_name="copied"
            ),
            request=_request(),
            owner_id=_OWNER,
            owner_name="owner",
            caller=MagicMock(),
            bot_repo=bot_repo,
            bot_copy_repo=bot_copy_repo,
            bot_script_service=mocks[2],
            manifest_seam=manifest_seam,
            passport_plugin=passport,
            space_context=space_context,
            render_screen_service=render_screen_service,
            bot_service=mocks[-3],
            skill_set_service=mocks[-2],
            collaborator_repository=mocks[-1],
        )
    )
    # envelope(result, request) → a populated Envelope carrying the submit_copy result.
    assert result.data is not None
    assert result.data.type == "success"
    assert result.code == 200000


def test_retry_copy_bot_handler_returns_envelope_with_result():
    # Handler-level: covers retry_copy_bot's `del caller` + `return envelope(...)`.
    mocks = _mocks()
    bot_repo, bot_copy_repo, _, manifest_seam, _, space_context, _, _, _, _ = mocks
    bot_repo.get_by_id_and_owner.return_value = _source_bot(status="ACTIVE")
    bot_copy_repo.get_by_dst_bot_id.return_value = MagicMock(
        operation_id="op_1",
        source_bot_id=_SOURCE_BOT_ID,
        dst_owner_id=_OWNER,
        operator_id=_OWNER,
        env="dev",
    )
    bot_copy_repo.cas_retry.return_value = True
    apply_repo = MagicMock()
    apply_repo.recent.return_value = []

    result = asyncio.run(
        retry_copy_bot(
            bot_id="dst_1",
            request=_request(),
            owner_id=_OWNER,
            caller=MagicMock(),
            bot_copy_repo=bot_copy_repo,
            apply_repo=apply_repo,
            bot_repo=bot_repo,
            manifest_seam=manifest_seam,
            space_context=space_context,
        )
    )
    assert result.data is not None
    assert result.data.operation_id == "op_1"
    assert result.code == 200000

