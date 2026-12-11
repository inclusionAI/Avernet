import copy
import types as _types

import pytest
from pydantic import ValidationError

from agentclaw.community.adapters.http.task.schemas import (
    ExecutionConfigDTO,
    RequestTaskSpecDTO,
    TaskCallbackRequest,
    TaskDispatchRequestDTO,
    TaskInfoRequestDTO,
    task_info_request_from_dto,
    TaskNodeCallbackRequest,
    _normalize_execution_config,
    execution_graph_to_product_status,
    op_result_to_dto,
    runtime_status_to_product_status,
    TaskSettingRequestDTO,
    TaskSettingStateDTO,
)
from agentclaw.community.core.task.domain.models import TaskOpResult
from agentclaw.community.adapters.http.task.schemas_node_context import (
    node_context_to_dto,
)
from agentclaw.community.adapters.http.task.schemas_relay_report import (
    TaskReportCommandDTO,
)
from agentclaw.community.adapters.http.task.schemas_relay_search import (
    TaskSearchRequestDTO,
)
from agentclaw.community.core.task.domain.models import (
    Context,
    Goal,
    TaskContext,
    TaskSpec,
)


def _base(**kw):
    d = dict(
        task_id="t1",
        workflow_source="bcn",
        workflow_id="w1",
        workflow_instance_id="i1",
        status="COMPLETED",
        is_success=True,
    )
    d.update(kw)
    return d


def test_task_callback_request_defaults():
    r = TaskCallbackRequest(**_base())
    assert r.goal is None and r.output is None and r.failed_info is None
    assert r.ext_info is None and r.loop_task_id is None


def test_node_callback_request_requires_node_id():
    with pytest.raises(ValidationError):
        TaskNodeCallbackRequest(**_base())  # 缺 node_id
    r = TaskNodeCallbackRequest(**_base(node_id="n1"))
    assert r.node_id == "n1"


def test_workflow_source_literal():
    with pytest.raises(ValidationError):
        TaskCallbackRequest(**_base(workflow_source="bbs"))


def test_required_fields_enforced():
    with pytest.raises(ValidationError):
        TaskCallbackRequest(task_id="t1", workflow_source="bcn")  # 缺必填


def test_execute_request_preserves_task_source_channel():
    request = task_info_request_from_dto(TaskInfoRequestDTO(
        task_spec=RequestTaskSpecDTO(),
        source_type="api",
        owner_user_id="user-1",
        owner_bot_id="bot-1",
        execution_config=ExecutionConfigDTO(
            task_type="dynamic",
            source_channel="dingtalk",
        ),
    ))

    assert request.source_type.value == "api"
    assert request.execution_config["source_channel"] == "dingtalk"


def test_execute_request_rejects_unknown_source_channel():
    with pytest.raises(ValidationError):
        ExecutionConfigDTO(task_type="dynamic", source_channel="sms")


def test_op_result_to_dto_returns_extend_props():
    dto = op_result_to_dto(
        TaskOpResult(
            task_id="t1",
            success=True,
            node_id="t1",
            run_id=1,
            extend_props={"group_id": "bcs_grp_1"},
        )
    )

    assert dto.extend_props == {"group_id": "bcs_grp_1"}
    assert dto.node_id == "t1"


def test_node_context_dto_does_not_expose_task_level_gaps() -> None:
    spec = TaskSpec(
        context=Context(title="目标"), goal=Goal(objective="完成", acceptances=[])
    )
    dto = node_context_to_dto(
        TaskContext(
            spec=spec,
            all_done_output=[],
            gaps=["legacy graph gap"],
            task_id="t1",
            node_id="n1",
            attempt=1,
            root_task_spec=spec,
            current_task_spec=spec,
        )
    )
    assert dto.task_id == "t1" and dto.node_id == "n1"
    assert dto.attempt == 1
    assert "gaps" not in dto.model_dump()


def test_node_context_dto_projects_runtime_actual_goal() -> None:
    spec = TaskSpec(
        context=Context(title="目标"), goal=Goal(objective="完成", acceptances=[])
    )
    actual_goal = Goal(objective="可承接目标", acceptances=[])
    dto = node_context_to_dto(
        TaskContext(
            spec=spec,
            all_done_output=[],
            gaps=[],
            task_id="t1",
            node_id="n1",
            root_task_spec=spec,
            current_task_spec=spec,
            actual_goal=actual_goal,
        )
    )
    assert dto.actual_goal is not None
    assert dto.actual_goal.objective == actual_goal.objective
    assert dto.capability_failure_reason is None

def test_node_context_dto_projects_used_executor_ids() -> None:
    spec = TaskSpec(
        context=Context(title="目标"), goal=Goal(objective="完成", acceptances=[])
    )
    dto = node_context_to_dto(
        TaskContext(
            spec=spec,
            all_done_output=[],
            gaps=[],
            task_id="t1",
            node_id="n1",
            root_task_spec=spec,
            current_task_spec=spec,
            used_executor_ids=["bot-1", "bot-2"],
        )
    )
    assert dto.used_executor_ids == ["bot-1", "bot-2"]


def test_node_context_dto_projects_reusable_facts() -> None:
    spec = TaskSpec(
        context=Context(title="目标"), goal=Goal(objective="完成", acceptances=[])
    )
    fact = {
        "subject": "uctcore:risk_profile_s6",
        "claim_type": "query_result",
        "value": {"status": "healthy"},
        "source_node_id": "n-previous",
    }
    dto = node_context_to_dto(
        TaskContext(
            spec=spec,
            all_done_output=[],
            gaps=[],
            task_id="t1",
            node_id="n1",
            root_task_spec=spec,
            current_task_spec=spec,
            reusable_facts=[fact],
        )
    )
    assert dto.reusable_facts == [fact]



_TRACE_ACTION_TYPES = {
    "EXECUTION_RESULT": [
        "S1_CONTEXT",
        "S2_GAPS",
        "S3_CAPABILITY",
        "S4A_EXECUTION",
        "S4B_REPORT",
    ],
    "PLAN_RESULT": [
        "S5A_REFRESH_GAPS",
        "S5B_PLAN_NEXT_NODE",
        "S5C_SEARCH_CANDIDATES",
        "S5D_SELECT_EXECUTOR",
        "S5E_REPORT_PLAN",
    ],
}


def _trace(event_type: str = "PLAN_RESULT") -> dict:
    return {
        "steps": [
            {
                "action_type": action_type,
                "action_input": f"{{\"step\":\"{action_type}\"}}",
                "action_result": f"{{\"status\":\"completed\",\"output\":\"{action_type} processed\"}}",
                "status_from": None,
                "status_to": None,
                "boost_reason": "ok",
                "error_msg": None,
            }
            for action_type in _TRACE_ACTION_TYPES[event_type]
        ]
    }


_TRACE = _trace()


def test_plan_report_dto_builds_one_unpersisted_node() -> None:
    command = TaskReportCommandDTO.model_validate(
        {
            "task_id": "t1",
            "node_id": "n1",
            "event_id": "e1",
            "relay_token": "generation-1",
            "event_type": "PLAN_RESULT",
            "event": {
                "task_spec": {
                    "context": {"title": "下一棒", "background": ""},
                    "goal": {"objective": "补齐验收", "acceptances": []},
                },
                "run_info": {"run_mode": "single_bot", "assignee": "bot-2"},
            },
            "trace": copy.deepcopy(_TRACE),
        }
    ).to_domain()
    assert command.event_id == "e1" and command.relay_token == "generation-1"
    assert command.event.node_id is None
    assert command.event.task_spec.goal.objective == "补齐验收"
    assert command.event.run_info.assignee == "bot-2"


def test_report_dto_requires_complete_trace() -> None:
    command = TaskReportCommandDTO.model_validate(
        {
            "task_id": "t1",
            "node_id": "n1",
            "event_id": "e1",
            "relay_token": "generation-1",
            "event_type": "PLAN_RESULT",
            "event": None,
            "final_conclusion": "业务整体结论：已完成验收事实汇总",
            "task_acceptance_result": {
                "verdict": "DONE",
                "done_items": ["acceptance-1"],
                "gap_items": [],
            },
            "trace": copy.deepcopy(_TRACE),
        }
    ).to_domain()

    assert command.trace is not None
    assert command.trace.steps[0].action_type == "S5A_REFRESH_GAPS"
    assert command.trace.steps[0].action_result == "{\"status\":\"completed\",\"output\":\"S5A_REFRESH_GAPS processed\"}"
    assert command.trace.steps[0].action_input == "{\"step\":\"S5A_REFRESH_GAPS\"}"
    assert command.trace.steps[0].status_from is None
    assert command.trace.steps[0].status_to is None


def test_report_trace_step_rejects_non_json_status_action_result() -> None:
    trace = _trace()
    trace["steps"][0]["action_result"] = "ready"

    with pytest.raises(ValidationError, match="JSON object containing the step output"):
        TaskReportCommandDTO.model_validate(
            {
                "task_id": "t1",
                "node_id": "n1",
                "event_id": "e1",
                "relay_token": "generation-1",
                "event_type": "PLAN_RESULT",
                "event": None,
                "task_acceptance_result": {
                    "verdict": "DONE",
                    "done_items": ["acceptance-1"],
                    "gap_items": [],
                },
                "trace": trace,
            }
        )


@pytest.mark.parametrize(
    ("action_result", "expected_error"),
    [
        ("ready", "JSON object containing the step output"),
        ("[]", "JSON object containing the step output"),
        ('{"output":"ready"}', "action_result.status must be a non-empty string"),
        ('{"status":"completed"}', "output fields in addition to status"),
    ],
)
def test_report_trace_step_requires_output_json_with_status(
    action_result: str, expected_error: str
) -> None:
    trace = _trace()
    trace["steps"][0]["action_result"] = action_result

    with pytest.raises(ValidationError, match=expected_error):
        TaskReportCommandDTO.model_validate(
            {
                "task_id": "t1",
                "node_id": "n1",
                "event_id": "e1",
                "relay_token": "generation-1",
                "event_type": "PLAN_RESULT",
                "event": None,
                "task_acceptance_result": {
                    "verdict": "DONE",
                    "done_items": ["acceptance-1"],
                    "gap_items": [],
                },
                "trace": trace,
            }
        )


def test_plan_report_dto_rejects_client_generated_node_id() -> None:
    with pytest.raises(ValidationError):
        TaskReportCommandDTO.model_validate(
            {
                "task_id": "t1",
                "node_id": "n1",
                "event_id": "e1",
                "relay_token": "generation-1",
                "event_type": "PLAN_RESULT",
                "trace": copy.deepcopy(_TRACE),
                "event": {
                    "node_id": "client-node",
                    "task_spec": {
                        "context": {"title": "下一棒"},
                        "goal": {"objective": "补齐验收"},
                    },
                    "run_info": {"run_mode": "single_bot", "assignee": "bot-2"},
                },
            }
        ).to_domain()


def _command_body() -> dict:
    return {
        "task_id": "t1",
        "node_id": "n1",
        "event_id": "e1",
        "relay_token": "generation-1",
        "event_type": "PLAN_RESULT",
        "event": None,
        "final_conclusion": "业务整体结论：已完成剩余验收并收口",
        "task_acceptance_result": {
            "verdict": "DONE",
            "done_items": ["acceptance-1"],
            "gap_items": [],
        },
        "trace": copy.deepcopy(_TRACE),
    }


def test_report_dto_trace_is_optional() -> None:
    """trace 缺失 -> domain 命令携带 trace=None,不做第二套必填协议。"""
    body = _command_body()
    del body["trace"]
    command = TaskReportCommandDTO.model_validate(body).to_domain()
    assert command.trace is None


def test_report_dto_requires_trace_steps() -> None:
    """trace.steps 为必填:缺失 → 错误明确指向 trace.steps。"""
    body = _command_body()
    body["trace"] = {}
    with pytest.raises(ValidationError) as excinfo:
        TaskReportCommandDTO.model_validate(body)
    assert any(
        err["loc"] == ("trace", "steps") and "Field required" in err["msg"]
        for err in excinfo.value.errors()
    ), excinfo.value.errors()


@pytest.mark.parametrize("missing_field", [
    "action_type", "action_input", "action_result",
    "status_from", "status_to", "boost_reason", "error_msg",
])
def test_report_dto_step_requires_all_seven_fields(missing_field) -> None:
    """每个 step 七字段全键必填(RELAY 上报契约);缺谁 422 错误就点名谁。"""
    body = _command_body()
    step = {k: v for k, v in body["trace"]["steps"][0].items() if k != missing_field}
    body["trace"]["steps"] = [step]
    with pytest.raises(ValidationError) as excinfo:
        TaskReportCommandDTO.model_validate(body)
    assert any(
        missing_field in str(err["loc"]) and "Field required" in err["msg"]
        for err in excinfo.value.errors()
    ), f"{missing_field} 缺失未被点名: {excinfo.value.errors()}"


def test_report_dto_accepts_step_code_action_type() -> None:
    """action_type 为 Bot 侧步骤码,并按 PLAN_RESULT 序列原样透传。"""
    body = _command_body()
    command = TaskReportCommandDTO.model_validate(body).to_domain()
    assert command.trace.steps[0].action_type == "S5A_REFRESH_GAPS"
    assert command.trace.steps[-1].action_type == "S5E_REPORT_PLAN"


def test_report_dto_requires_exact_trace_sequence() -> None:
    body = _command_body()
    body["trace"]["steps"].reverse()
    with pytest.raises(ValidationError) as excinfo:
        TaskReportCommandDTO.model_validate(body)
    assert "trace.steps must cover action types in order" in str(excinfo.value)

    body = _command_body()
    body["trace"]["steps"] = body["trace"]["steps"][:-1]
    with pytest.raises(ValidationError) as excinfo:
        TaskReportCommandDTO.model_validate(body)
    assert "trace.steps must cover action types in order" in str(excinfo.value)

    body = _command_body()
    body["trace"]["steps"] = [
        body["trace"]["steps"][0],
        {**body["trace"]["steps"][1], "action_type": "S5A_REFRESH_GAPS"},
    ]
    with pytest.raises(ValidationError) as excinfo:
        TaskReportCommandDTO.model_validate(body)
    assert "trace.steps must cover action types in order" in str(excinfo.value)


def test_report_dto_rejects_blank_required_strings() -> None:
    body = _command_body()
    body["task_id"] = " "
    with pytest.raises(ValidationError) as excinfo:
        TaskReportCommandDTO.model_validate(body)
    assert "must be a non-empty string" in str(excinfo.value)

    body = _command_body()
    body["trace"]["steps"][0]["action_result"] = " "
    with pytest.raises(ValidationError) as excinfo:
        TaskReportCommandDTO.model_validate(body)
    assert "must be a non-empty string when present" in str(excinfo.value)

def test_report_dto_rejects_relay_token_in_trace() -> None:
    body = _command_body()
    body["trace"]["steps"][0]["action_input"] = (
        "{\"relay_token\":\"generation-1\"}"
    )
    with pytest.raises(ValidationError) as excinfo:
        TaskReportCommandDTO.model_validate(body)
    assert "trace step must not contain relay_token" in str(excinfo.value)


def test_report_dto_rejects_empty_action_type() -> None:
    """空字符串 action_type → 校验失败并点名。"""
    body = _command_body()
    body["trace"]["steps"][0]["action_type"] = ""
    with pytest.raises(ValidationError) as excinfo:
        TaskReportCommandDTO.model_validate(body)
    assert any(
        "action_type" in str(err["loc"]) for err in excinfo.value.errors()
    ), excinfo.value.errors()


def test_relay_search_request_ignores_unknown_but_rejects_empty_fields() -> None:
    valid = {
        "query": "q",
        "task_id": "t1",
        "node_id": "n1",
        "relay_token": "generation-1",
    }
    assert TaskSearchRequestDTO.model_validate(valid).task_id == "t1"

    assert TaskSearchRequestDTO.model_validate({**valid, "extra": "x"}).model_dump() == (
        TaskSearchRequestDTO.model_validate(valid).model_dump()
    )
    with pytest.raises(ValidationError):
        TaskSearchRequestDTO.model_validate({**valid, "task_id": ""})
    with pytest.raises(ValidationError):
        TaskSearchRequestDTO.model_validate({**valid, "task_id": " "})


def test_relay_dispatch_request_ignores_unknown_but_rejects_empty_fields() -> None:
    valid = {
        "task_id": "t1",
        "target_node_id": "target",
        "origin_node_id": "origin",
        "relay_token": "generation-1",
    }
    assert TaskDispatchRequestDTO.model_validate(valid).target_node_id == "target"

    assert TaskDispatchRequestDTO.model_validate({**valid, "extra": "x"}).model_dump() == (
        TaskDispatchRequestDTO.model_validate(valid).model_dump()
    )
    with pytest.raises(ValidationError):
        TaskDispatchRequestDTO.model_validate({**valid, "target_node_id": ""})
    with pytest.raises(ValidationError):
        TaskDispatchRequestDTO.model_validate({**valid, "target_node_id": " "})


def test_task_settings_dtos_accept_switch_and_value_settings() -> None:
    switch_request = TaskSettingRequestDTO(
        setting_type="relay_execution",
        enabled=True,
    )
    switch_state = TaskSettingStateDTO(
        setting_type="relay_execution",
        enabled=True,
        env="dev",
    )
    value_request = TaskSettingRequestDTO(
        setting_type="relay_group_viewer_user_ids",
        value="146836,10001",
    )
    value_state = TaskSettingStateDTO(
        setting_type="relay_group_viewer_user_ids",
        value="146836,10001",
        env="dev",
    )
    percent_request = TaskSettingRequestDTO(
        setting_type="task_intake_rollout_percent",
        value="50",
    )
    percent_state = TaskSettingStateDTO(
        setting_type="task_intake_rollout_percent",
        value="50",
        env="dev",
    )

    assert switch_request.setting_type == "relay_execution"
    assert switch_state.setting_type == "relay_execution"
    assert value_request.value == "146836,10001"
    assert value_state.value == "146836,10001"
    assert percent_request.value == "50"
    assert percent_state.value == "50"


def test_task_settings_dtos_reject_wrong_setting_payload() -> None:
    with pytest.raises(ValidationError):
        TaskSettingRequestDTO(
            setting_type="relay_group_viewer_user_ids", enabled=True
        )
    with pytest.raises(ValidationError):
        TaskSettingRequestDTO(
            setting_type="relay_execution", enabled=True, value="146836"
        )
    with pytest.raises(ValidationError):
        TaskSettingStateDTO(
            setting_type="relay_group_viewer_user_ids", value=" ", env="dev"
        )


def test_task_settings_dtos_reject_invalid_rollout_percent() -> None:
    for value in ("", "  ", "abc", "-1", "101", "10.0"):
        with pytest.raises(ValidationError):
            TaskSettingRequestDTO(
                setting_type="task_intake_rollout_percent", value=value
            )


def test_task_settings_dtos_reject_unknown_setting_type() -> None:
    with pytest.raises(ValidationError):
        TaskSettingRequestDTO(setting_type="unknown", enabled=True)
    with pytest.raises(ValidationError):
        TaskSettingStateDTO(setting_type="unknown", enabled=True, env="dev")


@pytest.mark.parametrize(
    ("runtime", "product"),
    [
        ("PENDING", "DEFINED"),
        ("PLANNING", "EXECUTING"),
        ("RUNNING", "EXECUTING"),
        ("HUNG", "REVIEWING"),
        ("DONE", "DONE"),
        ("SUCCESS", "SUCCESS"),
        ("FAILED", "FAILED"),
        ("CANCELLED", "CANCELLED"),
    ],
)
def test_runtime_status_to_product_status(runtime, product):
    assert runtime_status_to_product_status(runtime) == product


def _node(node_id, tc=None):
    ext = {"teamclaw_context": tc} if tc is not None else {}
    spec = _types.SimpleNamespace(
        context=_types.SimpleNamespace(background="", extend_props=ext)
    )
    return _types.SimpleNamespace(node_id=node_id, task_spec=spec)


def _graph(task_id, nodes, extend_props=None):
    return _types.SimpleNamespace(
        task_id=task_id, tasks=nodes, extend_props=extend_props or {}
    )


def test_normalize_execution_config_backfills_historical_teamclaw_context():
    """历史记录:execution_config 缺 4 字段,根节点 teamclaw_context 有 → 只读回填(不改存储)。"""
    g = _graph(
        "T1",
        [
            _node(
                "T1",
                tc={
                    "main_session_id": "agent:main:session:x:user:1",
                    "main_session_name": "n1",
                    "parent_task_id": None,
                },
            )
        ],
        extend_props={
            "execution_config": {"task_type": "dynamic", "workflow_id": None}
        },
    )
    ec = _normalize_execution_config(g)
    assert ec["main_session_id"] == "agent:main:session:x:user:1"
    assert ec["main_session_name"] == "n1"
    assert ec["parent_task_id"] is None  # 显式 None 同样回填,繁键一致
    assert "source_group_id" not in ec  # tc 未持有该键则不注入
    # 输入 graph 域未被改写(只读归一)
    assert g.extend_props["execution_config"] == {
        "task_type": "dynamic",
        "workflow_id": None,
    }


def test_normalize_execution_config_keeps_new_schema_passthrough():
    """新规范:execution_config 已扁平含 4 字段、无 teamclaw_context → 直接透出,不覆盖。"""
    g = _graph(
        "T2",
        [_node("T2", tc=None)],
        extend_props={
            "execution_config": {
                "task_type": "workflow",
                "workflow_id": "wf-1",
                "main_session_id": "s2",
                "main_session_name": "n2",
                "source_group_id": "g2",
                "parent_task_id": "P2",
            }
        },
    )
    ec = _normalize_execution_config(g)
    assert ec["main_session_id"] == "s2"
    assert ec["source_group_id"] == "g2"
    assert ec["workflow_id"] == "wf-1"


def test_normalize_execution_config_missing_ec_defaults_empty_and_backfills():
    """execution_config 缺失 → 默认 {} + 从 tc 回填;枚举 task_type 转 value。"""

    class FakeEnum:
        value = "yaml"

    g = _graph(
        "T3", [_node("T3", tc={"main_session_id": "z", "main_session_name": "nz"})], {}
    )
    assert _normalize_execution_config(g) == {
        "main_session_id": "z",
        "main_session_name": "nz",
    }
    g4 = _graph(
        "T4", [_node("T4", tc=None)], {"execution_config": {"task_type": FakeEnum()}}
    )
    assert _normalize_execution_config(g4)["task_type"] == "yaml"


def test_execution_graph_statuses_are_mapped_at_product_boundary():
    execution_graph = {
        "status": "PENDING",
        "tasks": [
            {
                "node_id": "n1",
                "status": "RUNNING",
                "task_spec": {
                    "metadata": {
                        "task_id": "n1",
                        "title": "旧标题",
                        "instruction": "旧目标",
                    },
                    "context": {"background": "背景", "extend_props": {}},
                    "goal": {"objective": "", "acceptances": []},
                },
            },
            {"node_id": "n2", "status": "HUNG"},
            {"node_id": "n3", "status": "DONE", "run_info": {"status": "completed"}},
        ],
        "extend_props": {"status": "completed"},
    }

    normalized = execution_graph_to_product_status(execution_graph)

    assert normalized["status"] == "DEFINED"
    assert [task["status"] for task in normalized["tasks"]] == [
        "EXECUTING",
        "REVIEWING",
        "DONE",
    ]
    assert normalized["extend_props"]["status"] == "completed"
    normalized_spec = normalized["tasks"][0]["task_spec"]
    assert "metadata" not in normalized_spec
    assert normalized_spec["context"]["title"] == "旧标题"
    assert normalized_spec["goal"]["objective"] == "旧目标"
    assert execution_graph["status"] == "PENDING"
    assert execution_graph["tasks"][0]["status"] == "RUNNING"


def test_acceptance_verdict_backward_compat_pass_fail():
    """历史 PASS/FAIL 库数据/旧上报归一到新 DONE/FAILED,不抛 ValueError。"""
    from agentclaw.community.core.task.domain.models import AcceptanceVerdict

    assert AcceptanceVerdict("PASS") is AcceptanceVerdict.DONE
    assert AcceptanceVerdict("FAIL") is AcceptanceVerdict.FAILED
    assert AcceptanceVerdict("DONE") is AcceptanceVerdict.DONE
    assert AcceptanceVerdict("FAILED") is AcceptanceVerdict.FAILED
    import pytest

    with pytest.raises(ValueError):
        AcceptanceVerdict("UNKNOWN")


def test_acceptance_result_dto_accepts_object_arrays():
    """新协议 done_items/gap_items 为对象数组,DTO(list[Any]) 应接受,不再 500。"""
    from agentclaw.community.adapters.http.task.schemas import AcceptanceResultDTO

    dto = AcceptanceResultDTO(
        verdict="DONE",
        done_items=[{"ac_1": "exec_ok"}],
        gap_items=[{"sddss": "xxsdd"}],
    )
    assert dto.verdict == "DONE"
    assert dto.done_items == [{"ac_1": "exec_ok"}]
    assert dto.gap_items == [{"sddss": "xxsdd"}]


def test_acceptance_result_dto_rejects_legacy_verdict():
    """新外部协议只接受 verdict=DONE/FAILED;历史 PASS/FAIL 仅由领域反序列化兼容。"""
    from agentclaw.community.adapters.http.task.schemas import AcceptanceResultDTO

    with pytest.raises(ValidationError):
        AcceptanceResultDTO(verdict="PASS", done_items=[], gap_items=[])


def test_bbs_acceptance_result_is_canonicalized_before_external_dto():
    """BBS 历史持久化数据出口统一为 verdict/done_items/gap_items。"""
    from agentclaw.community.adapters.http.task.schemas import (
        _canonical_bbs_acceptance_result,
    )

    canonical = _canonical_bbs_acceptance_result(
        {
            "verdict": "PASS",
            "acceptances_metric": [
                {"id": "ac1", "passed": True, "summary": "已完成"},
                {"id": "ac2", "passed": False, "summary": "未完成"},
            ],
            "gaps": ["缺交付物"],
        }
    )
    assert canonical == {
        "verdict": "DONE",
        "done_items": [{"id": "ac1", "passed": True, "summary": "已完成"}],
        "gap_items": ["缺交付物"],
    }


def test_unwrap_node_output_collapses_single_output_key():
    """adapter 路径(pull/poller 与 push/callback-report)统一把产出挂在 output key,
    DTO 出口需把 ``{"output": <content>}`` 展平为标量,消除 dashboard 两层 output 嵌套。"""
    from agentclaw.community.adapters.http.task.schemas import _unwrap_node_output

    # 字符串内容 -> 标量(不再 {output:{output:...}})
    assert _unwrap_node_output({"output": "完整分析内容..."}) == "完整分析内容..."
    # dict 内容 -> 解出真实 dict 内容
    assert _unwrap_node_output({"output": {"answer": 42}}) == {"answer": 42}
    # 空 dict -> 空 dict
    assert _unwrap_node_output({}) == {}
    # 非 output 的单键/多键分支(static/bbs/notify)原样保留 dict
    assert _unwrap_node_output({"architects": [1, 2]}) == {"architects": [1, 2]}
    assert _unwrap_node_output({"result": "x", "extra": "y"}) == {
        "result": "x",
        "extra": "y",
    }
    assert _unwrap_node_output({"skipped": True}) == {"skipped": True}
    # None 直通
    assert _unwrap_node_output(None) is None


def test_runtime_info_dto_output_accepts_scalar_string():
    """RuntimeInfoDTO.output 放宽为 Any 后,adapter 展平的标量产出可直接落字段,
    与历史 dict 形态共存,不再因 ``output: dict[str, Any]`` 把字符串判为非法。"""
    from agentclaw.community.adapters.http.task.schemas import RuntimeInfoDTO

    scalar_dto = RuntimeInfoDTO(output="完整分析内容...")
    assert scalar_dto.output == "完整分析内容..."

    dict_dto = RuntimeInfoDTO(output={"architects": [1, 2]})
    assert dict_dto.output == {"architects": [1, 2]}

    empty_dto = RuntimeInfoDTO()
    assert empty_dto.output == {}


def test_bbs_task_item_dto_projects_rollouts_and_stages():
    """BBS list DTO 透出 rollouts/stages（只读时间展示），并保持旧字段不变。"""
    from datetime import datetime, timedelta
    from types import SimpleNamespace

    from agentclaw.community.adapters.http.task.schemas import (
        bbs_task_overview_to_dto,
    )
    from agentclaw.community.core.task.domain.models import Status
    from agentclaw.community.core.task.repository.types import BbsTaskRolloutRecord

    begin = datetime(2026, 12, 3, 10, 0, 0)
    end = begin + timedelta(minutes=8)
    record = SimpleNamespace(
        task_id="bbs-1",
        node_id="n1",
        run_mode="bbs",
        retry=0,
        assignee_id="asg-1",
        status=Status.DONE,
        acceptance_result=None,
        extend_props={"assignee_name": "Alice"},
        relay_create_time=begin - timedelta(minutes=5),
        relay_begin_time=begin,
        relay_end_time=end,
        task_spec={
            "context": {"title": "多版本时间展示"},
            "goal": {"objective": "展示多版本耗时", "acceptances": []},
        },
        publisher="pub-1",
        publisher_name="发布者",
        rollouts=[
            BbsTaskRolloutRecord(
                rollout_id=11,
                retry=0,
                name="方案 1",
                status="SUCCESS",
                begin_time=begin,
                end_time=end,
                assignee_name="Alice",
                result_summary="输出方案",
            )
        ],
    )

    dto = bbs_task_overview_to_dto(record)

    assert dto.task_id == "bbs-1"
    assert dto.title == "多版本时间展示"
    assert dto.rollouts[0].rollout_id == 11
    assert dto.rollouts[0].name == "方案 1"
    assert dto.rollouts[0].status == "SUCCESS"
    assert dto.rollouts[0].result_summary == "输出方案"
    assert dto.stages[0].stage_id == "11-stage-1"
    assert dto.stages[0].begin_time == begin
    assert dto.stages[0].end_time == end


@pytest.mark.parametrize(
    "viewer_type,viewer_id", [("bot", "candidate:owner"), ("human", "146836")]
)
def test_relay_search_accepts_paired_viewer_scope(viewer_type, viewer_id):
    parsed = TaskSearchRequestDTO.model_validate(
        {
            "query": "q",
            "task_id": "t1",
            "node_id": "n1",
            "relay_token": "generation-1",
            "viewer_actor_type": viewer_type,
            "viewer_actor_id": f"  {viewer_id}  ",
        }
    )
    assert parsed.viewer_actor_type == viewer_type
    assert parsed.viewer_actor_id == viewer_id


@pytest.mark.parametrize(
    "viewer",
    [
        {},
        {"viewer_actor_type": None, "viewer_actor_id": None},
    ],
)
def test_relay_search_absent_viewer_keeps_default_scope(viewer):
    parsed = TaskSearchRequestDTO.model_validate(
        {
            "query": "q",
            "task_id": "t1",
            "node_id": "n1",
            "relay_token": "generation-1",
            **viewer,
        }
    )
    assert parsed.viewer_actor_type is None
    assert parsed.viewer_actor_id is None


@pytest.mark.parametrize(
    ("visibility", "expected"),
    [
        ("public", "public"),
        ("protected", "protected"),
        ("public,protected", "public,protected"),
        (" public , protected ", "public,protected"),
    ],
)
def test_relay_search_accepts_comma_delimited_visibility(visibility, expected):
    parsed = TaskSearchRequestDTO.model_validate(
        {
            "query": "q",
            "task_id": "t1",
            "node_id": "n1",
            "relay_token": "generation-1",
            "viewer_actor_type": "bot",
            "viewer_actor_id": "b:1",
            "visibility": visibility,
        }
    )
    assert parsed.visibility == expected


@pytest.mark.parametrize("visibility", ["", "public, private", "admin", "public,admin"])
def test_relay_search_rejects_invalid_visibility(visibility):
    with pytest.raises(ValidationError):
        TaskSearchRequestDTO.model_validate(
            {
                "query": "q",
                "task_id": "t1",
                "node_id": "n1",
                "relay_token": "generation-1",
                "viewer_actor_type": "bot",
                "viewer_actor_id": "b:1",
                "visibility": visibility,
            }
        )


@pytest.mark.parametrize(
    "viewer",
    [
        {"viewer_actor_type": "bot"},
        {"viewer_actor_id": "b:1"},
        {"viewer_actor_type": "bot", "viewer_actor_id": None},
        {"viewer_actor_type": None, "viewer_actor_id": "b:1"},
        {"viewer_actor_type": "admin", "viewer_actor_id": "b:1"},
        {"viewer_actor_type": "human", "viewer_actor_id": "  "},
        {"viewer_actor_type": "bot", "viewer_actor_id": 146836},
    ],
)
def test_relay_search_rejects_invalid_viewer_scope(viewer):
    with pytest.raises(ValidationError):
        TaskSearchRequestDTO.model_validate(
            {
                "query": "q",
                "task_id": "t1",
                "node_id": "n1",
                "relay_token": "generation-1",
                **viewer,
            }
        )
