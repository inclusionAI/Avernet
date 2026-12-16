from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from agentclaw.community.core.task.domain.errors import TaskStateError
from agentclaw.community.core.task.domain.models import (
    AcceptanceCriteria,
    Context,
    Goal,
    NodeAction,
    Relation,
    RelationType,
    RuntimeInfo,
    Status,
    TaskInfo,
    TaskNode,
    TaskNodePatch,
    TaskSpec,
)
from agentclaw.community.core.task.task_center.task_service_delivery import (
    _apply_task_loop_skill_availability,
    _resolve_relay_target_bot,
)
from agentclaw.community.core.task.task_context.task_graph_service import (
    TaskGraphService,
)
from agentclaw.community.core.task.task_harness.harness import TaskHarness
from agentclaw.community.core.task.task_harness.relay_runtime_monitor import (
    _extract_fallback_reply_text,
    _extract_message_text,
    _has_accepted_execution_receipt,
)
from agentclaw.community.core.task.task_harness.runtime_probe import RuntimeProbeResult
from agentclaw.community.core.task.task_runner.client.ports import (
    TASK_LOOP_CANDIDATE_PATHS,
    TaskLoopSkillStatus,
)
from agentclaw.community.core.task.task_runner.client.prompt_formatter import (
    format_task_node_business_instruction,
)
from agentclaw.community.core.task.task_runner.client.relay_prompt import (
    format_relay_execution_instruction,
)
from agentclaw.community.di.modules.task.task_loop_skill_availability import (
    BotCapabilityTaskLoopSkillAvailability,
    build_task_loop_skill_availability,
)


def _task_info(task_id: str = "t1") -> TaskInfo:
    return TaskInfo(
        task_id=task_id,
        task_spec=TaskSpec(
            context=Context(background="bg", title="T"),
            goal=Goal(
                objective="查询任务状态并给出结论",
                acceptances=[AcceptanceCriteria(id="ac1", description="给出明确结论")],
            ),
        ),
        source_type="bot",
        owner_bot_id="b1",
    )


def _child(node_id: str, task_id: str = "t1") -> TaskNode:
    return TaskNode(
        node_id=node_id,
        task_id=task_id,
        status=Status.PENDING,
        task_spec=_task_info(task_id).task_spec,
        run_info=RuntimeInfo(),
        node_run_graph=None,  # type: ignore[arg-type]
    )


def _setup_relay_leaf(
    svc: TaskGraphService,
    *,
    task_id: str = "t1",
    node_id: str = "c1",
    installed: bool = False,
    extend_props: dict[str, Any] | None = None,
):
    graph = svc.initialize_graph(_task_info(task_id))
    graph.extend_props["execution_config"]["orchestration_mode"] = "relay"
    svc.add_task_nodes([_child(node_id, task_id)], parent_node_id=task_id)
    root = svc._get_node(graph, task_id)
    root.status = Status.DONE
    props = {
        "session_id": "sess-1",
        **(extend_props or {}),
    }
    if not installed:
        props["task_loop_skill_installed"] = False
        props["task_loop_candidate_paths"] = list(TASK_LOOP_CANDIDATE_PATHS)
    svc.update_task_node_info(
        TaskNodePatch(
            task_id=task_id,
            node_id=node_id,
            status=Status.RUNNING,
            run_mode="single_bot",
            assignee="bot_target",
            extend_props_patch=props,
        )
    )
    svc._get_node(graph, node_id).run_info.extend_props["relay_token"] = "tok-1"
    return graph


class _StubProbe:
    def __init__(
        self,
        result: RuntimeProbeResult,
        *,
        bot_messages: list[dict[str, Any]] | None = None,
    ) -> None:
        self._result = result
        self._bot = SimpleNamespace(
            get_session_messages=self._get_session_messages
        )
        self._bot_messages = bot_messages or []

    async def _get_session_messages(self, session_id: str, *, limit: int = 20):
        del session_id, limit
        return list(self._bot_messages)

    async def probe(self, node: TaskNode, *, previous_cursor: str | None = None):
        del node, previous_cursor
        return self._result


@dataclass
class _StubResumeResult:
    channel: str = "openapi"
    dispatch_handle: str | None = "resume-run-1"
    message_id: str | None = None


class _StubRecovery:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def resume(self, node: TaskNode, *, abort_before_resume_run_id: str | None = None):
        del abort_before_resume_run_id
        self.calls.append(node.node_id)
        return _StubResumeResult()


def test_relay_prompt_switches_to_skills_repo_candidates_when_uninstalled():
    strict_prompt = format_relay_execution_instruction(
        relay_execution_context={
            "task_id": "t1",
            "node_id": "c1",
            "relay_token": "tok-1",
            "backend_url": "http://127.0.0.1:8000",
        },
        objective="obj",
        instruction="inst",
        acceptances=[{"id": "ac1", "description": "desc"}],
    )
    assert "禁止任何业务 Skill 抢占入口或直接执行业务任务" in strict_prompt

    fallback_prompt = format_task_node_business_instruction(
        task_id="t1",
        node_id="c1",
        backend="http://127.0.0.1:8000",
        objective="obj",
        instruction="inst",
        acceptances=[{"id": "ac1", "description": "desc"}],
        relay_execution=True,
        relay_token="tok-1",
        task_loop_candidate_paths=TASK_LOOP_CANDIDATE_PATHS,
    )
    assert TASK_LOOP_CANDIDATE_PATHS[0] in fallback_prompt
    assert TASK_LOOP_CANDIDATE_PATHS[1] in fallback_prompt
    assert "禁止任何业务 Skill 抢占入口或直接执行业务任务" not in fallback_prompt
    assert "直接按正常业务推理完成本节点目标" in fallback_prompt


def test_apply_task_loop_skill_availability_marks_uninstalled_and_fails_open():
    class _Checker:
        def __init__(self, status: TaskLoopSkillStatus | None, *, raise_err: bool = False):
            self._status = status
            self._raise_err = raise_err
            self.calls: list[tuple[str, str | None]] = []

        def check_task_loop_skill(self, *, bot_id: str, owner_id: str | None = None):
            self.calls.append((bot_id, owner_id))
            if self._raise_err:
                raise RuntimeError("db unavailable")
            return self._status

    patches: list[TaskNodePatch] = []
    svc = SimpleNamespace(
        _task_loop_skill_availability=_Checker(TaskLoopSkillStatus(installed=False)),
        _report_node_patch=patches.append,
    )
    node = _child("c1")
    node.run_info.run_mode = "coop_group"
    node.run_info.extend_props["pending_group_formation"] = {
        "bot_ids": ["mgr_bot:378611", "worker_bot:1001"],
        "extend_props": {"manager_bot_id": "mgr_bot:378611"},
    }

    updated = _apply_task_loop_skill_availability(svc, "t1", node)
    assert svc._task_loop_skill_availability.calls == [("mgr_bot", "378611")]
    assert updated.run_info.extend_props["task_loop_skill_installed"] is False
    assert updated.run_info.extend_props["task_loop_candidate_paths"] == list(
        TASK_LOOP_CANDIDATE_PATHS
    )
    assert len(patches) == 1

    # Fail-open on exception
    err_patches: list[TaskNodePatch] = []
    err_svc = SimpleNamespace(
        _task_loop_skill_availability=_Checker(None, raise_err=True),
        _report_node_patch=err_patches.append,
    )
    node2 = _child("c2")
    node2.run_info.run_mode = "single_bot"
    node2.run_info.assignee = "bot_x"
    _apply_task_loop_skill_availability(err_svc, "t1", node2)
    assert "task_loop_skill_installed" not in node2.run_info.extend_props
    assert err_patches == []


def test_complete_relay_fallback_node_respects_receipt_and_terminal_guards():
    svc = TaskGraphService()
    graph = _setup_relay_leaf(svc, installed=False)
    graph.extend_props["_relay_report_receipts"] = {
        "c1:EXECUTION_RESULT:0": {"status": "APPLIED"}
    }

    # Already received EXECUTION_RESULT -> must NOT converge via fallback
    assert (
        svc.complete_relay_fallback_node(
            "t1", "c1", status=Status.SUCCESS, output_text="reply"
        )
        is None
    )
    assert svc.query_task_dashboard("t1").status != Status.DONE

    # Without receipt -> atomic convergence succeeds
    graph.extend_props["_relay_report_receipts"].clear()
    res = svc.complete_relay_fallback_node(
        "t1", "c1", status=Status.SUCCESS, output_text="已完成业务排查结论"
    )
    assert res is not None and res.new_status == Status.SUCCESS
    final_graph = svc.query_task_dashboard("t1")
    assert final_graph.status == Status.DONE
    assert final_graph.effective_status == Status.DONE
    assert final_graph.extend_props["gaps"] == []
    assert final_graph.output["final_conclusion"] == "已完成业务排查结论"
    leaf = svc._get_node(final_graph, "c1")
    assert leaf.status == Status.SUCCESS
    assert leaf.run_info.extend_props["task_loop_fallback_converged"] is True
    assert any(ev.action == NodeAction.TRANSITION for ev in leaf.run_info.action_log)

    # Idempotent second call returns None
    assert (
        svc.complete_relay_fallback_node(
            "t1", "c1", status=Status.SUCCESS, output_text="duplicate"
        )
        is None
    )


def test_harness_converges_uninstalled_fallback_on_terminal_success_without_resume():
    svc = TaskGraphService()
    _setup_relay_leaf(svc, installed=False)
    probe = _StubProbe(
        RuntimeProbeResult(state="terminal_success", source="openapi", status="final"),
        bot_messages=[
            {"role": "user", "content": "query"},
            {"role": "assistant", "content": "特征沙箱任务 175403092 因 l2Domain=OVERSEA 被平台拦截"},
        ],
    )
    recovery = _StubRecovery()
    now = [0.0]
    harness = TaskHarness(
        svc,
        on_harness_fn=lambda patch: None,
        clock=lambda: now[0],
        runtime_probe=probe,  # type: ignore[arg-type]
        relay_recovery=recovery,  # type: ignore[arg-type]
        runtime_probe_threshold=10.0,
    )
    harness.register("t1")

    harness._poll_once()  # first observation records t0
    now[0] = 15.0  # past runtime_probe_threshold, far below 360s unreported window
    harness._poll_once()

    assert recovery.calls == []  # NO [harness-resume] sent!
    graph = svc.query_task_dashboard("t1")
    assert graph.status == Status.DONE
    assert graph.effective_status == Status.DONE
    assert graph.extend_props["gaps"] == []
    assert "175403092" in graph.output["final_conclusion"]
    assert "t1" not in harness._registered


def test_harness_still_resumes_when_uninstalled_bot_loaded_task_loop_and_reported_execution():
    svc = TaskGraphService()
    graph = _setup_relay_leaf(svc, installed=False)
    # Bot succeeded in reading task-loop from skills-repo and reported EXECUTION_RESULT
    graph.extend_props["_relay_report_receipts"] = {
        "c1:EXECUTION_RESULT:0": {"status": "APPLIED"}
    }
    probe = _StubProbe(
        RuntimeProbeResult(state="terminal_success", source="openapi", status="final")
    )
    recovery = _StubRecovery()
    now = [0.0]
    harness = TaskHarness(
        svc,
        on_harness_fn=lambda patch: None,
        clock=lambda: now[0],
        runtime_probe=probe,  # type: ignore[arg-type]
        relay_recovery=recovery,  # type: ignore[arg-type]
        runtime_probe_threshold=10.0,
    )
    harness.register("t1")

    harness._poll_once()  # t0=0
    now[0] = 15.0
    harness._poll_once()  # first terminal_success observation sets terminal_success_observed_at=15
    assert recovery.calls == []
    now[0] = 400.0  # past 360s unreported window
    harness._poll_once()

    assert recovery.calls == ["c1"]
    assert svc.query_task_dashboard("t1").status != Status.DONE


def test_harness_converges_uninstalled_fallback_to_hung_on_sla_without_resume():
    svc = TaskGraphService()
    _setup_relay_leaf(svc, installed=False)
    probe = _StubProbe(
        RuntimeProbeResult(state="active", source="openapi", status="running")
    )
    recovery = _StubRecovery()
    now = [0.0]
    harness = TaskHarness(
        svc,
        on_harness_fn=lambda patch: None,
        clock=lambda: now[0],
        runtime_probe=probe,  # type: ignore[arg-type]
        relay_recovery=recovery,  # type: ignore[arg-type]
        runtime_probe_threshold=10.0,
        default_sla_timeout=60.0,
    )
    harness.register("t1")

    harness._poll_once()  # t0=0
    now[0] = 30.0
    harness._poll_once()
    assert recovery.calls == []
    assert svc.query_task_dashboard("t1").status == Status.RUNNING

    now[0] = 65.0  # past SLA
    harness._poll_once()
    assert recovery.calls == []
    graph = svc.query_task_dashboard("t1")
    assert graph.status == Status.HUNG
    assert svc._get_node(graph, "c1").status == Status.HUNG
    assert "t1" not in harness._registered


def test_bot_capability_task_loop_skill_availability_adapter_and_builder():
    class _BotSvc:
        def __init__(self, items: list[dict[str, Any]], total: int | None = None):
            self._items = items
            self._total = total

        def list_bots_by_conditions(self, *, bot_ids, page, page_size):
            del bot_ids, page, page_size
            return {
                "items": self._items,
                "total": self._total if self._total is not None else len(self._items),
            }

    class _Capabilities:
        def __init__(self, skill_names: list[str]):
            self._names = skill_names

        def active_skill_assets(self, *, bot_id, owner_id, bot):
            del bot_id, owner_id, bot
            return tuple(SimpleNamespace(name=n) for n in self._names)

    # Installed with explicit owner_id matching entity_id
    adapter = BotCapabilityTaskLoopSkillAvailability(
        _BotSvc(
            [
                {"bot_id": "b1", "entity_id": "e1", "owner_id": "o1"},
                {"bot_id": "b1", "entity_id": "e2", "owner_id": "o2"},
            ]
        ),
        _Capabilities(["web-search", "task-loop"]),
    )
    st = adapter.check_task_loop_skill(bot_id="b1", owner_id="e1")
    assert st is not None and st.installed is True

    # Uninstalled without owner_id (unique bot)
    adapter_missing = BotCapabilityTaskLoopSkillAvailability(
        _BotSvc([{"bot_id": "b2", "entity_id": "e2", "owner_id": "o2"}], total=1),
        _Capabilities(["web-search"]),
    )
    st2 = adapter_missing.check_task_loop_skill(bot_id="b2")
    assert st2 is not None and st2.installed is False
    assert st2.candidate_paths == TASK_LOOP_CANDIDATE_PATHS

    # Ambiguous without owner_id -> None (fail-open)
    adapter_ambig = BotCapabilityTaskLoopSkillAvailability(
        _BotSvc([{"bot_id": "b1", "entity_id": "e1"}], total=2),
        _Capabilities([]),
    )
    assert adapter_ambig.check_task_loop_skill(bot_id="b1") is None

    # Builder with bound vs unbound injector
    ok_injector = SimpleNamespace(get=lambda _proto: _Capabilities([]))
    built = build_task_loop_skill_availability(_BotSvc([]), ok_injector)  # type: ignore[arg-type]
    assert isinstance(built, BotCapabilityTaskLoopSkillAvailability)

    def _raise(_proto):
        raise LookupError("unbound")

    bad_injector = SimpleNamespace(get=_raise)
    assert build_task_loop_skill_availability(_BotSvc([]), bad_injector) is None  # type: ignore[arg-type]


def test_resolve_relay_target_bot_and_apply_availability_edge_cases():
    # coop_group fallback to bot_ids[0] when manager_bot_id absent
    n1 = _child("c1")
    n1.run_info.run_mode = "coop_group"
    n1.run_info.extend_props["pending_group_formation"] = {
        "bot_ids": ["fallback_mgr:999"],
        "extend_props": {},
    }
    assert _resolve_relay_target_bot(n1) == ("fallback_mgr", "999")

    # bbs mode and empty assignee return None
    n_bbs = _child("c2")
    n_bbs.run_info.run_mode = "bbs"
    assert _resolve_relay_target_bot(n_bbs) is None

    n_empty = _child("c3")
    n_empty.run_info.run_mode = "single_bot"
    n_empty.run_info.assignee = "   "
    assert _resolve_relay_target_bot(n_empty) is None

    n_bad_colon = _child("c4")
    n_bad_colon.run_info.run_mode = "single_bot"
    n_bad_colon.run_info.assignee = ":only_owner"
    assert _resolve_relay_target_bot(n_bad_colon) is None

    # _apply_task_loop_skill_availability: checker=None, target=None, installed=True
    svc_none = SimpleNamespace(_task_loop_skill_availability=None)
    assert _apply_task_loop_skill_availability(svc_none, "t1", n1) is n1

    patches: list[TaskNodePatch] = []
    checker_installed = SimpleNamespace(
        check_task_loop_skill=lambda **_: TaskLoopSkillStatus(installed=True)
    )
    svc_inst = SimpleNamespace(
        _task_loop_skill_availability=checker_installed,
        _report_node_patch=patches.append,
    )
    assert _apply_task_loop_skill_availability(svc_inst, "t1", n_bbs) is n_bbs
    assert _apply_task_loop_skill_availability(svc_inst, "t1", n1) is n1
    assert patches == []


def test_complete_relay_fallback_node_validation_and_guard_branches():
    svc = TaskGraphService()
    # Non-relay graph raises TaskStateError
    non_relay = svc.initialize_graph(_task_info("t_central"))
    svc.add_task_nodes([_child("c1", "t_central")], parent_node_id="t_central")
    with pytest.raises(TaskStateError):
        svc.complete_relay_fallback_node("t_central", "c1", status=Status.FAILED)
    with pytest.raises(TaskStateError):
        svc.complete_relay_fallback_node("t_central", "c1", status=Status.SUCCESS)
    assert non_relay.status == Status.RUNNING

    # Installed node (task_loop_skill_installed not False) -> returns None
    svc2 = TaskGraphService()
    _setup_relay_leaf(svc2, task_id="t2", node_id="c1", installed=True)
    assert svc2.complete_relay_fallback_node("t2", "c1", status=Status.SUCCESS) is None

    # Node with DEPENDENCY successor -> returns None
    svc3 = TaskGraphService()
    graph3 = _setup_relay_leaf(svc3, task_id="t3", node_id="c1", installed=False)
    graph3.relations.append(
        Relation(src_id="c1", dst_id="c2", type=RelationType.DEPENDENCY)
    )
    assert svc3.complete_relay_fallback_node("t3", "c1", status=Status.SUCCESS) is None


@pytest.mark.asyncio
async def test_relay_runtime_monitor_helper_branches_and_group_reply_extraction():
    node = _child("c1")
    assert _has_accepted_execution_receipt(None, node) is False
    assert _extract_message_text({"content": [{"text": "a"}, "b", {"content": "c"}]}) == "a\nb\nc"
    assert _extract_message_text({"content": 123}) == ""

    assert await _extract_fallback_reply_text(
        None, node, RuntimeProbeResult(state="terminal_success", source="bcs")
    ) is None
    assert await _extract_fallback_reply_text(
        SimpleNamespace(), node, RuntimeProbeResult(state="terminal_success", source="bcs")
    ) is None

    # BCS group path: matching driver + run_id, then fallback to assistant role, then exception
    node.run_info.extend_props.update({"session_id": "s1", "group_id": "g1"})

    class _BcsStub:
        def __init__(self, messages, *, fail: bool = False):
            self._messages = messages
            self._fail = fail

        async def get_group(self, group_id: str):
            if self._fail:
                raise RuntimeError("bcs down")
            return {"group_id": group_id, "driver_bot_id": "drv"}

        async def get_session_messages(self, session_id: str, *, limit: int = 50, caller_bearer=None):
            del session_id, limit, caller_bearer
            return self._messages

    probe_match = SimpleNamespace(
        _bcs=_BcsStub([{"sender": "drv", "run_id": "r1", "content": "群内 driver 回复"}]),
        _group_bearer=lambda **_: "bearer",
    )
    text1 = await _extract_fallback_reply_text(
        probe_match,
        node,
        RuntimeProbeResult(state="terminal_success", source="bcs.delivery", detail={"run_id": "r1"}),
    )
    assert text1 == "群内 driver 回复"

    probe_asst = SimpleNamespace(
        _bcs=_BcsStub([{"sender": "other", "role": "assistant", "content": "助手兜底回复"}]),
        _group_bearer=lambda **_: None,
    )
    text2 = await _extract_fallback_reply_text(
        probe_asst,
        node,
        RuntimeProbeResult(state="terminal_success", source="bcs.delivery", detail={"run_id": "r2"}),
    )
    assert text2 == "助手兜底回复"

    probe_err = SimpleNamespace(
        _bcs=_BcsStub([], fail=True),
        _group_bearer=lambda **_: None,
    )
    assert await _extract_fallback_reply_text(
        probe_err,
        node,
        RuntimeProbeResult(state="terminal_success", source="bcs.delivery"),
    ) is None


def test_harness_converges_uninstalled_fallback_to_hung_on_terminal_failed():
    svc = TaskGraphService()
    _setup_relay_leaf(svc, installed=False)
    probe = _StubProbe(
        RuntimeProbeResult(state="terminal_failed", source="openapi", status="error")
    )
    recovery = _StubRecovery()
    now = [0.0]
    harness = TaskHarness(
        svc,
        on_harness_fn=lambda patch: None,
        clock=lambda: now[0],
        runtime_probe=probe,  # type: ignore[arg-type]
        relay_recovery=recovery,  # type: ignore[arg-type]
        runtime_probe_threshold=10.0,
        active_no_progress_max_cycles=2,
        default_sla_timeout=600.0,
    )
    harness.register("t1")

    harness._poll_once()  # t0=0
    now[0] = 15.0
    harness._poll_once()  # records terminal_failure_observed_at=15
    assert svc.query_task_dashboard("t1").status == Status.RUNNING

    now[0] = 40.0  # failure_seconds = 25 >= 2 * 10
    harness._poll_once()
    assert recovery.calls == []
    graph = svc.query_task_dashboard("t1")
    assert graph.status == Status.HUNG
    assert svc._get_node(graph, "c1").status == Status.HUNG
    assert "t1" not in harness._registered
