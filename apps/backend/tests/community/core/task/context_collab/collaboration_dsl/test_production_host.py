"""Native Host journeys; transport mocks are not live-provider evidence."""

import asyncio
import pytest
from agentclaw.community.core.errors import Forbidden
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from agentclaw.community.core.task.context_collab.collaboration import CandidateScope
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.worker import (
    CollaborationWorker,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.configuration import (
    HostSettings,
)
from .fixtures import options, TEST_BINDING, inline
from .host_fixtures import production as production, upload, report
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.service import (
    ProductionCollaborationHost,
)


async def create(h, selection):
    profile = await h.facade.create_product_profile(
        "production", "", collaboration=selection
    )
    collet = await h.facade.create_product_collet(
        profile.id, "成语接龙", candidate_scope_binding=TEST_BINDING
    )
    await h.dsl.worker.drive(collet.id, h.actor)
    return collet


def active(h, collet):
    state = h.storage.read(collet.id, h.actor)
    return next(d for d in state.dispatches.values() if d["status"] == "RUNNING")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["relay_central", "relay_distributed", "open_discuss"])
async def test_three_system_modes_complete_with_native_host_sql_and_http(
    production, mode
):
    h = production
    params = (
        {"max_rollout_num": 1}
        if mode != "open_discuss"
        else {"discussion_mode": "single", "min_participants": 1, "max_participants": 1}
    )
    collet = await create(h, options(mode, params))
    d = active(h, collet)
    bot = next(iter(d["members"]))
    artifact = await upload(h, collet, d, bot)
    if mode == "relay_distributed":
        assert d["payload"]["relay_grant"]
        assert (
            await report(
                h,
                collet,
                d,
                bot,
                "propose_finish",
                {"evidence_refs": [artifact["artifact_id"]]},
                "finish",
            )
        )["accepted"]
    assert (await report(h, collet, d, bot, "report_final", {"artifacts": [artifact]}))[
        "accepted"
    ]
    h.dsl.worker = CollaborationWorker(
        h.storage, h.host, candidate_scopes=h.dsl.candidate_scopes
    )
    await h.dsl.worker.drive(collet.id, h.actor)
    assert h.storage.read(collet.id, h.actor).collet["status"] == "SUCCEEDED"
    assert h.mappings.verify_mappings.await_count > 0
    assert not h.discovery.search_by_keyword.called
    assert any(
        "task-commands" in s["metadata"]["product_capability"] for s in h.providers.sent
    )
    assert not any(
        "dsl-review" in s["metadata"]["product_capability"] for s in h.providers.sent
    )
    if mode == "relay_central":
        assert (
            sum(
                "dsl-plan" in s["metadata"]["product_capability"]
                for s in h.providers.sent
            )
            == 2
        )


def test_relay_bridge_instruction_exposes_chain_progress_and_final_stop():
    def handoff(grant):
        return {
            "trace": {"collet_id": 1},
            "task_id": "task-current",
            "attempt_id": "attempt-current",
            "relay_grant": grant,
        }

    first = ProductionCollaborationHost.bridge_instruction(
        handoff(
            {
                "allowed_selection": ["single", "open"],
                "relay_stage": 1,
                "max_relay_stages": 8,
            }
        ),
        "overall",
    )
    assert "本棒是第 1/8 棒" in first
    assert "不得提交 propose_next" not in first
    assert "http://" not in first
    assert "/commands" not in first
    assert "/artifacts" not in first
    assert "bot_id" not in first

    final = ProductionCollaborationHost.bridge_instruction(
        handoff(
            {
                "allowed_selection": ["single", "open"],
                "relay_stage": 8,
                "max_relay_stages": 8,
            }
        ),
        "overall",
    )
    assert "本棒是第 8/8 棒" in final
    assert "不得提交 propose_next" in final

    historical = ProductionCollaborationHost.bridge_instruction(
        handoff({"allowed_selection": ["single", "open"]}),
        "overall",
    )
    assert "本棒是第" not in historical


@pytest.mark.asyncio
async def test_query_receives_persisted_stage_evidence(production):
    h = production
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    d = active(h, collet)
    artifact = await upload(h, collet, d, "bot-a")
    await report(h, collet, d, "bot-a", "report_final", {"artifacts": [artifact]})

    rollout = (await h.facade.query_collet_rollout(collet.id, False))[0]
    stage = rollout.stages[0]

    assert stage.input == "成语接龙\n候选 1/1：独立探索并保留本候选证据。"
    assert [acceptance.passed for acceptance in stage.acceptances] == [True]
    assert [(a.name, a.content.text) for a in stage.artifacts] == [
        ("result.md", "一心一意 → 意气风发")
    ]


@pytest.mark.asyncio
async def test_actual_shared_group_and_attributed_member_evidence(production):
    h = production
    collet = await create(
        h,
        options(
            "open_discuss",
            {
                "discussion_mode": "group",
                "min_participants": 2,
                "max_participants": 2,
                "completion": "all",
            },
        ),
    )
    d = active(h, collet)
    bots = d["payload"]["execution_context"]["roster"]
    assert {m["route"]["session_id"] for m in d["members"].values()} == {
        "shared-session"
    }
    assert len(h.providers.group_chats) == 2
    assert all(c["message"].count("@") == 1 for c in h.providers.group_chats)
    artifacts = [await upload(h, collet, d, bot) for bot in bots]
    with pytest.raises(Invalid, match="insufficient"):
        await report(
            h, collet, d, bots[0], "report_final", {"artifacts": artifacts[:1]}
        )
    with pytest.raises(Forbidden):
        await report(
            h,
            collet,
            d,
            bots[1],
            "report_final",
            {"artifacts": artifacts},
            "wrong-coordinator",
        )
    await report(h, collet, d, bots[0], "report_final", {"artifacts": artifacts})
    await h.dsl.worker.drive(collet.id, h.actor)
    assert h.storage.read(collet.id, h.actor).collet["status"] == "SUCCEEDED"


@pytest.mark.asyncio
async def test_artifact_forgery_conflict_and_recorded_evidence(production):
    h = production
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    d = active(h, collet)
    with pytest.raises(Forbidden):
        await upload(h, collet, d, "bot-b")
    artifact = await upload(h, collet, d, "bot-a")
    assert await upload(h, collet, d, "bot-a") == artifact
    with pytest.raises(Conflict):
        await upload(h, collet, d, "bot-a", content="different")
    with pytest.raises(Invalid):
        await report(
            h,
            collet,
            d,
            "bot-a",
            "report_final",
            {"artifacts": [{"artifact_id": "invented"}]},
        )
    accepted = await report(
        h, collet, d, "bot-a", "report_final", {"artifacts": [artifact]}
    )
    assert accepted["accepted"] is True
    assert h.storage.read(collet.id, h.actor).tasks[d["task_id"]]["status"] != "RUNNING"


@pytest.mark.asyncio
async def test_command_receipt_replay_skips_new_provider_calls(production):
    h = production
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    d = active(h, collet)
    artifact = await upload(h, collet, d, "bot-a")
    first = await report(
        h, collet, d, "bot-a", "report_final", {"artifacts": [artifact]}
    )
    count = len(h.providers.sent)
    assert (
        await report(h, collet, d, "bot-a", "report_final", {"artifacts": [artifact]})
        == first
    )
    assert len(h.providers.sent) == count
    with pytest.raises(Conflict):
        await report(h, collet, d, "bot-a", "report_final", {"artifacts": []})


def test_removed_reviewer_pool_is_rejected(production):
    h = production
    with pytest.raises(Invalid, match="requires planner_bots, group_sender_bot"):
        HostSettings.parse({**h.host_settings, "reviewer_bots": ["reviewer"]})


def test_readiness_and_exact_skill_version_fail_closed(production):
    h = production
    args = (("dispatch", "schedule", "task_commands"), [], [], h.actor)
    h.host.readiness.running = False
    with pytest.raises(Invalid, match="scheduler"):
        h.host.require(*args, candidate_scope=CandidateScope("allowlist", ("bot-a",)))
    h.host.readiness.running = True
    # Internal task ingress does not depend on a Gateway signing key.
    h.host.require(*args, candidate_scope=CandidateScope("allowlist", ("bot-a",)))
    with pytest.raises(Invalid, match="exact"):
        h.candidates.check_skills(
            "bot-a",
            [
                {
                    "skill_name": "custom-report-final",
                    "skill_ref": "center://test/report_final",
                    "skill_version": "99",
                }
            ],
        )


@pytest.mark.asyncio
async def test_revoked_scope_never_falls_back_to_public(production):
    h = production
    profile = await h.facade.create_product_profile(
        "revoked", "", collaboration=inline('single(candidates=["bot-a"])')
    )
    collet = await h.facade.create_product_collet(
        profile.id, "task", candidate_scope_binding=TEST_BINDING
    )
    h.candidate_hook.scope = CandidateScope("allowlist", ())
    with pytest.raises(Invalid):
        await h.dsl.worker.drive(collet.id, h.actor)
    assert not h.providers.sent and not h.discovery.search_by_keyword.called


@pytest.mark.asyncio
async def test_unknown_planner_reconciles_original_run_without_resending(production):
    h = production
    profile = await h.facade.create_product_profile(
        "planner", "", collaboration=options(params={"max_rollout_num": 1})
    )
    collet = await h.facade.create_product_collet(
        profile.id, "task", candidate_scope_binding=TEST_BINDING
    )
    h.providers.pending = True
    task = asyncio.create_task(h.dsl.worker.drive(collet.id, h.actor))
    for _ in range(200):
        await asyncio.sleep(0.01)
        if h.providers.runs:
            break
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    for run in h.providers.runs.values():
        run["status"] = "COMPLETED"
    h.providers.pending = False
    h.dsl.worker = CollaborationWorker(
        h.storage, h.host, candidate_scopes=h.dsl.candidate_scopes
    )
    await h.dsl.worker.drive(collet.id, h.actor)
    assert active(h, collet)
    assert (
        sum("dsl-plan" in s["metadata"]["product_capability"] for s in h.providers.sent)
        == 1
    )


@pytest.mark.asyncio
async def test_group_single_member_and_quorum_keep_real_session(production):
    h = production
    collet = await create(
        h,
        options(
            "open_discuss",
            {
                "discussion_mode": "group",
                "min_participants": 1,
                "max_participants": 1,
                "completion": "quorum",
                "quorum": 1,
            },
        ),
    )
    d = active(h, collet)
    bot = d["payload"]["execution_context"]["roster"][0]
    artifact = await upload(h, collet, d, bot)
    await report(h, collet, d, bot, "report_final", {"artifacts": [artifact]})
    await h.dsl.worker.drive(collet.id, h.actor)
    assert h.storage.read(collet.id, h.actor).collet["status"] == "SUCCEEDED"
    assert h.providers.groups["g1"]["driver_bot"] == h.candidates.bcs_identity(bot)
    sender = h.candidates.bcs_identity("sender")
    assert (
        next(
            p
            for p in h.providers.groups["g1"]["participants"]
            if p["bot_uuid"] == sender
        )["role"]
        == "observer"
    )


@pytest.mark.asyncio
async def test_managed_group_cancel_requires_original_terminal_delivery(production):
    h = production
    import httpx
    import json
    from agentclaw.community.core.task.task_runner.client.bcs_http_adapter import (
        BcsHttpAdapter,
    )

    state = {"status": "running", "cancels": []}

    def transport(request):
        path = request.url.path
        if path.endswith("/chat"):
            body = json.loads(request.content)
            state["target"] = body["message"].split()[0][1:]
            return httpx.Response(
                200,
                json={
                    "session_id": "shared-session",
                    "queue_admission": {
                        "message_id": "original-message",
                        "deliveries": [
                            {
                                "target_bot_id": state["target"],
                                "kind": "send",
                                "status": "running",
                                "delivery_id": "original-delivery",
                            }
                        ],
                    },
                },
            )
        if path.endswith("/cancel"):
            state["cancels"].append((path, json.loads(request.content)))
            return httpx.Response(200, json=[{"delivery": {"status": "cancelling"}}])
        if path.endswith("/query"):
            return httpx.Response(
                200,
                json=[
                    {
                        "message_id": "original-message",
                        "delivery_id": "original-delivery",
                        "kind": "send",
                        "target_bot_id": state["target"],
                        "status": state["status"],
                    }
                ],
            )
        return h.providers.bcs(request)

    from types import SimpleNamespace

    client = httpx.AsyncClient(
        base_url="https://bcs.example", transport=httpx.MockTransport(transport)
    )
    h.host.groups.bcs = BcsHttpAdapter(
        SimpleNamespace(base_url="https://bcs.example", token="test", secret="test"),
        http_client=client,
    )
    collet = await create(
        h,
        options(
            "open_discuss",
            {"discussion_mode": "group", "min_participants": 1, "max_participants": 1},
        ),
    )
    d = active(h, collet)
    route = next(iter(d["members"].values()))["route"]
    key = "a" * 32
    result = await h.host.execute(
        "cancel", key, {"collet_id": collet.id, "route": route}, h.actor
    )
    assert result == {"confirmed": False}
    state["status"] = "cancelled"
    result = await h.host.execute(
        "reconcile",
        key,
        {"collet_id": collet.id, "kind": "cancel", "route": route},
        h.actor,
    )
    assert result["confirmed"] is True
    assert len(state["cancels"]) == 1
    assert state["cancels"][0][1] == {"session_id": "shared-session"}
    await client.aclose()


@pytest.mark.asyncio
async def test_presend_skill_unavailability_releases_claim_and_resumes(production):
    from types import SimpleNamespace
    from agentclaw.community.core.task.context_collab.collaboration import (
        CollaborationHostNotReady,
    )

    h = production
    profile = await h.facade.create_product_profile(
        "install-later",
        "",
        collaboration=options("relay_central", {"max_rollout_num": 1}),
    )
    collet = await h.facade.create_product_collet(
        profile.id, "task", candidate_scope_binding=TEST_BINDING
    )
    snapshot = h.reader.active_capabilities.return_value
    h.reader.active_capabilities.return_value = SimpleNamespace(skills=())
    with pytest.raises(CollaborationHostNotReady):
        await h.dsl.worker.drive(collet.id, h.actor)
    state = h.storage.read(collet.id, h.actor)
    op = next(i["op"] for i in state.invocations.values() if i.get("op"))
    original = op["id"]
    assert op["status"] == "RESERVED" and not h.providers.sent
    h.reader.active_capabilities.return_value = snapshot
    await h.dsl.worker.drive(collet.id, h.actor)
    assert active(h, collet)
    assert any(s["message_id"] == original for s in h.providers.sent)


@pytest.mark.asyncio
async def test_group_coordinator_can_read_same_attempt_member_artifacts(production):
    h = production
    collet = await create(
        h,
        options(
            "open_discuss",
            {"discussion_mode": "group", "min_participants": 2, "max_participants": 2},
        ),
    )
    d = active(h, collet)
    bots = d["payload"]["execution_context"]["roster"]
    artifacts = [await upload(h, collet, d, bot) for bot in bots]
    result = await report(
        h, collet, d, bots[0], "read_dependencies", {}, "read-member-artifacts"
    )
    assert {a["artifact_id"] for a in result["member_artifacts"]} == {
        a["artifact_id"] for a in artifacts
    }
    assert {a["creator_bot"] for a in result["member_artifacts"]} == set(bots)
    assert all(a["content"] for a in result["member_artifacts"])


@pytest.mark.asyncio
async def test_original_direct_dispatch_route_recovers_without_second_send(production):
    h = production
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    d = active(h, collet)
    key = d["members"]["bot-a"]["operation_id"]

    # Simulate process death after the provider returned/SQL Host receipt committed
    # but before the engine committed its RUNNING transition.
    def unknown(state):
        dispatch = state.dispatches[d["dispatch_id"]]
        dispatch["members"]["bot-a"]["status"] = "UNKNOWN"
        dispatch["members"]["bot-a"]["route"] = None
        dispatch["status"] = "DELIVERY_UNKNOWN"

    h.storage.mutate(collet.id, h.actor, "dispatch", unknown)
    count = len(h.providers.sent)
    await h.dsl.worker.drive(collet.id, h.actor)
    restored = active(h, collet)
    assert restored["members"]["bot-a"]["route"]["run_id"] == key
    assert len(h.providers.sent) == count


@pytest.mark.asyncio
async def test_completed_select_receipt_replays_without_new_discovery(production):
    h = production
    profile = await h.facade.create_product_profile(
        "receipt", "", collaboration=inline('single(candidates=["bot-a"])')
    )
    collet = await h.facade.create_product_collet(
        profile.id, "task", candidate_scope_binding=TEST_BINDING
    )
    payload = {
        "collet_id": collet.id,
        "objective": "task",
        "candidate_scope": {"kind": "allowlist", "bot_ids": ["bot-a", "bot-b"]},
        "handoff_skills": [],
    }
    key = "f" * 32
    first = await h.host.execute("select", key, payload, h.actor)
    h.reader.active_capabilities.side_effect = AssertionError(
        "replay must not query mutable state"
    )
    assert await h.host.execute("select", key, payload, h.actor) == first
    assert not h.discovery.search_by_keyword.called


def test_public_discovery_keeps_strict_filters_and_rejects_private_offline(production):
    h = production
    h.discovery.search_by_keyword.return_value = {
        "items": [
            {
                "bot_uuid": "bot-a",
                "visibility": "public",
                "user_visibility": "public",
                "is_online": True,
            },
            {
                "bot_uuid": "bot-b",
                "visibility": "private",
                "user_visibility": "public",
                "is_online": True,
            },
            {
                "bot_uuid": "bot-c",
                "visibility": "public",
                "user_visibility": "public",
                "is_online": False,
            },
        ]
    }
    assert h.candidates.pool(CandidateScope("public"), "task") == ["bot-a"]
    args = h.discovery.search_by_keyword.call_args.kwargs
    assert args["catalog_filters"].visibility == ("public",)
    assert (
        "runtime_state" not in args
    )  # This option would replace explicit catalog filters.


def test_missing_host_schema_fails_before_any_provider_mutation(production):
    from agentclaw.community.core.task.repository.models import TaskArtifactModel

    h = production
    TaskArtifactModel.__table__.drop(h.engine)
    with pytest.raises(Invalid, match="schema"):
        h.host.require(
            ("schedule",),
            [],
            [],
            h.actor,
            candidate_scope=CandidateScope("allowlist", ("bot-a",)),
        )
    assert not h.providers.sent


@pytest.mark.asyncio
async def test_group_handoff_remains_exact_despite_mentions(production):
    import base64
    import json

    h = production
    collet = await create(
        h,
        options(
            "open_discuss",
            {"discussion_mode": "group", "min_participants": 1, "max_participants": 1},
        ),
    )
    dispatch = active(h, collet)
    instruction = h.providers.group_chats[0]["message"]
    encoded = next(
        line.partition("=")[2]
        for line in instruction.splitlines()
        if line.startswith("TASK_HANDOFF_BASE64=")
    )
    assert json.loads(base64.b64decode(encoded)) == dispatch["payload"]
    assert instruction.count("@") == 1
    assert "本次任务信息如下：" in instruction
    assert "目标：" in instruction
    assert "验收要求：" in instruction
    assert "约束：" in instruction
    assert "需要人工审核：" in instruction
    assert "任务总体背景信息：" in instruction
    assert (
        instruction.index("本次任务信息如下：")
        < instruction.index("任务总体背景信息：")
        < instruction.index("TASK_HANDOFF_BASE64=")
    )
    assert "执行上下文：" not in instruction
    assert "bot_id" not in instruction
    assert "http://" not in instruction
    assert "无需登录" not in instruction
    assert "Authorization:" not in instruction


@pytest.mark.asyncio
async def test_verification_request_cannot_change_evidence_under_same_identity(
    production,
):
    h = production
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    d = active(h, collet)
    artifact = await upload(h, collet, d, "bot-a")
    second = await upload(
        h, collet, d, "bot-a", request="second", content="A different corrected result"
    )
    with pytest.raises(Invalid, match="hash"):
        await report(
            h,
            collet,
            d,
            "bot-a",
            "report_final",
            {"artifacts": [{**artifact, "content_hash": "wrong"}]},
        )
    accepted = await report(
        h, collet, d, "bot-a", "report_final", {"artifacts": [artifact]}
    )
    assert accepted["accepted"] is True
    with pytest.raises(Conflict, match="task command receipt conflict"):
        await report(h, collet, d, "bot-a", "report_final", {"artifacts": [second]})


@pytest.mark.asyncio
async def test_reconciliation_database_write_failure_propagates(production):
    h = production
    collet = await create(h, inline('single(candidates=["bot-a"])'))
    dispatch = active(h, collet)

    def unknown(state):
        state.dispatches[dispatch["dispatch_id"]]["members"]["bot-a"]["status"] = (
            "UNKNOWN"
        )
        state.dispatches[dispatch["dispatch_id"]]["status"] = "DELIVERY_UNKNOWN"

    h.storage.mutate(collet.id, h.actor, "dispatch", unknown)

    class FailedCommitStore:
        def read(self, *args):
            return h.storage.read(*args)

        def mutate(self, *args):
            raise RuntimeError("database commit unavailable")

    worker = CollaborationWorker(
        FailedCommitStore(), h.host, candidate_scopes=h.dsl.candidate_scopes
    )
    with pytest.raises(RuntimeError, match="commit unavailable"):
        await worker.drive(collet.id, h.actor)
    assert (
        h.storage.read(collet.id, h.actor).dispatches[dispatch["dispatch_id"]][
            "members"
        ]["bot-a"]["status"]
        == "UNKNOWN"
    )


@pytest.mark.asyncio
async def test_platform_observer_is_never_recruited_as_worker(production):
    h = production
    h.candidate_hook.scope = CandidateScope("allowlist", ("sender", "bot-a"))
    collet = await create(
        h,
        options(
            "open_discuss",
            {"discussion_mode": "group", "min_participants": 1, "max_participants": 2},
        ),
    )
    dispatch = active(h, collet)
    assert dispatch["payload"]["execution_context"]["roster"] == ["bot-a"]
    assert h.providers.groups["g1"]["driver_bot"] != h.candidates.bcs_identity("sender")


@pytest.mark.asyncio
async def test_platform_auto_recovers_selected_collet_with_native_host_without_reprediction(
    production,
):
    from datetime import datetime, timedelta, timezone
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.platform_auto import (
        PlatformAutoService,
    )
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.options import (
        CollaborationOptions,
    )
    from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
        ColletRow,
    )

    h = production

    class Predictor:
        calls = 0

        async def predict(self, content, actor):
            self.calls += 1
            return {
                "schema": "context-collab/mode-prediction@2",
                "mode": "CollabModeReact",
                "parameters": {"max_rollout_num": 1},
            }

    predictor = Predictor()
    auto = PlatformAutoService(h.dsl, predictor)
    try:
        profile = await h.facade.create_product_profile(
            "platform-auto-native",
            "",
            collaboration=inline('swarm(planner="agent",stage_mode="single")'),
        )
        h.host.readiness.running = False
        collet = await auto.create(
            profile.id,
            "成语接龙",
            CollaborationOptions(request_id="todo-existing"),
            candidate_scope_binding=TEST_BINDING,
        )
        assert collet.status == "PENDING_MODE"
        await auto.drain()
        assert await auto.is_pending(collet.id) is True
        assert not h.providers.sent
        h.host.readiness.running = True
        await auto.recover_due(datetime.now(timezone.utc) + timedelta(minutes=6), 10)
        await auto.drain()
        dispatch = active(h, collet)
        bot = next(iter(dispatch["members"]))
        artifact = await upload(h, collet, dispatch, bot)
        await report(
            h, collet, dispatch, bot, "report_final", {"artifacts": [artifact]}
        )
        await h.dsl.worker.drive(collet.id, h.actor)
        assert h.storage.read(collet.id, h.actor).collet["status"] == "SUCCEEDED"
        assert predictor.calls == 1
        with h.storage.transaction() as session:
            assert session.query(ColletRow).count() == 1
    finally:
        await auto.shutdown()
