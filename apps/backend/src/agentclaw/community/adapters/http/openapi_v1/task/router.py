"""Task 公开 HTTP adapter routes —— 前端公开面(execute/dashboard/list;Rule 22:只转协议,不持领域策略)。

POST /openapi/v1/collaboration/tasks/execute   — 提交任务(delegate TaskServiceProtocol.execute)
GET  /openapi/v1/collaboration/tasks/dashboard  — 查任务图(delegate TaskServiceProtocol.get_task_dashboard)
GET  /openapi/v1/collaboration/tasks/list       — 列持久化任务记录(delegate TaskServiceProtocol.list_tasks)
GET  /openapi/v1/collaboration/tasks/bbs/list   — 列 BBS 接力任务(分页;delegate TaskServiceProtocol.list_bbs_tasks)

前端公开面经 gateway spanner 鉴权(`/openapi/v1/collaboration/**` → user+app required)。其余内部接口
(回投 / bbs 接力步 claim·attach·result / 任务发现阶段)见 `adapters/http/task/`(前缀 `/api/v1/collaboration/tasks`,不经 spanner)。
统一 `/openapi/v1` 返回协议:成功经 `envelope()` → `Envelope{code,message,data,request_id}`;
领域异常(GraphAlreadyInitialized/TaskNotFound/TaskState/GraphIntegrity…)直接上抛,
由 `@envelope_errors` + `ENVELOPE_ERRORS` 映射为统一 `ErrorEnvelope`——router 不手写
`HTTPException` 处理领域错误。仅对纯输入校验(非法 status 过滤)用 `HTTPException` 走中央 handler,
同样产出 `ErrorEnvelope`。对齐 api/task/task_service.py Protocol。

The task list, dashboard and session lookup offload synchronous services,
including display enrichment and artifacts, to keep the event loop responsive.
"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse
from starlette.concurrency import run_in_threadpool

from agentclaw.community.adapters.http.openapi_v1.contracts import (
    USER_SCOPED_403,
    Envelope,
    Page,
)
from agentclaw.community.adapters.http.openapi_v1.dependencies import (
    Principal,
    require_principal,
)
from agentclaw.community.adapters.http.openapi_v1.principal import refuse_app_only_caller
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
    page as page_envelope,
)
from agentclaw.community.adapters.http.openapi_v1.task.schemas_bot_grant_reconciliation import (
    BotGrantReconciliationAcceptedDTO,
    BotGrantReconciliationRequestDTO,
)
from agentclaw.community.adapters.http.task.trajectory_html import render_trajectory_html
from agentclaw.community.adapters.http.task.schemas_artifact import (
    group_artifacts_by_node,
)
from agentclaw.community.adapters.http.task.schemas_execute_diagnostics import task_info_request_params_to_dict
from agentclaw.community.adapters.http.task.task_config_router import (
    TaskConfigMatchRequest,
)
from agentclaw.community.adapters.http.task.schemas import (
    BbsTaskItemDTO,
    TaskExecutionGraphDTO,
    TaskGrantRequestDTO,
    TaskGrantResultDTO,
    TaskInfoRecordDTO,
    TaskInfoRequestDTO,
    TaskOpResultDTO,
    TaskRevokeRequestDTO,
    TaskRevokeResultDTO,
    TaskTrajectoryDTO,
    bbs_task_overview_to_dto,
    graph_to_dto,
    op_result_to_dto,
    task_info_record_to_dto,
    task_info_request_from_dto,
    trajectory_to_dto,
)
from agentclaw.community.adapters.http.task.schemas_task_session import (
    BySessionDTO,
    by_session_refs_to_dto,
)
from agentclaw.community.adapters.http.task.task_list_filters import (
    parse_task_ids_filter,
    parse_task_sort_by,
)
from agentclaw.community.api.task.bot_grant_reconciliation_service import (
    BotGrantReconciliationServiceProtocol,
)
from agentclaw.community.api.task.task_artifact_service import (
    TaskArtifactApiServiceProtocol,
)
from agentclaw.community.api.task.task_grant_service import (
    TaskClaimGrantServiceProtocol,
)
from agentclaw.community.api.task.task_service import TaskServiceProtocol
from agentclaw.community.core.repository.protocols.task import (
    TaskArtifactRepositoryProtocol,
)
from agentclaw.community.api.task.task_context_service import (
    TaskContextServiceProtocol,
)
from agentclaw.community.api.task.task_config_service import (
    TaskConfigServiceProtocol,
)
from agentclaw.community.core.task.domain.models import Status
from agentclaw.community.di import Injected
from agentclaw.community.log import get_logger
from agentclaw.community.utils import env_utils
from agentclaw.community.adapters.http.openapi_v1.authorization import PublicAPIRoute


def _validate_status_filter(status: str | None) -> None:
    """校验 status query(逗号分隔的运行时态枚举),任一 token 非法 → 400。"""
    if status is None:
        return
    valid = {s.value for s in Status}
    for tok in (t.strip().upper() for t in status.split(",") if t.strip()):
        if tok not in valid:
            raise HTTPException(status_code=400, detail=f"invalid status filter: {status}")


def _validate_single_status(status: str | None) -> str | None:
    """校验单值 status(运行时态枚举):空白 → None(不过滤);非空则 strip+upper 后须 ∈ Status 枚举值,
    否则 400(逗号多值整体不在枚举内 → 400,强制单值契约)。返回归一化大写字符串供等值比对。"""
    if status is None or not status.strip():
        return None
    v = status.strip().upper()
    if v not in {s.value for s in Status}:
        raise HTTPException(status_code=400, detail=f"invalid status: {status}")
    return v


logger = get_logger()

router = APIRouter(prefix="/openapi/v1/collaboration/tasks", tags=["task"], route_class=PublicAPIRoute)

# Handler-level principal dependency: `test_public_routes_require_principal` walks each
# route's dependant tree, and the `@envelope_errors` wrapper keeps handler-level
# `Depends(...)` params reachable while the router-level `_PUBLIC_AUTH` stays on the
# mount. Operations with no bot to gate (execute/dashboard) declare this so the route
# is visibly gated, then `del principal` since the identity is not used.
PrincipalDep = Annotated[Principal, Depends(require_principal)]


@router.post("/execute", response_model=Envelope[TaskOpResultDTO])
@envelope_errors
async def execute_task(
    body: TaskInfoRequestDTO,
    request: Request,
    principal: PrincipalDep,
    service: TaskServiceProtocol = Injected(TaskServiceProtocol),  # noqa: B008
) -> Envelope[TaskOpResultDTO]:
    """提交执行任务。task_id 服务端生成;持久化 task_info(PENDING)→ initialize_graph → on_execute 首帧。

    幂等:同 task_id 已建图(GraphAlreadyInitializedError)→ @envelope_errors 映射 409。"""
    if getattr(body.execution_config, "orchestration_mode", None) == "context_collab":
        raise HTTPException(403, "context collaboration requires authenticated internal Entry")
    logger.info(
        "[task_execute_openapi] request params=%s",
        task_info_request_params_to_dict(body),
    )
    del principal  # 鉴权经 PrincipalDep(require_principal);identity 不在此处使用。
    task_request = task_info_request_from_dto(body)
    result = await service.execute(task_request)
    return envelope(op_result_to_dto(result), request)


@router.get("/dashboard", response_model=Envelope[TaskExecutionGraphDTO])
@envelope_errors
async def get_task_dashboard(
    task_id: Annotated[str, Query(description="任务ID(创建时签发,bots 列表返回的 task_id)")],
    request: Request,
    principal: PrincipalDep,
    node_id: Annotated[
        str | None, Query(description="子节点ID;指定则只返回该节点的子树投影,缺省返回整图")
    ] = None,
    include_action_log: Annotated[
        bool, Query(description="是否返回各节点动作级历史快照(诊断用,默认关)")
    ] = False,
    service: TaskServiceProtocol = Injected(TaskServiceProtocol),  # noqa: B008
    artifact_service: TaskArtifactApiServiceProtocol = Injected(TaskArtifactApiServiceProtocol),  # noqa: B008
) -> Envelope[TaskExecutionGraphDTO]:
    """任务执行详情可视化(整图或按 node_id 子树投影)。

    include_action_log=true 时返回各节点动作级历史快照(PLAN/DISPATCH/EXECUTE/VERIFY/RESET/
    TRANSITION 全量 payload),默认关(诊断页开)。任务/节点不存在 → TaskNotFoundError/NodeNotFoundError
    → @envelope_errors 映射 404。"""
    del principal  # 鉴权经 PrincipalDep(require_principal);identity 不在此处使用。
    if include_action_log:
        graph = await run_in_threadpool(  # allow-run-in-threadpool: TaskServiceProtocol method is synchronous.
            service.get_task_dashboard, task_id, node_id, include_action_log=True
        )
    else:
        graph = await run_in_threadpool(  # allow-run-in-threadpool: TaskServiceProtocol method is synchronous.
            service.get_task_dashboard, task_id, node_id
        )
    # 产物清单纯读库(2026-10-27):不再先去 BCS 查 session_file 回填,直接收 DB 行。
    artifact_rows = await run_in_threadpool(  # allow-run-in-threadpool: TaskArtifactApiServiceProtocol method is synchronous.
        artifact_service.list_artifacts,
        graph.task_id,
    )
    return envelope(
        graph_to_dto(
            graph,
            include_action_log=include_action_log,
            artifacts_by_node=group_artifacts_by_node(artifact_rows),
        ),
        request,
    )


@router.get("/by_session", response_model=Envelope[BySessionDTO])
@envelope_errors
async def get_task_by_session(
    session_id: Annotated[
        str,
        Query(description="The chat session id to resolve; sessions without visible tasks return an empty list"),
    ],
    request: Request,
    principal: PrincipalDep,
    service: TaskServiceProtocol = Injected(TaskServiceProtocol),  # noqa: B008
) -> Envelope[BySessionDTO]:
    """Resolve a chat session to its ordered relay task nodes.

    A session with no visible task is a normal lookup miss, not an HTTP error;
    it returns the empty list envelope so clients and access logs do not treat
    ordinary session emptiness as a failed dependency.
    """
    del principal
    refs = await run_in_threadpool(service.get_task_nodes_by_session, session_id)
    return envelope(by_session_refs_to_dto(session_id, refs), request)


@router.get("/trajectory", response_model=Envelope[TaskTrajectoryDTO])
@envelope_errors
async def get_task_trajectory(
    task_id: Annotated[str, Query(description="任务ID(创建时签发, bots 列表返回的 task_id)")],
    request: Request,
    principal: PrincipalDep,
    do_analysis: Annotated[
        bool, Query(description="是否触发 bot 总体分析(默认关闭)")
    ] = False,
    force_analysis: Annotated[
        bool,
        Query(description="强制重跑分析,默认 false:忽略 timeline 版本号幂等判断,"
                          "即使版本未变也重新调 bot 并回填(do_analysis 的前门旁路)"),
    ] = False,
    session_detail: Annotated[
        bool,
        Query(description="是否查询会话明细并挂到各子任务末位事件(默认 false:返回不携带"
                          " session_msgs,零外部读);仅读路径生效,do_analysis=true 时不起作用"),
    ] = False,
    display: Annotated[
        str | None,
        Query(description="展示形式:html=返回人类可读的 HTML 轨迹页;省略或其它值=默认 JSON envelope"),
    ] = None,
    service: TaskContextServiceProtocol = Injected(TaskContextServiceProtocol),  # noqa: B008
    artifact_repo: TaskArtifactRepositoryProtocol = Injected(TaskArtifactRepositoryProtocol),  # noqa: B008
) -> Envelope[TaskTrajectoryDTO]:
    """读取任务轨迹(与 adapters/http/task/router.py 内部副本同一
    TaskContextServiceProtocol 委托,逻辑保持一致 —— 改其一须同步)。

    do_analysis=false(默认,纯读):返回组装后的 TaskTrajectory,analysis 取已落库值或 None,
    不写库、不调 bot;session_detail=false(默认)纯读不携带 session_msgs;session_detail=true
    才实拉会话明细挂末位事件。do_analysis=true:调 DI 配置注入的 bot 做总体分析(analysis_type=tc_bot、
    analysis_executor=bot_id,部署级配置非请求参数)→ 覆盖回填两表 analysis+gmt_modified → 返回
    携新 analysis 的同形态 TaskTrajectory(该路径不受 session_detail 影响,会话明细照其内部逻辑
    物化/研判)。bot 未配置 → 503;bot 失败/超时 → 504 且不回填
    (决策 #10/#14,analysis-trigger 失败必须可见)。原独立 /analysis 端点已并入此入口(决策 #10);
    ?narrative=true 不恢复(随 REQ-P2 裁剪)。task_action_log / NodeAction 完全不触碰(独立旁路)。

    display=html:返回自包含 HTML 轨迹页(FastAPI 对 `HTMLResponse` 返回值跳过 `response_model`
    序列化,与默认 `Envelope[TaskTrajectoryDTO]` JSON 形态并存;错误仍走 `envelope_errors` 的 JSON)。
    """
    del principal  # 鉴权经 PrincipalDep(require_principal);identity 不在此处使用。
    trajectory = await service.get_trajectory(
        task_id, do_analysis=do_analysis, force_analysis=force_analysis,
        session_detail=session_detail,
    )
    dto = trajectory_to_dto(trajectory)
    if display == "html":
        artifact_rows = artifact_repo.list_by_task(task_id)
        return HTMLResponse(
            render_trajectory_html(dto, do_analysis=do_analysis, artifact_rows=artifact_rows)
        )
    return envelope(dto, request)


@router.get(
    "/list",
    response_model=Envelope[list[TaskInfoRecordDTO] | Page[TaskInfoRecordDTO]],
)
@envelope_errors
async def list_tasks(
    request: Request,
    principal: PrincipalDep,
    user_id: str = Query(..., description="按归属 user_id 过滤任务记录"),
    status: Annotated[
        str | None,
        Query(description="可选 status 过滤:运行时态枚举,逗号分隔多值(如 PLANNING,RUNNING);非法值 → 400"),
    ] = None,
    keyword: Annotated[
        str | None,
        Query(description="可选关键字过滤:task_id/owner_bot_id/task_spec.context.title/task_spec.goal.objective"),
    ] = None,
    sort_by: Annotated[
        str | None,
        Query(
            description=(
                "可选排序:create_time(默认,发起时间倒序)/ finish_time"
                "(完成时间倒序,未完成置底);其它值 → 400"
            )
        ),
    ] = None,
    task_ids: Annotated[
        str | None,
        Query(description="可选 task_id 精确过滤:逗号分隔,最多 50 个去重后的 ID;未知 ID 省略"),
    ] = None,
    page: Annotated[
        int | None,
        Query(ge=1, description="分页页码(1-based);不传则不分页,返回全量(列表契约不变)。"),
    ] = None,
    page_size: Annotated[
        int | None,
        Query(
            ge=1,
            le=100,
            description="每页条数(1-100);不传则不分页,返回全量(列表契约不变)。",
        ),
    ] = None,
    service: TaskServiceProtocol = Injected(TaskServiceProtocol),  # noqa: B008
) -> Envelope[list[TaskInfoRecordDTO] | Page[TaskInfoRecordDTO]]:
    """列持久化 task_info 记录,默认按发起时间倒序,并按查询参数 user_id 过滤。

    user_id 是直接的筛选条件,不要求与认证主体一致,也不执行 owner 作用域校验。
    task_ids 传参时按 task_id 精确 IN 过滤;不传保持历史全量行为,未知 ID 静默省略。
    返回完整任务记录字段。非法 status 或非法 task_ids 返回 400,而不是服务器内部错误。
    keyword 空白时不过滤;非空时服务端按大小写不敏感 substring 匹配
    task_id/owner_bot_id/task_spec.context.title/task_spec.goal.objective,分页前完成过滤。
    sort_by 缺省为 create_time(发起时间倒序);finish_time 按完成时间倒序且未完成置底。

    分页为可选入参(向后兼容):page/page_size 均不传时 data 为列表,
    等同历史契约(供接力 skill 全量枚举等场景);两者同时传入时 data 为
    Page(total, items)(1-based,page_size 最大 100)。仅传其一视为入参错误(400)。"""
    del principal  # Authentication remains mandatory; user_id is only a query filter.
    _validate_status_filter(status)
    parsed_task_ids = parse_task_ids_filter(task_ids)
    normalized_sort_by = parse_task_sort_by(sort_by)
    if (page is None) != (page_size is None):
        raise HTTPException(
            status_code=400,
            detail="page and page_size must be both provided or both omitted",
        )
    if page_size is None:
        items = await run_in_threadpool(  # allow-run-in-threadpool: TaskServiceProtocol method is synchronous.
            service.list_tasks,
            status,
            owner_user_id=user_id,
            keyword=keyword,
            task_ids=parsed_task_ids,
            sort_by=normalized_sort_by,
        )
        return envelope([task_info_record_to_dto(item) for item in items], request)
    items, total = await run_in_threadpool(
        service.list_tasks_page,
        status,
        owner_user_id=user_id,
        page=page or 1,
        page_size=page_size,
        keyword=keyword,
        task_ids=parsed_task_ids,
        sort_by=normalized_sort_by,
    )
    return page_envelope(
        total,
        [task_info_record_to_dto(item) for item in items],
        request,
    )


@router.get("/bbs/list", response_model=Envelope[Page[BbsTaskItemDTO]])
@envelope_errors
async def list_bbs_tasks(
    request: Request,
    principal: PrincipalDep,
    page: int = Query(default=1, ge=1, description="页码,1-based,默认 1"),
    page_size: int = Query(
        default=20, ge=1, le=100, description="每页数量,默认 20,最大 100"
    ),
    search_word: str | None = Query(
        default=None,
        description="可选模糊匹配:对 task_spec/extend_props 文本大小写不敏感 LIKE;空则不过滤",
    ),
    status: str | None = Query(
        default=None,
        description="可选单值状态过滤(PENDING/PLANNING/RUNNING/DONE/FAILED/HUNG/CANCELLED);逗号多值/非法 → 400",
    ),
    service: TaskServiceProtocol = Injected(TaskServiceProtocol),  # noqa: B008
) -> Envelope[Page[BbsTaskItemDTO]]:
    """列 BBS 接力任务(run_mode='bbs')的一页(公开面镜像;delegate TaskServiceProtocol.list_bbs_tasks)。

    鉴权经 PrincipalDep(require_principal);按 run_mode='bbs' 列全部任务,不按 user 归属过滤(与内部
    同路径契约一致)。分页 1-based:page 默认 1、page_size 默认 20(最大 100);可选 status 单值等值
    过滤、search_word 模糊匹配。返回 Envelope{data: Page{total, items}};非法 status 返回 400。"""
    del principal  # 鉴权经 PrincipalDep;bbs/list 按 run_mode='bbs' 列全部,不按 user 过滤
    normalized_status = _validate_single_status(status)
    normalized_word = (search_word or "").strip() or None
    records, total = service.list_bbs_tasks(
        page=page,
        page_size=page_size,
        search_word=normalized_word,
        status=normalized_status,
    )
    return page_envelope(
        total,
        [bbs_task_overview_to_dto(r) for r in records],
        request,
    )


@router.post(
    "/bot-grants/reconcile",
    response_model=Envelope[BotGrantReconciliationAcceptedDTO],
    status_code=status.HTTP_202_ACCEPTED,
    responses=USER_SCOPED_403,
    dependencies=[Depends(refuse_app_only_caller)],
)
@envelope_errors
async def reconcile_owned_bot_grants(
    body: BotGrantReconciliationRequestDTO,
    request: Request,
    background_tasks: BackgroundTasks,
    principal: PrincipalDep,
    service: BotGrantReconciliationServiceProtocol = Injected(
        BotGrantReconciliationServiceProtocol
    ),  # noqa: B008
) -> Envelope[BotGrantReconciliationAcceptedDTO]:
    """Schedule best-effort secbaas grant convergence for the caller's Bots.

    The verified Human principal is the only owner source. Cookie and Referer
    remain in this process solely for the short-lived background call; failures
    never alter the login or Bot-creation response that initiated compensation.
    """
    background_tasks.add_task(
        service.reconcile,
        owner_id=principal.user_id,
        cookie=request.headers.get("cookie", ""),
        referer=request.headers.get("referer", ""),
        bot_id=body.bot_id,
    )
    return envelope(BotGrantReconciliationAcceptedDTO(accepted=True), request)


@router.post("/grant", response_model=Envelope[TaskGrantResultDTO])
@envelope_errors
async def grant_task_claim(
    body: TaskGrantRequestDTO,
    request: Request,
    principal: PrincipalDep,
    service: TaskClaimGrantServiceProtocol = Injected(TaskClaimGrantServiceProtocol),  # noqa: B008
) -> Envelope[TaskGrantResultDTO]:
    """grant 公共 api-key 给某 Bot(前端 public openapi → task 无状态中继 → secbaas admin)。

    透传浏览器 Cookie/Referer;api-key 由服务端持有,不暴露前端。bcs_bot_id=real:entity(/mine bot.id)。
    secbaas 401/403(未登录/非 Bot owner/非管理员)→ envelope_errors 映射;4xx/5xx 可重试;幂等。"""
    result = await service.grant(
        bcs_bot_id=body.bcs_bot_id,
        cookie=request.headers.get("cookie", ""),
        referer=request.headers.get("referer", ""),
        operator=principal.user_id,
    )
    return envelope(
        TaskGrantResultDTO(
            bcs_bot_id=result.bcs_bot_id,
            api_key_prefix=result.api_key_prefix,
            grant_status=result.grant_status,
            operator=result.operator,
        ),
        request,
    )


@router.post("/revoke", response_model=Envelope[TaskRevokeResultDTO])
@envelope_errors
async def revoke_task_claim(
    body: TaskRevokeRequestDTO,
    request: Request,
    principal: PrincipalDep,
    service: TaskClaimGrantServiceProtocol = Injected(TaskClaimGrantServiceProtocol),  # noqa: B008
) -> Envelope[TaskRevokeResultDTO]:
    """撤销授权(透传 Cookie/Referer → secbaas revoke)。幂等(无记录/已 revoked 也返回 revoked)。"""
    result = await service.revoke(
        bcs_bot_id=body.bcs_bot_id,
        cookie=request.headers.get("cookie", ""),
        referer=request.headers.get("referer", ""),
        operator=principal.user_id,
    )
    return envelope(
        TaskRevokeResultDTO(
            bcs_bot_id=result.bcs_bot_id,
            grant_status=result.grant_status,
        ),
        request,
    )


@router.post("/config/match", response_model=Envelope[dict])
@envelope_errors
async def match_task_config_public(
    body: TaskConfigMatchRequest,
    request: Request,
    principal: PrincipalDep,
    service: TaskConfigServiceProtocol = Injected(TaskConfigServiceProtocol),  # noqa: B008
) -> Envelope[dict]:
    """Public typed-config match probe (spec 2026-11-02). Returns whether
    value matches the stored row for config_name under that row's config_type,
    replying matched only and never the stored config value itself. env is
    resolved server-side from the deployment context and is never a request
    parameter, so pre and prod stay isolated. admission is OPEN and
    authorization is NoCheck: match does not address a bot resource, so any
    authenticated principal may read."""
    del principal  # 鉴权经 PrincipalDep(require_principal);identity 不在此处使用。
    env = env_utils.get_current_env()
    matched = service.match(
        config_name=body.config_name,
        value=body.value,
        env=env,
    )
    return envelope({"matched": matched}, request)
