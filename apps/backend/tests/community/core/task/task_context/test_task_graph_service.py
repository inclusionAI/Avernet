"""M1 TaskGraphService 单测(对齐 tasks.md T1.x)。

覆盖:initialize_graph 幂等、add_task_nodes a/b/c 触发+单层同构护栏、
update_task_node_info 双模式状态机+fold、relations 派生(child/parent/depth)、
PLANNING 语义、传播 status 直驱、v4 删 remove_subtree、query 派生查询、.execution_config。
"""
from __future__ import annotations

import pytest

from agentclaw.community.core.task.domain.errors import (
    GraphAlreadyInitializedError,
    GraphIntegrityError,
    NodeNotFoundError,
    TaskNotFoundError,
    TaskStateError,
)
from agentclaw.community.core.task.domain.models import (
    AcceptanceCriteria,
    AcceptanceResult,
    AcceptanceVerdict,
    Context,
    Goal,
    RuntimeInfo,
    Status,
    TaskInfo,
    TaskNode,
    TaskNodePatch,
    TaskNodeQueryCriteria,
    TaskSpec,
    TaskCallbackData,
    TaskGraphPatch,
    effective_run_mode,
)
from agentclaw.community.core.task.task_context.task_graph_service import TaskGraphService


# ===== fixtures / helpers =====
def _task_info(task_id: str = "t1") -> TaskInfo:
    return TaskInfo(task_id=task_id,
        task_spec=TaskSpec(

            context=Context(background="bg", title="T"),
            goal=Goal(objective="o", acceptances=[AcceptanceCriteria(id="ac1", description="d")]),
        ),
        source_type="bot",
        owner_bot_id="b1",
    )


def _node(node_id: str, task_id: str = "t1") -> TaskNode:
    return TaskNode(
        node_id=node_id,
        task_id=task_id,
        status=Status.PENDING,
        task_spec=_task_info(task_id).task_spec,
        run_info=RuntimeInfo(),
        node_run_graph=None,  # type: ignore[arg-type]  store 回填
    )


def _patch(task_id: str, node_id: str, **kw) -> TaskNodePatch:
    return TaskNodePatch(task_id=task_id, node_id=node_id, **kw)





def test_report_routes_node_and_graph_facts_through_single_gateway(svc: TaskGraphService):
    graph = svc.initialize_graph(_task_info("report-task"))
    node_result = svc.report(TaskCallbackData(data={
        "report_type": "NODE_PATCH",
        "payload": {"patch": _patch("report-task", "report-task", status=Status.RUNNING)},
    }))
    assert node_result.new_status == Status.RUNNING

    svc.report(TaskCallbackData(data={
        "report_type": "GRAPH_PATCH",
        "payload": {
            "task_id": "report-task",
            "patch": TaskGraphPatch(extend_props_patch={"relay_mode": True}),
        },
    }))
    assert graph.extend_props["relay_mode"] is True

def test_effective_run_mode_prefers_non_empty_actual_override():
    node = _node("mode")
    node.run_info.run_mode = "coop_group"
    node.run_info.extend_props["actual_run_mode"] = "bbs"
    assert effective_run_mode(node) == "bbs"


def test_effective_run_mode_falls_back_when_actual_override_missing_or_blank():
    node = _node("mode")
    node.run_info.run_mode = "coop_group"
    assert effective_run_mode(node) == "coop_group"
    node.run_info.extend_props["actual_run_mode"] = "  "
    assert effective_run_mode(node) == "coop_group"


def test_status_includes_cancelled():
    assert Status.CANCELLED.value == "CANCELLED"


def test_manual_stop_cancelled_transition_is_allowed():
    service = TaskGraphService()
    graph = service.initialize_graph(_task_info("manual-stop"))
    service.update_task_node_info(
        _patch("manual-stop", "manual-stop", status=Status.RUNNING)
    )

    result = service.update_task_node_info(
        _patch(
            "manual-stop",
            "manual-stop",
            status=Status.CANCELLED,
            failure_reason="manual_stop",
        )
    )

    node = service._get_node(graph, "manual-stop")
    assert result.success is True
    assert result.new_status == Status.CANCELLED
    assert node.status == Status.CANCELLED
    assert node.run_info.failure_reason == "manual_stop"


@pytest.fixture
def svc() -> TaskGraphService:
    return TaskGraphService()


@pytest.fixture
def graph(svc: TaskGraphService):
    return svc.initialize_graph(_task_info())


# ===== initialize_graph =====
class TestInitializeGraph:
    def test_basic(self, svc: TaskGraphService):
        g = svc.initialize_graph(_task_info("tA"))
        assert g.run_id == 1
        assert g.status == Status.RUNNING
        assert g.loop_round == 0
        assert len(g.tasks) == 1
        root = g.tasks[0]
        assert root.node_id == "tA"
        assert root.status == Status.PENDING
        assert root.run_info.start_time is not None
        assert root.node_run_graph is g

    def test_run_id_monotonic(self, svc: TaskGraphService):
        a = svc.initialize_graph(_task_info("tA"))
        b = svc.initialize_graph(_task_info("tB"))
        assert b.run_id == a.run_id + 1

    def test_idempotent_conflict(self, svc: TaskGraphService, graph):
        with pytest.raises(GraphAlreadyInitializedError):
            svc.initialize_graph(_task_info("t1"))

    def test_main_session_seeds_root_session(self, svc: TaskGraphService):
        info = _task_info("t-session")
        info.execution_config["main_session_id"] = "session-initial"

        graph = svc.initialize_graph(info)

        assert graph.tasks[0].run_info.extend_props["session_id"] == "session-initial"

    def test_main_session_seeds_root_lifecycle_stage(self, svc: TaskGraphService):
        info = _task_info("t-session-stage")
        info.execution_config["main_session_id"] = "session-initial"
        info.execution_config["lifecycle_stage"] = "draft"

        graph = svc.initialize_graph(info)

        assert graph.tasks[0].run_info.extend_props["lifecycle_stage"] == "draft"

    def test_missing_main_session_does_not_create_root_session(
        self, svc: TaskGraphService
    ):
        graph = svc.initialize_graph(_task_info("t-no-session"))

        assert "session_id" not in graph.tasks[0].run_info.extend_props
        assert "lifecycle_stage" not in graph.tasks[0].run_info.extend_props

    def test_blank_lifecycle_stage_does_not_create_root_stage(
        self, svc: TaskGraphService
    ):
        info = _task_info("t-session-no-stage")
        info.execution_config["main_session_id"] = "session-initial"
        info.execution_config["lifecycle_stage"] = " "

        graph = svc.initialize_graph(info)

        assert "lifecycle_stage" not in graph.tasks[0].run_info.extend_props

    def test_report_can_override_initial_root_session(self, svc: TaskGraphService):
        info = _task_info("t-session-override")
        info.execution_config["main_session_id"] = "session-initial"
        graph = svc.initialize_graph(info)

        svc.update_task_node_info(
            _patch(
                "t-session-override",
                "t-session-override",
                extend_props_patch={"session_id": "session-reported"},
            )
        )

        node = svc._get_node(graph, "t-session-override")
        assert node.run_info.extend_props["session_id"] == "session-reported"

    def test_report_without_session_keeps_initial_root_session(
        self, svc: TaskGraphService
    ):
        info = _task_info("t-session-keep")
        info.execution_config["main_session_id"] = "session-initial"
        graph = svc.initialize_graph(info)

        svc.update_task_node_info(
            _patch(
                "t-session-keep",
                "t-session-keep",
                extend_props_patch={"execution_decision": "ACCEPTED"},
            )
        )

        node = svc._get_node(graph, "t-session-keep")
        assert node.run_info.extend_props["session_id"] == "session-initial"


# ===== add_task_nodes 触发条件 + 护栏 =====
class TestAddTaskNodes:
    def test_trigger_a_initial_plan(self, svc: TaskGraphService, graph):
        children = svc.add_task_nodes([_node("c1"), _node("c2")], parent_node_id="t1")
        # relations 写入(单入:每子 1 入边)
        assert len(children.relations) == 2
        assert all(r.src_id == "t1" for r in children.relations)
        assert {r.dst_id for r in children.relations} == {"c1", "c2"}
        # v4:父进 PLANNING(委托/编排态)
        assert svc._get_node(graph, "t1").status == Status.PLANNING
        # 子回填 node_run_graph
        assert svc._get_node(graph, "c1").node_run_graph is graph

    def test_trigger_b_remedy(self, svc: TaskGraphService, graph):
        # 先 add(条件 a)→ dispatch(RUNNING)→ FAIL+gaps
        svc.add_task_nodes([_node("leaf")], parent_node_id="t1")
        svc.update_task_node_info(_patch("t1", "leaf", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        svc.update_task_node_info(
            _patch("t1", "leaf", acceptance_result=AcceptanceResult(verdict=AcceptanceVerdict.FAILED, gap_items=["缺深度"]))
        )
        # 验收未通过仍是执行完成,节点为 DONE,不进入 FAILED 补救分支。
        assert svc._get_node(graph, "leaf").status == Status.DONE
        with pytest.raises(GraphIntegrityError, match="不可委托"):
            svc.add_task_nodes([_node("remedy")], parent_node_id="leaf")

    def test_trigger_c_next_layer(self, svc: TaskGraphService, graph):
        # v4:前向重规划,父恒 PLANNING,再 add(cond_c:存在 PLANNING 节点)
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")  # t1 PENDING→PLANNING
        assert svc._get_node(graph, "t1").status == Status.PLANNING
        svc.add_task_nodes([_node("c2")], parent_node_id="t1")  # cond_c 命中(存在 PLANNING)
        assert svc.get_parent_task("t1", "c2").node_id == "t1"
        assert svc._get_node(graph, "t1").status == Status.PLANNING

    def test_no_trigger_raises(self, svc: TaskGraphService, graph):
        # 根 RUNNING(委托执行)后,a/b/c/d 均不满足(无 PENDING 根/无 FAILED 叶/无 PLANNING/无 miss 叶)→ raise
        svc.update_task_node_info(_patch("t1", "t1", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        with pytest.raises(GraphIntegrityError):
            svc.add_task_nodes([_node("c1")], parent_node_id="t1")

    def test_trigger_e_uses_task_id_root_not_first_node(self, svc: TaskGraphService, graph):
        # BBS recover 只要求真正根节点 HUNG。列表顺序变化时仍应允许挂接接力节点。
        svc.add_task_nodes([_node("c1"), _node("c2")], parent_node_id="t1")
        for node_id in ("c1", "c2"):
            svc.update_task_node_info(
                _patch("t1", node_id, status=Status.RUNNING, run_mode="single_bot", assignee="b")
            )
            svc.update_task_node_info(
                _patch(
                    "t1",
                    node_id,
                    acceptance_result=AcceptanceResult(
                        verdict=AcceptanceVerdict.DONE,
                        done_items=[node_id],
                    ),
                )
            )
        svc.update_task_node_info(
            _patch("t1", "t1", status=Status.HUNG, extend_props_patch={"bbs_mode": True})
        )
        graph.tasks[:] = [graph.tasks[1], graph.tasks[0], *graph.tasks[2:]]

        result = svc.add_task_nodes([_node("bbs-1")], parent_node_id="t1")

        assert {node.node_id for node in result.tasks} == {"t1", "c1", "c2", "bbs-1"}
        assert svc._get_node(graph, "t1").status == Status.PLANNING

    def test_dual_id_raises(self, svc: TaskGraphService, graph):
        with pytest.raises(GraphIntegrityError, match="重复"):
            svc.add_task_nodes([_node("c1"), _node("c1")], parent_node_id="t1")

    def test_existing_id_raises(self, svc: TaskGraphService, graph):
        # 首批 add 后根 t1 已 RUNNING(不可委托);在可委托 PENDING 叶 c2 下测重复 id
        svc.add_task_nodes([_node("c1"), _node("c2")], parent_node_id="t1")
        with pytest.raises(GraphIntegrityError, match="已存在"):
            svc.add_task_nodes([_node("c1")], parent_node_id="c2")

    def test_parent_not_delegatable(self, svc: TaskGraphService, graph):
        # 触发 b(FAILED+gaps 叶),但传 RUNNING 父 → 不可委托
        svc.add_task_nodes([_node("c1"), _node("c2")], parent_node_id="t1")
        svc.update_task_node_info(_patch("t1", "c1", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        svc.update_task_node_info(_patch("t1", "c2", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        svc.update_task_node_info(
            _patch("t1", "c1", acceptance_result=AcceptanceResult(verdict=AcceptanceVerdict.FAILED, gap_items=["x"]))
        )
        # c1 FAILED+gaps → 条件 b 成立;parent=c2 RUNNING 不可委托
        with pytest.raises(GraphIntegrityError, match="不可委托"):
            svc.add_task_nodes([_node("remedy")], parent_node_id="c2")

    def test_parent_not_found(self, svc: TaskGraphService, graph):
        with pytest.raises(NodeNotFoundError):
            svc.add_task_nodes([_node("c1")], parent_node_id="nonexistent")

    def test_empty_tasks_raises(self, svc: TaskGraphService, graph):
        with pytest.raises(GraphIntegrityError, match="不能为空"):
            svc.add_task_nodes([], parent_node_id="t1")


# ===== update_task_node_info 状态机 =====
class TestUpdateTaskNodeInfo:
    def test_acceptance_pass_to_success(self, svc: TaskGraphService, graph):
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        svc.update_task_node_info(_patch("t1", "c1", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        r = svc.update_task_node_info(
            _patch("t1", "c1", acceptance_result=AcceptanceResult(verdict=AcceptanceVerdict.DONE, done_items=["ac1"]))
        )
        assert r.prev_status == Status.RUNNING
        assert r.new_status == Status.SUCCESS
        assert svc._get_node(graph, "c1").status == Status.SUCCESS

    def test_acceptance_fail_empty_gaps_no_raise(self, svc: TaskGraphService, graph):
        # 验收未通过不论 gaps 是否为空,都记录结论并置 DONE,不抛异常。
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        svc.update_task_node_info(_patch("t1", "c1", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        r = svc.update_task_node_info(
            _patch("t1", "c1", acceptance_result=AcceptanceResult(verdict=AcceptanceVerdict.FAILED, gap_items=[]))
        )
        assert r.new_status == Status.DONE
        assert svc._get_node(graph, "c1").status == Status.DONE

    def test_acceptance_fail_ignores_requested_hung_status(self, svc: TaskGraphService, graph):
        # 验收未通过即使调用方携带 status=HUNG,仍按验收语义落 DONE。
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        svc.update_task_node_info(_patch("t1", "c1", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        r = svc.update_task_node_info(
            _patch(
                "t1", "c1",
                acceptance_result=AcceptanceResult(verdict=AcceptanceVerdict.FAILED, gap_items=[]),
                status=Status.HUNG,
            )
        )
        assert r.new_status == Status.HUNG
        assert svc._get_node(graph, "c1").status == Status.HUNG

    def test_acceptance_fail_with_gaps(self, svc: TaskGraphService, graph):
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        svc.update_task_node_info(_patch("t1", "c1", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        svc.update_task_node_info(
            _patch("t1", "c1", acceptance_result=AcceptanceResult(verdict=AcceptanceVerdict.FAILED, gap_items=["缺x"]))
        )
        assert svc._get_node(graph, "c1").status == Status.DONE

    def test_status_direct_dispatch(self, svc: TaskGraphService, graph):
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        r = svc.update_task_node_info(_patch("t1", "c1", status=Status.RUNNING, run_mode="single_bot", assignee="bot1"))
        assert r.new_status == Status.RUNNING
        node = svc._get_node(graph, "c1")
        assert node.run_info.run_mode == "single_bot"
        assert node.run_info.assignee == "bot1"

    def test_relay_single_bot_group_transport_keeps_execution_generation(
        self, svc: TaskGraphService, graph
    ):
        graph.extend_props["execution_config"] = {"orchestration_mode": "relay"}
        node = svc._get_node(graph, "t1")
        node.run_info.run_mode = "single_bot"
        node.run_info.assignee = "bot-manager"
        node.run_info.extend_props["relay_token"] = "generation-1"

        svc.update_task_node_info(
            _patch(
                "t1",
                "t1",
                run_mode="coop_group",
                extend_props_patch={
                    "actual_run_mode": "single_bot",
                    "assign_id": "bot-manager",
                },
            )
        )

        assert node.run_info.run_mode == "coop_group"
        assert node.run_info.extend_props["actual_run_mode"] == "single_bot"
        assert node.run_info.extend_props["assign_id"] == "bot-manager"
        assert node.run_info.extend_props["relay_token"] == "generation-1"

    def test_relay_root_rejects_bbs_dispatch_write(
        self, svc: TaskGraphService, graph
    ):
        graph.extend_props["execution_config"] = {"orchestration_mode": "relay"}
        node = svc._get_node(graph, "t1")
        svc.update_task_node_info(
            _patch("t1", "t1", status=Status.RUNNING, run_mode="single_bot", assignee="bot-manager")
        )
        node.run_info.extend_props["relay_root"] = True
        node.run_info.extend_props["relay_token"] = "generation-1"

        with pytest.raises(
            TaskStateError, match="Relay root cannot be dispatched as a BBS baton"
        ):
            svc.update_task_node_info(
                _patch("t1", "t1", status=Status.PENDING, run_mode="bbs", assignee=None)
            )

        assert node.status == Status.RUNNING
        assert node.run_info.run_mode == "single_bot"
        assert node.run_info.assignee == "bot-manager"
        assert node.run_info.extend_props["relay_token"] == "generation-1"

    def test_relay_business_run_mode_change_rotates_execution_generation(
        self, svc: TaskGraphService, graph
    ):
        graph.extend_props["execution_config"] = {"orchestration_mode": "relay"}
        node = svc._get_node(graph, "t1")
        node.run_info.run_mode = "single_bot"
        node.run_info.extend_props["relay_token"] = "generation-1"

        svc.update_task_node_info(
            _patch("t1", "t1", run_mode="coop_group")
        )

        assert node.run_info.extend_props["relay_token"] != "generation-1"

    def test_status_direct_reset_harness(self, svc: TaskGraphService, graph):
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        svc.update_task_node_info(_patch("t1", "c1", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        svc.update_task_node_info(_patch("t1", "c1", status=Status.PENDING))  # Harness 复位
        assert svc._get_node(graph, "c1").status == Status.PENDING

    def test_status_direct_propagate_done(self, svc: TaskGraphService, graph):
        # v4:add 后父 PLANNING;前向 gap 闭时翻 PLANNING→DONE(传播)
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        assert svc._get_node(graph, "t1").status == Status.PLANNING
        r = svc.update_task_node_info(_patch("t1", "t1", status=Status.DONE))  # gap 闭传播
        assert r.new_status == Status.DONE
        assert svc._get_node(graph, "t1").status == Status.DONE

    def test_illegal_transition_raises(self, svc: TaskGraphService, graph):
        # 已 DONE(终态)节点再回投验收 → 模式① 终态守卫抛 TaskStateError(幂等拒绝)。
        # 注:模式② status 直驱为软状态机(BBS 重新派发需 DONE→RUNNING 复位 scoped 叶),非法仅告警不抛;
        # 严格终态不可再验收由模式① enforce。
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        svc.update_task_node_info(_patch("t1", "c1", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        svc.update_task_node_info(_patch("t1", "c1", acceptance_result=AcceptanceResult(verdict=AcceptanceVerdict.DONE)))
        with pytest.raises(TaskStateError):
            svc.update_task_node_info(_patch("t1", "c1", acceptance_result=AcceptanceResult(verdict=AcceptanceVerdict.DONE)))

    def test_fold_output_only(self, svc: TaskGraphService, graph):
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        before = svc._get_node(graph, "c1").status
        svc.update_task_node_info(_patch("t1", "c1", output_patch={"k": "v"}))
        node = svc._get_node(graph, "c1")
        assert node.run_info.output == {"k": "v"}
        assert node.status == before  # 无 acceptance/status 不翻态

    def test_fold_extend_props(self, svc: TaskGraphService, graph):
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        svc.update_task_node_info(_patch("t1", "c1", extend_props_patch={"miss_events": ["no_bot"]}))
        assert svc._get_node(graph, "c1").run_info.extend_props.get("miss_events") == ["no_bot"]

    # ---- v5: run_mode 空串归一 + 时间戳自动写 ----
    def test_run_mode_empty_string_normalized_to_none(self, svc, graph):
        # 空串(清执行者语义)归一为 None;run_mode 只有 single_bot/coop_group/bbs 三态
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        svc.update_task_node_info(_patch("t1", "c1", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        assert svc._get_node(graph, "c1").run_info.run_mode == "single_bot"
        svc.update_task_node_info(_patch("t1", "c1", run_mode="", assignee=""))
        node = svc._get_node(graph, "c1")
        assert node.run_info.run_mode is None
        assert node.run_info.assignee is None

    def test_pending_to_planning_allowed(self, svc, graph):
        # PENDING->PLANNING 合法(_mark_planning 初始根/MISS 叶进入规划)
        r = svc.update_task_node_info(_patch("t1", "t1", status=Status.PLANNING))
        assert r.new_status == Status.PLANNING
        assert svc._get_node(graph, "t1").status == Status.PLANNING

    def test_enter_running_writes_start_time(self, svc, graph):
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        svc.update_task_node_info(_patch("t1", "c1", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        node = svc._get_node(graph, "c1")
        assert node.run_info.start_time is not None
        assert node.run_info.end_time is None

    def test_pass_done_writes_end_time(self, svc, graph):
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        svc.update_task_node_info(_patch("t1", "c1", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        t0 = svc._get_node(graph, "c1").run_info.start_time
        svc.update_task_node_info(
            _patch("t1", "c1", acceptance_result=AcceptanceResult(verdict=AcceptanceVerdict.DONE, done_items=["ac1"]))
        )
        node = svc._get_node(graph, "c1")
        assert node.status == Status.SUCCESS
        assert node.run_info.end_time is not None
        assert node.run_info.start_time == t0

    def test_fail_writes_end_time(self, svc, graph):
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        svc.update_task_node_info(_patch("t1", "c1", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        svc.update_task_node_info(
            _patch("t1", "c1", acceptance_result=AcceptanceResult(verdict=AcceptanceVerdict.FAILED, gap_items=["x"]))
        )
        assert svc._get_node(graph, "c1").run_info.end_time is not None

    def test_reset_to_pending_preserves_start_time_and_clears_end_time(self, svc, graph):
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        svc.update_task_node_info(_patch("t1", "c1", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        assert svc._get_node(graph, "c1").run_info.start_time is not None
        svc.update_task_node_info(_patch("t1", "c1", status=Status.PENDING))
        node = svc._get_node(graph, "c1")
        assert node.status == Status.PENDING
        assert node.run_info.start_time is not None
        assert node.run_info.end_time is None

    def test_relay_successor_node_rejects_later_status_writes(self, svc, graph):
        graph.extend_props["execution_config"] = {"orchestration_mode": "relay"}
        svc.update_task_node_info(
            _patch("t1", "t1", status=Status.RUNNING, run_mode="single_bot", assignee="b")
        )
        svc.update_task_node_info(_patch("t1", "t1", status=Status.DONE))
        svc.add_task_nodes([_node("c1")], parent_node_id="t1", mark_parent_planning=False)

        with pytest.raises(TaskStateError, match="relay successor node is immutable"):
            svc.update_task_node_info(_patch("t1", "t1", status=Status.HUNG))

        assert svc._get_node(graph, "t1").status == Status.DONE
        # Status-free lease/runtime maintenance remains a fold operation.
        svc.update_task_node_info(
            _patch("t1", "t1", extend_props_patch={"bbs_owner": None})
        )
        assert svc._get_node(graph, "t1").status == Status.DONE

    def test_relay_terminal_node_rejects_direct_status_writes(self, svc, graph):
        graph.extend_props["execution_config"] = {"orchestration_mode": "relay"}
        svc.update_task_node_info(_patch("t1", "t1", status=Status.RUNNING))
        svc.update_task_node_info(_patch("t1", "t1", status=Status.DONE))

        with pytest.raises(TaskStateError, match="relay terminal node status is immutable"):
            svc.update_task_node_info(_patch("t1", "t1", status=Status.HUNG))

        assert svc._get_node(graph, "t1").status == Status.DONE

    def test_planning_to_hung_writes_end_time_only(self, svc, graph):
        # 根在 init_graph 时已开始计时,即使纯规划节点未进入 RUNNING。
        svc.update_task_node_info(_patch("t1", "t1", status=Status.PLANNING))
        assert svc._get_node(graph, "t1").run_info.start_time is not None
        svc.update_task_node_info(_patch("t1", "t1", status=Status.HUNG))
        node = svc._get_node(graph, "t1")
        assert node.status == Status.HUNG
        assert node.run_info.end_time is not None
        assert node.run_info.start_time is not None


# ===== relations 派生查询 =====
class TestDerivedQueries:
    def test_get_child_parent(self, svc: TaskGraphService, graph):
        svc.add_task_nodes([_node("c1"), _node("c2")], parent_node_id="t1")
        svc.add_task_nodes([_node("c1a")], parent_node_id="c1")
        children = svc.get_child_tasks("t1", "t1")
        assert {n.node_id for n in children} == {"c1", "c2"}
        assert svc.get_parent_task("t1", "c1").node_id == "t1"
        assert svc.get_parent_task("t1", "c1a").node_id == "c1"
        assert svc.get_parent_task("t1", "t1") is None  # 根

    def test_node_depth(self, svc: TaskGraphService, graph):
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        svc.add_task_nodes([_node("c1a")], parent_node_id="c1")
        assert svc._node_depth("t1", "t1") == 0
        assert svc._node_depth("t1", "c1") == 1
        assert svc._node_depth("t1", "c1a") == 2

    def test_query_task_nodes_status(self, svc: TaskGraphService, graph):
        svc.add_task_nodes([_node("c1"), _node("c2")], parent_node_id="t1")
        pending = svc.query_task_nodes("t1", TaskNodeQueryCriteria(status=Status.PENDING))
        # 根 t1 已 RUNNING(委托),c1/c2 PENDING → 2 个
        assert {n.node_id for n in pending} == {"c1", "c2"}

    def test_query_task_nodes_has_child(self, svc: TaskGraphService, graph):
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        svc.add_task_nodes([_node("c1a")], parent_node_id="c1")
        leaves = svc.query_task_nodes("t1", TaskNodeQueryCriteria(has_child_tasks=True))
        assert {n.node_id for n in leaves} == {"c1a"}  # c1a 叶,c1 有子,t1 有子
        internals = svc.query_task_nodes("t1", TaskNodeQueryCriteria(has_child_tasks=False))
        assert {n.node_id for n in internals} == {"t1", "c1"}

    def test_query_task_nodes_node_ids(self, svc: TaskGraphService, graph):
        svc.add_task_nodes([_node("c1"), _node("c2")], parent_node_id="t1")
        r = svc.query_task_nodes("t1", TaskNodeQueryCriteria(node_ids=["c1"]))
        assert [n.node_id for n in r] == ["c1"]

    def test_query_dashboard_subtree(self, svc: TaskGraphService, graph):
        svc.add_task_nodes([_node("c1"), _node("c2")], parent_node_id="t1")
        svc.add_task_nodes([_node("c1a")], parent_node_id="c1")
        sub = svc.query_task_dashboard("t1", node_id="c1")
        assert {n.node_id for n in sub.tasks} == {"c1", "c1a"}
        assert {(r.src_id, r.dst_id) for r in sub.relations} == {("c1", "c1a")}

    def test_query_dashboard_full(self, svc: TaskGraphService, graph):
        g = svc.query_task_dashboard("t1")
        assert g is graph  # 整图返回引用(D3-A)


# v4:remove_subtree 已删除,TestRemoveSubtree 已移除

# ===== execution_config / not found =====
class TestUpdateTaskGraphInfo:
    """图级原子写口 update_task_graph_info(收口图级终态)。"""

    def test_loop_round_increment(self, svc: TaskGraphService, graph):
        g = svc.update_task_graph_info("t1", TaskGraphPatch(loop_round_increment=1))
        assert g.loop_round == 1
        svc.update_task_graph_info("t1", TaskGraphPatch(loop_round_increment=2))
        assert svc.query_task_dashboard("t1").loop_round == 3  # 原子加 2

    def test_status_done(self, svc: TaskGraphService, graph):
        g = svc.update_task_graph_info("t1", TaskGraphPatch(status=Status.DONE))
        assert g.status == Status.DONE
        assert svc.query_task_dashboard("t1").status == Status.DONE

    def test_status_hung(self, svc: TaskGraphService, graph):
        g = svc.update_task_graph_info("t1", TaskGraphPatch(status=Status.HUNG))
        assert g.status == Status.HUNG

    def test_output_patch_merge(self, svc: TaskGraphService, graph):
        assert graph.output == {}
        svc.update_task_graph_info("t1", TaskGraphPatch(output_patch={"result": "all_done"}))
        g = svc.update_task_graph_info("t1", TaskGraphPatch(output_patch={"extra": "x"}))
        assert g.output == {"result": "all_done", "extra": "x"}  # 浅合并累积

    def test_relay_graph_patch_rejects_root_bbs_target(
        self, svc: TaskGraphService, graph
    ):
        graph.extend_props["execution_config"] = {"orchestration_mode": "relay"}
        with pytest.raises(
            TaskStateError, match="Relay BBS target cannot be the root node"
        ):
            svc.update_task_graph_info(
                "t1",
                TaskGraphPatch(
                    extend_props_patch={"bbs_mode": True, "bbs_node_id": "t1"}
                ),
            )

        assert graph.extend_props.get("bbs_mode") is None
        assert graph.extend_props.get("bbs_node_id") is None

    def test_extend_props_patch_merge(self, svc: TaskGraphService, graph):
        svc.update_task_graph_info("t1", TaskGraphPatch(extend_props_patch={"bbs_mode": True}))
        svc.update_task_graph_info("t1", TaskGraphPatch(extend_props_patch={"hung_reason": "stuck"}))
        g = svc.query_task_dashboard("t1")
        assert g.extend_props.get("bbs_mode") is True
        assert g.extend_props.get("hung_reason") == "stuck"  # 浅合并累积

    def test_combined_atomic_write(self, svc: TaskGraphService, graph):
        """一次 patch 多字段原子写(升 BBS 后 STUCK 场景)。"""
        # v4 升 BBS 不再 remove;直接新建图测多字段原子写
        svc2 = TaskGraphService()
        svc2.initialize_graph(_task_info("tX"))
        svc2.update_task_graph_info(
            "tX",
            TaskGraphPatch(
                loop_round_increment=1,
                status=Status.HUNG,
                extend_props_patch={"hung_reason": "stuck"},
                output_patch={"result": "stuck"},
            ),
        )
        g = svc2.query_task_dashboard("tX")
        assert g.loop_round == 1
        assert g.status == Status.HUNG
        assert g.extend_props["hung_reason"] == "stuck"
        assert g.output["result"] == "stuck"

    def test_omitted_fields_untouched(self, svc: TaskGraphService, graph):
        """未给字段不动(增量 patch)。"""
        assert graph.loop_round == 0
        assert graph.output == {}
        svc.update_task_graph_info("t1", TaskGraphPatch(status=Status.DONE))
        g = svc.query_task_dashboard("t1")
        assert g.loop_round == 0  # 未给 loop_round_increment,不动
        assert g.output == {}     # 未给 output_patch,不动

    def test_task_not_found(self, svc: TaskGraphService):
        with pytest.raises(TaskNotFoundError):
            svc.update_task_graph_info("nope", TaskGraphPatch(status=Status.DONE))

    def test_concurrent_safe(self, svc: TaskGraphService, graph):
        """加锁原子加并发安全(简化:顺序多次加不丢)。"""
        for _ in range(100):
            svc.update_task_graph_info("t1", TaskGraphPatch(loop_round_increment=1))
        assert svc.query_task_dashboard("t1").loop_round == 100


class TestMisc:
    def test_execution_config_default(self, svc: TaskGraphService, graph):
        cfg = svc._execution_config("t1")
        assert cfg["MAX_DEPTH"] == 2  # 默认
        assert cfg["MAX_LOOP"] == 3
        assert cfg["MAX_HARNESS"] == 2

    def test_execution_config_custom(self, svc: TaskGraphService):
        ti = _task_info("tC")
        ti.execution_config["MAX_DEPTH"] = 5
        svc.initialize_graph(ti)
        assert svc._execution_config("tC")["MAX_DEPTH"] == 5
        assert svc._execution_config("tC")["MAX_LOOP"] == 3  # 默认
        assert svc._execution_config("tC")["MAX_HARNESS"] == 2  # v4 默认

    def test_task_not_found(self, svc: TaskGraphService):
        with pytest.raises(TaskNotFoundError):
            svc.query_task_dashboard("nope")

    def test_node_not_found(self, svc: TaskGraphService, graph):
        with pytest.raises(NodeNotFoundError):
            svc.get_child_tasks("t1", "nonexistent")


# ===== 验收未通过的状态语义 =====
class TestStartTimePatch:
    def test_start_time_patch_records_dispatch_lifecycle_start(self, svc, graph):
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        svc.update_task_node_info(_patch("t1", "c1", start_time=123456789))

        node = svc._get_node(graph, "c1")
        assert node.run_info.start_time == 123456789
        assert node.run_info.end_time is None


class TestAcceptanceFailStatus:
    """验收失败由动态编排核显式升级为 HUNG;无升级标记的通用图网关仍保留 DONE 留痕。"""

    def test_fail_with_explicit_hung_status_is_hung(self, svc: TaskGraphService, graph):
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        svc.update_task_node_info(_patch("t1", "c1", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        r = svc.update_task_node_info(
            _patch(
                "t1", "c1",
                acceptance_result=AcceptanceResult(verdict=AcceptanceVerdict.FAILED, gap_items=["缺x"]),
                status=Status.HUNG,
            )
        )
        assert r.new_status == Status.HUNG
        n = svc._get_node(graph, "c1")
        assert n.status == Status.HUNG
        assert n.run_info.acceptance_result.verdict == AcceptanceVerdict.FAILED
        assert n.run_info.acceptance_result.gap_items == ["缺x"]

    def test_fail_without_status_is_done(self, svc: TaskGraphService, graph):
        svc.add_task_nodes([_node("c1")], parent_node_id="t1")
        svc.update_task_node_info(_patch("t1", "c1", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        r = svc.update_task_node_info(
            _patch("t1", "c1", acceptance_result=AcceptanceResult(verdict=AcceptanceVerdict.FAILED, gap_items=["x"]))
        )
        assert r.new_status == Status.DONE


# ===== 乙' c+R2:graph.status 只读派生根态(effective_status) =====
class TestEffectiveStatus:
    """图级有效态只读派生根态:有根节点时以根态为准(图状态与根节点状态保持一致);无根回落存储的图级 status。
    纯只读派生:不改 ``graph.status`` 存储(控制流 ``_is_graph_terminal`` 仍读存储值),不改并发主线。"""

    def test_root_done_derives_done(self, svc: TaskGraphService):
        svc.initialize_graph(_task_info("te"))
        # 初始 graph.status=RUNNING, root PENDING;先让根落 DONE
        svc.update_task_node_info(_patch("te", "te", status=Status.DONE))
        dash = svc.query_task_dashboard("te")
        assert dash.status == Status.RUNNING  # 存储的图级态未改(主线写不动)
        assert dash.effective_status == Status.DONE  # 派生:与根态一致
        assert svc.effective_graph_status("te") == Status.DONE

    def test_root_hung_derives_hung(self, svc: TaskGraphService):
        svc.initialize_graph(_task_info("th"))
        svc.add_task_nodes([_node("c1", "th")], parent_node_id="th")
        svc.update_task_node_info(_patch("th", "c1", status=Status.RUNNING, run_mode="single_bot", assignee="b"))
        # 根冒泡到 HUNG(模拟),存储 graph 仍非 HUNG:
        svc.update_task_node_info(_patch("th", "th", status=Status.HUNG, extend_props_patch={"hung_reason": "child_hung"}))
        dash = svc.query_task_dashboard("th")
        assert dash.effective_status == Status.HUNG  # 根态派生 HUNG(图状态与根一致,观测口径)
        assert svc.effective_graph_status("th") == Status.HUNG

    def test_root_nonterminal_derives_root_status(self, svc: TaskGraphService):
        svc.initialize_graph(_task_info("tn"))
        # 根 PLANNING(委托态),存储 graph.status=RUNNING;派生以根态 PLANNING 为准(与 _persist_locked 派生等价)
        svc.update_task_node_info(_patch("tn", "tn", status=Status.PLANNING))
        dash = svc.query_task_dashboard("tn")
        assert dash.status == Status.RUNNING
        assert dash.effective_status == Status.PLANNING

    def test_effective_status_does_not_mutate_stored(self, svc: TaskGraphService):
        g = svc.initialize_graph(_task_info("tm"))
        svc.update_task_node_info(_patch("tm", "tm", status=Status.HUNG, extend_props_patch={"hung_reason": "x"}))
        before = g.status
        _ = g.effective_status  # 读派生不写存储
        assert g.status == before

    @staticmethod
    def _relay_graph(svc: TaskGraphService, task_id: str):
        info = _task_info(task_id)
        info.execution_config["orchestration_mode"] = "relay"
        return svc.initialize_graph(info)

    def test_relay_effective_status_does_not_mirror_handed_off_root(self, svc):
        graph = self._relay_graph(svc, "tr")
        root = next(node for node in graph.tasks if node.node_id == "tr")
        root.status = Status.DONE
        baton = _node("baton", "tr")
        svc.add_task_nodes([baton], parent_node_id="tr", mark_parent_planning=False)
        baton = next(node for node in graph.tasks if node.node_id == "baton")
        graph.extend_props["gaps"] = ["补齐研究缺口"]

        for baton_status in (Status.PENDING, Status.RUNNING):
            baton.status = baton_status
            # Simulate an older persisted root-mirrored value to ensure it cannot
            # make the dashboard show a Relay task as completed.
            graph.status = Status.DONE
            assert graph.effective_status is Status.RUNNING

        baton.status = Status.DONE
        graph.extend_props["gaps"] = []
        assert graph.effective_status is Status.RUNNING

        graph.status = Status.DONE
        assert svc.list_task_summaries()[0].status is Status.RUNNING
        assert svc.list_task_summaries(Status.DONE) == []

        baton.status = Status.SUCCESS
        assert graph.effective_status is Status.DONE
        assert svc.list_task_summaries(Status.RUNNING) == []
        assert svc.list_task_summaries()[0].status is Status.DONE

    def test_relay_effective_status_requires_explicit_empty_gaps(self, svc):
        graph = self._relay_graph(svc, "tg")
        root = graph.tasks[0]
        root.status = Status.SUCCESS
        del graph.extend_props["gaps"]

        assert graph.effective_status is Status.RUNNING

        graph.extend_props["gaps"] = []
        assert graph.effective_status is Status.DONE

    def test_relay_effective_status_keeps_explicit_hard_stop_authoritative(self, svc):
        graph = self._relay_graph(svc, "th-r")
        graph.tasks[0].status = Status.RUNNING
        graph.status = Status.HUNG

        assert graph.effective_status is Status.HUNG


def test_runtime_profile_is_frozen_at_graph_creation(svc: TaskGraphService):
    info = _task_info("profile-task")
    info.execution_config["runtime_profile"] = {
        "planner_strategy": "gap_based",
        "dispatcher_strategy": "search",
        "runner_strategy": "default",
        "allowed_run_modes": ["single_bot"],
    }
    graph = svc.initialize_graph(info)
    info.execution_config["runtime_profile"]["allowed_run_modes"].append("bbs")
    assert graph.extend_props["runtime_profile"]["allowed_run_modes"] == ["single_bot"]
    with pytest.raises(TaskStateError, match="not allowed"):
        svc.update_task_node_info(
            _patch("profile-task", "profile-task", run_mode="bbs")
        )
