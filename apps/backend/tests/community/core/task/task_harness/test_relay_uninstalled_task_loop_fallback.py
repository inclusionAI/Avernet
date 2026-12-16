from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from agentclaw.community.core.task.domain.models import (
    AcceptanceCriteria,
    Context,
    Goal,
    NodeAction,
    RuntimeInfo,
    Status,
    TaskInfo,
    TaskNode,
    TaskNodePatch,
    TaskSpec,
)
from agentclaw.community.core.task.task_center.task_service_delivery import (
    _apply_task_loop_skill_availability,
)
from agentclaw.community.core.task.task_context.task_graph_service import (
    TaskGraphService,
)
from agentclaw.community.core.task.task_harness.harness import TaskHarness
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
