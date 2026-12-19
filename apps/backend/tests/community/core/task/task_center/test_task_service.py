"""M5 TaskService facade 单测(对齐 tasks.md T5.2/T5.3)。

零参 facade + CaseTaskService 子类覆写 _build_centralized_adapter(CaseEngine 注入 stub 策略池/投递)。
验收 100% 回投(无 verify seam);BBS 投递归 runner(无 bbs market seam);engine 对调用方不可见。
覆盖:2 API 契约 + callback 回投 + harness 接线 + verify/bbs 已删回归(V1/V2)+ 零 case。
"""
from __future__ import annotations

from dataclasses import replace
import asyncio
from typing import Callable

from agentclaw.community.api.task.task_service import TaskServiceProtocol
from agentclaw.community.core.task.domain.models import (
    AcceptanceCriteria,
    AcceptanceVerdict,
    Context,
    Goal,
    PlanResult,
    RuntimeInfo,
    Status,
    TaskCallbackData,
    TaskInfo,
    TaskNode,
    TaskNodePatch,
    TaskSpec,
)
from agentclaw.community.core.task.task_runner.execution_adapters import CentralizedExecutionAdapter
from agentclaw.community.core.task.task_center.task_service import TaskService


# ===== domain helpers =====
def _task_info(task_id: str = "t1", max_depth: int = 3) -> TaskInfo:
    return TaskInfo(task_id=task_id,
        task_spec=TaskSpec(

            context=Context(background="bg", title="T"),
            goal=Goal(objective="o", acceptances=[AcceptanceCriteria(id="ac1", description="d")]),
        ),
        source_type="bot",
        owner_bot_id="b1",
        execution_config={"MAX_DEPTH": max_depth, "BBS_MAX_DEPTH": 3},
    )


def _task_info_request(task_id: str = "t1", max_depth: int = 3):
    """TaskInfoRequest for execute (task_id is supplied by the provider, not the request)."""
    from agentclaw.community.core.task.domain.models import TaskSourceType
    from agentclaw.community.core.task.domain.requests import (
        RequestAcceptance, RequestContext, RequestGoal, RequestTaskSpec, TaskInfoRequest,
    )
    return TaskInfoRequest(
        task_spec=RequestTaskSpec(

            context=RequestContext(background="bg", title="T"),
            goal=RequestGoal(objective="o", acceptances=[RequestAcceptance(id="ac1", acceptance="d")]),
        ),
        source_type=TaskSourceType.BOT,
        owner_user_id="u1",
        owner_bot_id="b1",
        execution_config={"MAX_DEPTH": max_depth, "BBS_MAX_DEPTH": 3},
    )


def _child(node_id: str, task_id: str = "t1") -> TaskNode:
    return TaskNode(
        node_id=node_id, task_id=task_id, status=Status.PENDING,
        task_spec=_task_info(task_id).task_spec, run_info=RuntimeInfo(),
        node_run_graph=None,  # type: ignore[arg-type]
    )


def _patch(task_id: str, node_id: str, **kw) -> TaskNodePatch:
    return TaskNodePatch(task_id=task_id, node_id=node_id, **kw)


class _StubRunInfo:
    def __init__(self, records=None, expected_session="sess-relay"):
        self.records = records or []
        self.expected_session = expected_session

    def get_by_session_id(self, session_id):
        # Callback convergence intentionally keeps its retry-first contract.
        raise AssertionError(f"unexpected get_by_session_id call: {session_id}")

    def list_by_session_id(self, session_id):
        assert session_id == self.expected_session
        return list(self.records)


def _session_run_record(
    task_id="task-relay",
    node_id="node-relay",
    *,
    row_id=1,
    retry=0,
    updated_at=None,
):
    from datetime import datetime

    from agentclaw.community.core.task.repository.types import TaskNodeRunInfoRecord

    return TaskNodeRunInfoRecord(
        id=row_id,
        node_id=node_id,
        task_id=task_id,
        run_mode="relay",
        assignee="bot-relay",
        output=None,
        acceptance_result=None,
        retry=retry,
        session_id="sess-relay",
        extend_props=None,
        start_time=None,
        update_time=None,
        end_time=None,
        gmt_modified=updated_at or datetime(2026, 11, 5, 12),
    )


def _scoped_task(task_id: str, owner_user_id: str):
    from agentclaw.community.core.task.domain.models import Status as DomainStatus
    from agentclaw.community.core.task.repository.types import TaskInfoRecord

    return TaskInfoRecord(
        id=1,
        task_id=task_id,
        source_type="bot",
        owner_user_id=owner_user_id,
        owner_bot_id=f"bot-{task_id}",
        execution_config={},
        task_spec={},
        status=DomainStatus.RUNNING,
    )


class ScopedTaskRepo:
    def __init__(self, by_task_id):
        self.by_task_id = by_task_id

    def get(self, task_id):
        owner_user_id = self.by_task_id.get(task_id)
        return _scoped_task(task_id, owner_user_id) if owner_user_id else None


def test_get_task_nodes_by_session_returns_visible_tasks_newest_first():
    from datetime import datetime

    from agentclaw.community.core.task.repository.types import TaskNodeSessionRef
    from agentclaw.community.core.task.task_center import task_service_queries

    updated_at = datetime(2026, 11, 5, 12)
    service = object.__new__(TaskService)
    service._run_info_repo = _StubRunInfo([
        _session_run_record(task_id="task-new", node_id="node-new", row_id=3),
        _session_run_record(task_id="task-old", node_id="node-old", row_id=2),
        _session_run_record(task_id="task-old", node_id="node-old", row_id=1, retry=1),
        _session_run_record(task_id="task-hidden", node_id="node-hidden", row_id=4),
    ])
    service._task_info_repo = ScopedTaskRepo({
        "task-new": "owner-1",
        "task-old": "owner-2",
    })

    refs = task_service_queries.get_task_nodes_by_session(service, "sess-relay")

    assert refs == [
        TaskNodeSessionRef(
            task_id="task-new",
            node_id="node-new",
            owner_user_id="owner-1",
            updated_at=updated_at,
        ),
        TaskNodeSessionRef(
            task_id="task-old",
            node_id="node-old",
            owner_user_id="owner-2",
            updated_at=updated_at,
        ),
    ]


def test_get_task_nodes_by_session_uses_create_time_for_legacy_run_rows():
    from datetime import datetime

    from agentclaw.community.core.task.repository.types import TaskNodeSessionRef
    from agentclaw.community.core.task.task_center import task_service_queries

    created_at = datetime(2026, 11, 4, 9, 30)
    run = replace(
        _session_run_record(task_id="task-legacy", node_id="node-legacy", row_id=2),
        gmt_create=created_at,
        gmt_modified=None,
    )
    service = object.__new__(TaskService)
    service._run_info_repo = _StubRunInfo([run])
    service._task_info_repo = ScopedTaskRepo({"task-legacy": "owner-legacy"})

    refs = task_service_queries.get_task_nodes_by_session(service, "sess-relay")

    assert refs == [
        TaskNodeSessionRef(
            task_id="task-legacy",
            node_id="node-legacy",
            owner_user_id="owner-legacy",
            updated_at=created_at,
        )
    ]


def test_get_task_nodes_by_session_hides_tasks_outside_read_scope():
    from agentclaw.community.core.task.task_center import task_service_queries

    service = object.__new__(TaskService)
    service._run_info_repo = _StubRunInfo([
        _session_run_record(task_id="task-hidden"),
    ])

    class OutOfScopeTaskRepo:
        def get(self, _task_id):
            return None

    service._task_info_repo = OutOfScopeTaskRepo()

    assert task_service_queries.get_task_nodes_by_session(service, "sess-relay") == []


# ===== adapter:包旧 stub 成 PlanningStrategy / DispatchStrategy =====
class _StubPlanningStrategy:
    rule_id = "stub"
    priority = 5

    def __init__(self, factory: Callable[[object], list[TaskNode]] | None = None,
                 has_gap_when_empty: bool = False):
        self._factory = factory or (lambda g: [])
        self._has_gap_when_empty = has_gap_when_empty

    async def matches(self, graph) -> bool:
        return True

    async def apply(self, graph, target) -> PlanResult:
        kids = self._factory(graph)
        return PlanResult(children=kids, has_gap=bool(kids) or self._has_gap_when_empty)


class _StubDispatchStrategy:
    from agentclaw.community.core.task.task_dispatch.strategies import SearchResult, SearchOutcome

    rule_id = "stub"
    priority = 5

    def __init__(self, bot_id="bot1"):
        self.bot_id = bot_id

    async def matches(self, node, graph) -> bool:
        return True

    async def apply(self, node, graph):
        from agentclaw.community.core.task.task_dispatch.strategies import SearchResult, SearchOutcome
        return SearchResult(outcome=SearchOutcome.HIT_SINGLE, bot_id=self.bot_id)


class StubRunner:
    def __init__(self):
        self.run_calls: list[list[TaskNode]] = []
        self.bbs_calls: list = []   # engine 升 BBS 可恢复态时经 start_run 派发的 task_id

    async def start_run(self, toDoTaskList: list[TaskNode]) -> list[bool]:
        self.run_calls.append(list(toDoTaskList))
        self.bbs_calls.extend(
            node.task_id
            for node in toDoTaskList
            if node.run_info.run_mode == "bbs"
        )
        return [True] * len(toDoTaskList)

    async def form_coop_group(self, gf):
        return "grp_stub"


# ===== CaseEngine:覆写 _build_* 注入 stub(T1=A corp 最简形态)=====
class _CaseEngine(CentralizedExecutionAdapter):
    """测试用编排核:继承 CentralizedExecutionAdapter 覆写 _build_* 注入 stub 策略/投递(T1=A corp 最简形态)。
    不手动委托 on_*/_dispatch_and_run——直接继承 async 编排逻辑(collect/drain 模式)。"""
    def __init__(self, graph, planner_factory, discover_bot="bot1", runner=None):
        self._case_planner_factory = planner_factory
        self._case_discover_bot = discover_bot
        self._case_runner = runner
        super().__init__(graph)

    def _build_planner(self):
        from agentclaw.community.core.task.task_plan.planner import TaskPlanner
        p = TaskPlanner(self._graph)
        p.set_strategies([_StubPlanningStrategy(self._case_planner_factory)])
        return p

    def _build_dispatcher(self):
        from agentclaw.community.core.task.task_dispatch.dispatcher import TaskDispatcher
        d = TaskDispatcher(self._graph)
        d.set_strategies([_StubDispatchStrategy(self._case_discover_bot)])
        return d

    def _build_runner(self):
        return self._case_runner or StubRunner()


class _CaseTaskService(TaskService):
    """测试用 facade:覆写 _build_centralized_adapter 返回 _CaseEngine(注入 stub 策略/投递;模拟 corp)。"""
    def __init__(self, graph, planner_factory=None, discover_bot="bot1", runner=None, harness=None,
                 task_id_provider=None):
        self._case_planner_factory = planner_factory or (lambda g: [])
        self._case_discover_bot = discover_bot
        self._case_runner = runner
        super().__init__(graph, harness=harness, task_id_provider=task_id_provider)

    def _build_centralized_adapter(self, *, bot=None, bcs=None, discover=None) -> CentralizedExecutionAdapter:
        # case 测试覆写:注入 stub 策略/投递的 _CaseEngine(忽略传入端口)
        return _CaseEngine(
            self._graph,
            self._case_planner_factory,
            self._case_discover_bot,
            self._case_runner,
        )


def _build_facade(svc=None, *, decomposer=None, discover=None, runner=None,
                  harness=None, verify=None, bbs=None, task_id_provider=None) -> tuple:
    """兼容旧调用签名(verify/bbs 参数已废弃,忽略);返回 (facade, svc, planner, dispatcher, discover, runner)。"""
    from agentclaw.community.core.task.task_context.task_graph_service import TaskGraphService
    svc = svc or TaskGraphService()
    factory = None
    if decomposer is not None:
        # decomposer 为 lambda g: [...] 时直接当 factory(_StubPlanningStrategy 内部包成 PlanResult)
        if callable(decomposer) and not hasattr(decomposer, "apply"):
            factory = decomposer
        elif hasattr(decomposer, "_factory"):
            factory = decomposer._factory
    facade = _CaseTaskService(
        svc, planner_factory=factory,
        discover_bot=getattr(discover, "bot_id", "bot1") if discover else "bot1",
        runner=runner, harness=harness,
        task_id_provider=task_id_provider or (lambda: "t1"),
    )
    return facade, svc, None, None, discover, facade._centralized_adapter._runner


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)

def _exec(facade, request):
    """execute(fire-and-forget)→drain_background 等首帧落定(测试确定性 seam)。"""
    async def _go():
        r = await facade.execute(request)
        await facade.drain_background()
        return r
    return _run(_go())

# ===== composition root / protocol =====
class TestProtocolConformance:
    def test_implements_protocol(self):
        facade, *_ = _build_facade()
        assert isinstance(facade, TaskServiceProtocol)


# ===== execute =====
class TestExecute:
    def test_execute_first_frame(self):
        facade, svc, *__, runner = _build_facade(decomposer=lambda g: [_child("c1"), _child("c2")])
        result = _exec(facade, _task_info_request())
        assert result.task_id == "t1"
        assert result.success is True
        assert result.run_id is not None
        graph = svc.query_task_dashboard("t1")
        assert svc._get_node(graph, "t1").status == Status.PLANNING  # v4:父委托态
        assert svc._get_node(graph, "c1").status == Status.RUNNING
        assert svc._get_node(graph, "c2").status == Status.RUNNING
        assert len(runner.run_calls) == 1
        assert {n.node_id for n in runner.run_calls[0]} == {"c1", "c2"}

    def test_execute_no_plan_gap_closed_finishes(self):
        # Step2:plan[]+has_gap=F = 根 gap 闭(终验通过)→ 翻根 DONE + 图 DONE
        facade, svc, *_ = _build_facade(decomposer=lambda g: [])
        result = _exec(facade, _task_info_request())
        assert result.success is True
        graph = svc.query_task_dashboard("t1")
        assert svc._get_node(graph, "t1").status == Status.SUCCESS
        assert graph.status == Status.SUCCESS


# ===== get_task_dashboard =====
class TestGetDashboard:
    def test_returns_full_graph(self):
        facade, svc, *_ = _build_facade()
        _exec(facade, _task_info_request())
        g = facade.get_task_dashboard("t1")
        assert g.tasks[0].node_id == "t1"

    def test_subtree_projection(self):
        facade, svc, *_ = _build_facade(decomposer=lambda g: [_child("c1")])
        _exec(facade, _task_info_request())
        sub = facade.get_task_dashboard("t1", "c1")
        assert {n.node_id for n in sub.tasks} == {"c1"}

    def test_root_dashboard_runtime_backfills_missing_identity(self):
        from agentclaw.community.core.task.task_context.task_graph_service import TaskGraphService

        graph_service = TaskGraphService()
        facade, _, *_ = _build_facade(svc=graph_service)
        info = _task_info("t-dashboard")
        info.owner_bot_id = "owner-bot"
        info.owner_user_id = "owner-user"
        info.execution_config["main_session_id"] = "main-session"
        graph_service.initialize_graph(info)

        dashboard = facade.get_task_dashboard("t-dashboard")
        root = dashboard.tasks[0]

        assert root.run_info.run_mode == "single_bot"
        assert root.run_info.assignee == "owner-bot"
        assert root.run_info.extend_props["session_id"] == "main-session"
        assert root.run_info.extend_props["assignee_owner_id"] == "owner-user"
        assert root.run_info.end_time is None


# ===== callback =====
class TestCallback:
    def test_callback_property_is_tasklopcallback(self):
        facade, *_ = _build_facade()
        from agentclaw.community.core.task.task_runner.callback_adapter import TaskLoopCallback
        assert isinstance(facade.callback, TaskLoopCallback)

    def test_report_result_flips_node_via_callback(self):
        facade, svc, *_ = _build_facade(decomposer=lambda g: [_child("c1")])
        _exec(facade, _task_info_request())
        _run(facade.callback.report_result(TaskCallbackData(data={
            "loop_task_id": "t1::c1", "workflow_type": "single_bot", "workflow_id": 1, "instance_id": 9,
            "result": {"success": True, "data": "done"},
        })))
        graph = svc.query_task_dashboard("t1")
        assert svc._get_node(graph, "c1").status == Status.SUCCESS


# ===== harness wiring =====
class TestHarnessWiring:
    def test_execute_registers_with_harness(self):
        from agentclaw.community.core.task.task_harness.harness import TaskHarness
        from agentclaw.community.core.task.task_context.task_graph_service import TaskGraphService
        svc = TaskGraphService()
        harness = TaskHarness(svc)
        facade = _CaseTaskService(svc, planner_factory=lambda g: [_child("c1")], harness=harness,
                              task_id_provider=lambda: "t1")
        _exec(facade, _task_info_request())
        assert "t1" in harness._registered
        assert harness._on_harness_fn == facade._recovery.recover

    def test_relay_execute_registers_with_harness(self):
        from agentclaw.community.core.task.task_harness.harness import TaskHarness
        from agentclaw.community.core.task.task_context.task_graph_service import TaskGraphService

        svc = TaskGraphService()
        harness = TaskHarness(svc)
        facade = _CaseTaskService(
            svc, planner_factory=lambda g: [], harness=harness,
            task_id_provider=lambda: "t1",
        )
        facade._api_base_url = "http://example.invalid"

        request = replace(
            _task_info_request(),
            execution_config={
                "MAX_DEPTH": 3,
                "BBS_MAX_DEPTH": 3,
                "orchestration_mode": "relay",
            },
        )
        result = _exec(facade, request)

        assert result.extend_props["orchestration_mode"] == "relay"
        assert "root_execution_instruction" in result.extend_props
        relay_context = result.extend_props["relay_execution_context"]
        assert relay_context["task_id"] == "t1"
        assert relay_context["node_id"] == "t1"
        assert relay_context["relay_token"]
        assert relay_context["backend_url"] == "http://example.invalid"
        assert "relay_token=" in result.extend_props["root_execution_instruction"]
        assert "t1" in harness._registered

    def test_dashboard_cross_executor_app_owner_does_not_register_harness(self, monkeypatch):
        from types import SimpleNamespace

        from agentclaw.community.core.task.task_center import task_service_queries
        from agentclaw.community.core.task.task_harness.harness import TaskHarness
        from agentclaw.community.core.task.task_context.task_graph_service import TaskGraphService

        svc = TaskGraphService()
        harness = TaskHarness(svc)
        facade = _CaseTaskService(
            svc, planner_factory=lambda g: [_child("c1")], harness=harness,
            task_id_provider=lambda: "t1",
        )
        _exec(facade, _task_info_request())
        harness._registered.clear()
        facade._task_info_repo = SimpleNamespace(
            get=lambda task_id: SimpleNamespace(
                task_id=task_id, executor_app="agentclawengine"
            )
        )
        monkeypatch.setattr(
            task_service_queries, "get_current_executor_app", lambda: "agentclaw"
        )
        facade.get_task_dashboard("t1")

        assert "t1" not in harness._registered

    def test_dashboard_registers_task_for_harness_on_this_worker(self):
        from agentclaw.community.core.task.task_harness.harness import TaskHarness
        from agentclaw.community.core.task.task_context.task_graph_service import TaskGraphService

        svc = TaskGraphService()
        harness = TaskHarness(svc)
        facade = _CaseTaskService(
            svc, planner_factory=lambda g: [_child("c1")], harness=harness,
            task_id_provider=lambda: "t1",
        )
        _exec(facade, _task_info_request())
        harness._registered.clear()  # simulate a dashboard request on another worker

        facade.get_task_dashboard("t1")

        assert "t1" in harness._registered


# ===== V1/V2 回归:验收 100% 回投(无 verify port);BBS 投递归 runner(无 bbs market)=====
class TestAcceptanceViaReport:
    def test_root_terminal_pass_via_gap_closed(self):
        # 语义A:全子 DONE + plan[]→ gap 闭=终验通过 → 翻根 DONE + graph DONE(无需 owner bot 回投)
        from agentclaw.community.core.task.task_context.task_graph_service import TaskGraphService
        svc = TaskGraphService()
        # decomposer 首批产 c1,c1 DONE 后 plan[]→ gap 闭=终验通过 → 翻根 DONE
        facade = _CaseTaskService(svc, planner_factory=lambda g: [_child("c1")],
                              task_id_provider=lambda: "t1")
        _exec(facade, _task_info_request())
        _run(facade.callback.report_result(TaskCallbackData(data={
            "loop_task_id": "t1::c1", "workflow_type": "single_bot", "workflow_id": 1, "instance_id": 1,
            "result": {"success": True, "data": "x"},
        })))
        # c1 DONE → 根 plan[](无新子,去重空)→ gap 闭=终验通过 → 翻根 DONE + graph DONE
        graph = svc.query_task_dashboard("t1")
        assert svc._get_node(graph, "t1").status == Status.SUCCESS
        assert graph.status == Status.SUCCESS


class TestBbsEscalationNoMarket:
    def test_bbs_escalation_marks_bbs_mode_no_market_publish(self):
        # V2:升 BBS 只标 bbs_mode,无 bbs market publish
        from agentclaw.community.core.task.task_context.task_graph_service import TaskGraphService
        svc = TaskGraphService()
        facade = _CaseTaskService(svc, planner_factory=lambda g: [_child("c1", "t3")],
                                  task_id_provider=lambda: "t3")
        _exec(facade, _task_info_request("t3", max_depth=1))
        _run(facade.callback.report_result(TaskCallbackData(data={
            "loop_task_id": "t3::c1", "workflow_type": "single_bot", "workflow_id": 1, "instance_id": 1,
            "result": {"success": False, "fail_detail": "缺x"},
        })))
        graph = svc.query_task_dashboard("t3")
        # 动态任务验收 FAIL→节点 HUNG，并进入 BBS 恢复态。
        _c1 = svc._get_node(graph, "c1")
        assert _c1.status == Status.HUNG
        assert _c1.run_info.acceptance_result is not None
        assert _c1.run_info.acceptance_result.verdict == AcceptanceVerdict.FAILED  # verdict 不改


class TestLegacyIdentityCompatibility:
    def test_dashboard_uses_initiator_for_legacy_bare_bot_owner(self):
        from agentclaw.community.core.task.task_context.task_graph_service import TaskGraphService

        class BotService:
            def get_bot_by_id(self, bot_id):
                raise AssertionError("legacy bare identity must not trigger Bot lookup")

        graph_service = TaskGraphService()
        facade = TaskService(graph_service, bot_service=BotService())
        info = _task_info("legacy-dashboard")
        info.owner_bot_id = "legacy-bot"
        info.owner_user_id = "146836"
        info.execution_config["orchestration_mode"] = "relay"
        graph_service.initialize_graph(info)
        graph_service._graphs["legacy-dashboard"].tasks[0].run_info.extend_props.pop(
            "assignee_owner_id"
        )

        dashboard = facade.get_task_dashboard("legacy-dashboard")
        root = dashboard.tasks[0]
        assert root.run_info.assignee == "legacy-bot"
        assert root.run_info.extend_props["assignee_owner_id"] == "146836"

    def test_task_list_uses_initiator_for_legacy_bare_bot_owner(self):
        from agentclaw.community.core.task.repository.types import TaskInfoRecord

        class BotService:
            def get_bot_by_id(self, bot_id):
                raise AssertionError("legacy bare identity must not trigger Bot lookup")

        facade = TaskService(None, bot_service=BotService())
        record = TaskInfoRecord(
            id=1,
            task_id="legacy-list",
            source_type="bot",
            owner_user_id="146836",
            owner_bot_id="legacy-bot",
            execution_config={},
            task_spec={},
            status=Status.PENDING,
        )

        record = replace(record, owner_user_name=None)
        result = facade._enrich_task_owner_display([record])[0]

        assert result.owner_bot_id == "legacy-bot"
        assert result.owner_user_id == "146836"

    def test_task_list_enriches_owner_bot_entity_anchor(self):
        from agentclaw.community.core.task.repository.types import TaskInfoRecord

        class BotService:
            def list_bots_by_owner_bot_pairs(self, *, pairs, page, page_size):
                # Transferred bot: current owner differs from the immutable
                # creation anchor. The list must surface the anchor, never
                # fabricate the entity from the owner column.
                assert list(pairs) == [("my-bot", "328947")]
                return {
                    "total": 1,
                    "items": [
                        {
                            "bot_id": "my-bot",
                            "owner_id": "328947",
                            "entity_id": "447147",
                            "bot_name": "已转交",
                        }
                    ],
                }

        facade = TaskService(None, bot_service=BotService())
        record = TaskInfoRecord(
            id=1,
            task_id="entity-anchor",
            source_type="bot",
            owner_user_id="328947",
            owner_bot_id="my-bot",
            execution_config={},
            task_spec={},
            status=Status.PENDING,
        )

        result = facade._enrich_task_owner_display([record])[0]

        assert result.owner_bot_entity_id == "447147"
        assert result.owner_bot_name == "已转交"

    def test_task_list_owner_bot_entity_anchor_stays_none_when_row_missing(self):
        from agentclaw.community.core.task.repository.types import TaskInfoRecord

        class BotService:
            def list_bots_by_owner_bot_pairs(self, *, pairs, page, page_size):
                # Bot row deleted / unresolvable: no anchor, no owner fake.
                return {"total": 0, "items": []}

        facade = TaskService(None, bot_service=BotService())
        record = TaskInfoRecord(
            id=2,
            task_id="no-bot-row",
            source_type="bot",
            owner_user_id="328947",
            owner_bot_id="my-bot",
            execution_config={},
            task_spec={},
            status=Status.PENDING,
        )

        result = facade._enrich_task_owner_display([record])[0]

        assert result.owner_bot_entity_id is None


class TestZeroCase:
    def test_no_node_name_literals(self):
        import agentclaw.community.core.task.task_center.task_service as m
        src = open(m.__file__).read()
        forbidden = ["N_overview", "N_market", "N_aggregate", "N_verify", "N_report", "N_practice", "n_root", "dim_"]
        hits = [f for f in forbidden if f in src]
        assert hits == [], f"task_service 出现写死节点名: {hits}"

    def test_no_node_name_literals_harness(self):
        import agentclaw.community.core.task.task_harness.harness as m
        src = open(m.__file__).read()
        forbidden = ["N_overview", "N_market", "N_aggregate", "N_verify", "N_report", "N_practice", "n_root", "dim_"]
        hits = [f for f in forbidden if f in src]
        assert hits == [], f"harness 出现写死节点名: {hits}"


class TestHarnessStartupRecovery:
    def test_startup_registers_durable_running_relay_tasks(self, monkeypatch):
        from contextlib import contextmanager

        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from sqlalchemy.pool import StaticPool

        from agentclaw.community.core.base import Base
        import agentclaw.community.core.task.repository.models  # noqa: F401
        from agentclaw.community.core.repository.implementations.task import task_info_repository
        from agentclaw.community.core.task.repository.types import TaskInfoRecord
        from agentclaw.community.core.task.task_harness.harness import TaskHarness
        from agentclaw.community.core.task.task_context.task_graph_service import (
            TaskGraphService,
        )

        def _record(task_id: str, status: Status) -> TaskInfoRecord:
            return TaskInfoRecord(
                id=0,
                task_id=task_id,
                source_type="bot",
                owner_user_id="U-1",
                owner_bot_id="B-1",
                execution_config={"orchestration_mode": "relay"},
                task_spec={"metadata": {"task_id": task_id}},
                status=status,
                env="pre",
                executor_app="agentclawengine",
            )

        monkeypatch.setattr(task_info_repository, "get_current_env", lambda: "pre")
        monkeypatch.setattr(
            task_info_repository,
            "get_current_executor_app",
            lambda: "agentclawengine",
        )

        engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        session_factory = sessionmaker(bind=engine, autoflush=False)

        class _Database:
            @contextmanager
            def orm_session(self):
                session = session_factory()
                try:
                    yield session
                    session.commit()
                except Exception:
                    session.rollback()
                    raise
                finally:
                    session.close()

        repo = task_info_repository.TaskInfoRepository(_Database())
        repo.insert(_record("T-RESTART-RUNNING", Status.RUNNING))
        repo.insert(replace(
            _record("T-RESTART-CENTRALIZED", Status.RUNNING),
            execution_config={"orchestration_mode": "centralized"},
        ))

        import agentclaw.community.core.repository.implementations.task.task_graph_repository as graph_repo_module
        monkeypatch.setattr(graph_repo_module, "get_current_env", lambda: "pre")
        monkeypatch.setattr(
            graph_repo_module,
            "get_current_executor_app",
            lambda: "agentclawengine",
        )
        lease_repo = graph_repo_module.TaskGraphRepository(_Database())

        graph = TaskGraphService()
        harness = TaskHarness(graph)
        monkeypatch.setattr(harness, "run_poll_loop", lambda: None)
        TaskService(
            graph,
            harness=harness,
            task_info_repo=repo,
            task_id_provider=lambda: "T-NEXT",
            delivery_intents=lease_repo,
        )

        second_harness = TaskHarness(TaskGraphService())
        monkeypatch.setattr(second_harness, "run_poll_loop", lambda: None)
        TaskService(
            TaskGraphService(),
            harness=second_harness,
            task_info_repo=repo,
            task_id_provider=lambda: "T-NEXT",
            delivery_intents=lease_repo,
        )

        assert "T-RESTART-RUNNING" in harness._registered
        assert "T-RESTART-RUNNING" not in second_harness._registered
        assert "T-RESTART-CENTRALIZED" not in harness._registered
        assert "T-RESTART-CENTRALIZED" not in second_harness._registered

    def test_registration_lease_heartbeat_renews_until_ownership_lost(self):
        from agentclaw.community.core.task.task_center.task_service_support import (
            HarnessLeaseCoordinator,
        )

        class _Harnes:
            def __init__(self):
                self.registered = {"task-1"}

            def unregister(self, task_id):
                self.registered.discard(task_id)

        class _TaskInfoRepo:
            def __init__(self, record):
                self.record = record

            def get(self, task_id):
                return self.record

        class _LeaseRepo:
            def __init__(self):
                self.calls = []
                self.released = []
                self.renew = True
                self.owner = "worker-1"

            def heartbeat(self, task_id, *, instance_id, lease_seconds):
                self.calls.append((task_id, instance_id, lease_seconds))
                if not self.renew:
                    self.owner = None
                    return False
                return self.owner == instance_id

            def release_lease(self, task_id, *, instance_id):
                if self.owner != instance_id:
                    return False
                self.released.append((task_id, instance_id))
                return True

        harness = _Harnes()
        lease_repo = _LeaseRepo()
        record = replace(_scoped_task("task-1", "U-1"), status=Status.RUNNING)
        keeper = HarnessLeaseCoordinator(
            harness=harness,
            task_info_repo=_TaskInfoRepo(record),
            lease_repo=lease_repo,
            owner_id="worker-1",
            task_ids=["task-1"],
        )

        keeper.heartbeat_once()
        assert harness.registered == {"task-1"}
        assert lease_repo.calls == [("task-1", "worker-1", 300)]

        lease_repo.renew = False
        keeper.heartbeat_once()
        assert harness.registered == set()
        assert lease_repo.released == []

        from dataclasses import replace as replace_record
        lease_repo.renew = True
        lease_repo.owner = "worker-1"
        keeper._task_info_repo = _TaskInfoRepo(
            replace_record(record, status=Status.SUCCESS)
        )
        keeper._task_ids = ["task-1"]
        harness.registered = {"task-1"}
        keeper.heartbeat_once()
        assert harness.registered == set()
        assert lease_repo.released == [("task-1", "worker-1")]

    def test_registration_lease_allows_only_one_worker_owner(self):
        from agentclaw.community.core.task.task_center.task_service_support import (
            HarnessLeaseCoordinator,
        )

        class _Harness:
            def __init__(self):
                self.registered = set()

            def register(self, task_id):
                self.registered.add(task_id)

            def unregister(self, task_id):
                self.registered.discard(task_id)

        class _TaskInfoRepo:
            def get(self, task_id):
                return _scoped_task(task_id, "U-1")

        class _LeaseRepo:
            def __init__(self):
                self.owner = None
                self.renew = True

            def acquire_lease(self, task_id, *, instance_id, lease_seconds):
                if self.owner is not None and self.renew:
                    return False
                self.owner = instance_id
                return True

            def heartbeat(self, task_id, *, instance_id, lease_seconds):
                if not self.renew:
                    self.owner = None
                    return False
                return self.owner == instance_id

            def release_lease(self, task_id, *, instance_id):
                if self.owner != instance_id:
                    return False
                self.owner = None
                return True

        first_harness = _Harness()
        second_harness = _Harness()
        lease_repo = _LeaseRepo()
        first = HarnessLeaseCoordinator(
            harness=first_harness,
            task_info_repo=_TaskInfoRepo(),
            lease_repo=lease_repo,
            owner_id="worker-1",
        )
        second = HarnessLeaseCoordinator(
            harness=second_harness,
            task_info_repo=_TaskInfoRepo(),
            lease_repo=lease_repo,
            owner_id="worker-2",
        )

        assert first.register("task-1") is True
        assert second.register("task-1") is False
        assert first_harness.registered == {"task-1"}
        assert second_harness.registered == set()

        lease_repo.renew = False
        first.heartbeat_once()

        assert first_harness.registered == set()

        assert second.register("task-1") is True
        assert second_harness.registered == {"task-1"}

    def test_dashboard_registration_uses_persistent_lease_owner(self, monkeypatch):
        from types import SimpleNamespace

        from agentclaw.community.core.task.task_center import task_service_queries
        from agentclaw.community.core.task.task_context.task_graph_service import (
            TaskGraphService,
        )
        from agentclaw.community.core.task.task_harness.harness import TaskHarness

        class _LeaseCoordinator:
            def __init__(self):
                self.registered = set()

            def register(self, task_id):
                return task_id in self.registered

        svc = TaskGraphService()
        harness = TaskHarness(svc)
        facade = _CaseTaskService(
            svc,
            planner_factory=lambda g: [_child("c1")],
            harness=harness,
            task_id_provider=lambda: "t1",
        )
        _exec(facade, _task_info_request())
        harness._registered.clear()
        facade._task_info_repo = SimpleNamespace(
            get=lambda task_id: SimpleNamespace(executor_app="owned-app")
        )
        facade._harness_registry = _LeaseCoordinator()
        monkeypatch.setattr(
            task_service_queries, "get_current_executor_app", lambda: "owned-app"
        )

        facade.get_task_dashboard("t1")

        assert "t1" not in harness._registered
