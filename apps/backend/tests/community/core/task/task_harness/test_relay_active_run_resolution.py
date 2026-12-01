"""Same-session Relay resume must resolve a stale run from live runtime status."""

from __future__ import annotations

import pytest

from agentclaw.community.core.task.domain.models import (
    AcceptanceCriteria,
    Context,
    Goal,
    RuntimeInfo,
    Status,
    TaskInfo,
    TaskNode,
    TaskNodePatch,
    TaskSpec,
)
from agentclaw.community.core.task.task_context.task_graph_service import TaskGraphService
from agentclaw.community.core.task.task_harness.harness import TaskHarness
from agentclaw.community.core.task.task_harness.runtime_probe import RuntimeProbeResult


def _task_info() -> TaskInfo:
    return TaskInfo(
        task_id="t1",
        task_spec=TaskSpec(
            context=Context(background="bg", title="T"),
            goal=Goal(objective="o", acceptances=[AcceptanceCriteria(id="ac1", description="d")]),
        ), source_type="bot", owner_bot_id="b1",
    )


def _running_node(svc: TaskGraphService, graph) -> TaskNode:
    node = TaskNode(
        node_id="c1", task_id="t1", status=Status.PENDING,
        task_spec=_task_info().task_spec, run_info=RuntimeInfo(),
        node_run_graph=None,
    )
    svc.add_task_nodes([node], parent_node_id="t1")
    svc.update_task_node_info(TaskNodePatch(
        task_id="t1", node_id="c1", status=Status.RUNNING,
        run_mode="single_bot", assignee="bot1",
    ))
    return svc._get_node(graph, "c1")


class _Clock:
    def __init__(self) -> None:
        self.time = 0.0

    def __call__(self) -> float:
        return self.time

    def advance(self, seconds: float) -> None:
        self.time += seconds


class _Probe:
    async def probe(self, node, previous_cursor=None) -> RuntimeProbeResult:
        return RuntimeProbeResult(state="active")


class _Recovery:
    def __init__(self) -> None:
        self.abort_before_resume_run_ids: list[str | None] = []

    async def resume(self, node, *, resume_step=None, abort_before_resume_run_id=None):
        from agentclaw.community.core.task.task_harness.relay_session_recovery import (
            RelayResumeResult,
        )
        self.abort_before_resume_run_ids.append(abort_before_resume_run_id)
        return RelayResumeResult(
            channel="openapi_bot_session",
            session_id=node.run_info.extend_props["session_id"],
            dispatch_handle="r-resume",
        )


@pytest.mark.parametrize(
    ("run_props", "expected_abort_run_id"),
    [
        ({"run_id": "dispatch-run"}, "dispatch-run"),
        (
            {
                "run_id": "dispatch-run",
                "relay_harness_resume_run_id": "resume-run",
            },
            "resume-run",
        ),
        ({}, None),
    ],
)
def test_runtime_no_progress_uses_persisted_baas_run_before_resume(
    run_props, expected_abort_run_id,
):
    svc = TaskGraphService()
    graph = svc.initialize_graph(_task_info())
    graph.extend_props["execution_config"]["orchestration_mode"] = "relay"
    node = _running_node(svc, graph)
    node.run_info.extend_props["session_id"] = "s1"
    node.run_info.extend_props.update(run_props)

    clock = _Clock()
    recovery = _Recovery()
    harness = TaskHarness(
        svc, lambda patch: None, clock=clock, default_sla_timeout=1,
        runtime_probe=_Probe(), runtime_probe_threshold=1,
        relay_recovery=recovery, active_no_progress_max_cycles=3,
    )
    harness.register("t1")
    harness._poll_once()
    for _ in range(4):
        clock.advance(1)
        harness._poll_once()

    assert recovery.abort_before_resume_run_ids == [expected_abort_run_id]
    assert node.run_info.extend_props["relay_harness_resume_attempts"] == 1
