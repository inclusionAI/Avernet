"""
Cron Router - 定时任务管理

提供定时任务的 REST 接口封装，所有操作调用后端引擎。
"""

import asyncio
import logging
from collections import OrderedDict
from weakref import WeakKeyDictionary

from fastapi import APIRouter, HTTPException

from engine.community.api.caps import check_capability
from engine.community.api.cron.schemas import (
    CreateTaskRequest,
    RunSingleAutoInitiateRequest,
    UpdateTaskRequest,
)
from engine.community.core.cron.protocol import CronService
from engine.community.core.engine.capability import Capability
from engine.community.plugin_api.cron.models import (
    CreateJobRequest,
    CronJob,
    CronNotifyConfig,
    CronNotifyPatch,
    UpdateJobRequest,
)

log = logging.getLogger("new_ocb.cron-router")

router = APIRouter(prefix="/api/cron", tags=["cron"])

# Leave room for the backend's 10s read deadline. Input is best-effort
# metadata from the same service's HTTP requests, never a history prerequisite.
_RUNS_TIMEOUT_SECONDS = 8.0
_INPUT_CAPACITY = 256
_inputs: WeakKeyDictionary[CronService, OrderedDict[str, str]] = WeakKeyDictionary()
_input_epochs: WeakKeyDictionary[CronService, int] = WeakKeyDictionary()


def _bump_input_epoch(service: CronService) -> int:
    next_epoch = _input_epochs.get(service, 0) + 1
    _input_epochs[service] = next_epoch
    return next_epoch


def _remember_input(service: CronService, job: CronJob) -> None:
    cache = _inputs.setdefault(service, OrderedDict())
    cache.pop(job.id, None)
    message = job.payload.get("message")
    if isinstance(message, str):
        cache[job.id] = message
        if len(cache) > _INPUT_CAPACITY:
            cache.popitem(last=False)


# 可通过 set_cron_api() 注入测试实例
_cron_api_override: CronService | None = None


def _get_cron_api(engine: str | None = None) -> CronService:
    """Return the CronService for the given engine."""
    if _cron_api_override is not None:
        return _cron_api_override
    from engine.community.manager import EngineManager

    manager = EngineManager.get_instance()

    if engine is not None and engine != manager.engine:
        raise ValueError(
            f"Unsupported engine type: {engine}. Only '{manager.engine}' is supported."
        )
    return manager.cron


def get_cron_api() -> CronService:
    """获取 CronService 实例（向后兼容 + 测试注入）"""
    return _get_cron_api()


def set_cron_api(api: CronService) -> None:
    """设置 CronService 实例（用于测试）"""
    global _cron_api_override
    _cron_api_override = api


# ========== API 路由 ==========


@router.get("")
async def list_tasks():
    """
    获取所有定时任务列表
    GET /api/scheduled-tasks
    """
    log.info("[list_tasks] GET /api/cron")
    warning = check_capability(Capability.CRON_LIST)
    try:
        cron_api = get_cron_api()
        read_epoch = _input_epochs.get(cron_api, 0)
        jobs = await cron_api.list_jobs()
        if _input_epochs.get(cron_api, 0) == read_epoch:
            _inputs[cron_api] = OrderedDict()
            for job in jobs:
                _remember_input(cron_api, job)
        return {
            "success": True,
            "data": [j.model_dump() for j in jobs],
            "total": len(jobs),
            "warning": warning,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/status")
async def get_cron_status():
    """
    获取 cron 服务状态
    GET /api/scheduled-tasks/status

    Intentionally unguarded: this reports the cron *service*'s status (is the
    poller running, last error, etc.), not a declared engine capability.
    """
    log.info("[get_cron_status] GET /api/cron/status")
    try:
        cron_api = get_cron_api()
        status = await cron_api.get_status()
        return {"success": True, "data": status.model_dump()}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/running")
async def get_running_tasks():
    """
    获取正在执行的任务列表
    GET /api/cron/running
    """
    log.info("[get_running_tasks] GET /api/cron/running")
    warning = check_capability(Capability.CRON_LIST)
    try:
        cron_api = get_cron_api()
        running = await cron_api.get_running_jobs()
        return {
            "success": True,
            "data": {"running": running},
            "total": len(running),
            "warning": warning,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/{task_id}")
async def get_task(task_id: str):
    """
    获取单个定时任务详情
    GET /api/scheduled-tasks/{task_id}
    """
    log.info(f"[get_task] GET /api/cron/{task_id}")
    warning = check_capability(Capability.CRON_LIST)
    try:
        cron_api = get_cron_api()
        read_epoch = _input_epochs.get(cron_api, 0)
        job = await cron_api.get_job(task_id)

        if not job:
            if _input_epochs.get(cron_api, 0) == read_epoch:
                _inputs.get(cron_api, {}).pop(task_id, None)
            raise HTTPException(status_code=404, detail="Task not found")

        if _input_epochs.get(cron_api, 0) == read_epoch:
            _remember_input(cron_api, job)
        return {"success": True, "data": job.model_dump(), "warning": warning}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post("")
async def create_task(request: CreateTaskRequest):
    """
    创建定时任务
    POST /api/scheduled-tasks
    """
    log.info(f"[create_task] POST /api/cron name={request.name}")
    warning = check_capability(Capability.CRON_CREATE)
    try:
        cron_api = get_cron_api()

        # 构建 schedule 对象
        schedule = {"kind": "cron", "expr": request.schedule, "tz": request.timezone}

        # 构建 payload — kind 默认 agentTurn（relay 唯一可执行类型），允许调用方显式覆盖
        payload = {
            "kind": request.kind or "agentTurn",
            "message": request.command,
            "timeout_secs": request.timeout_secs
            if request.timeout_secs is not None
            else 86400,
        }
        if request.model:
            payload["model"] = request.model  # 指定AI模型
        if request.runtime:
            payload["runtime"] = request.runtime  # aicoding 创建会话时使用的 runtime
        if request.append_message:
            payload["append_message"] = request.append_message  # autoInitiate 补充说明

        # 构建 notify 配置
        notify = None
        if request.notify is not None:
            notify = CronNotifyConfig(
                enabled=request.notify.enabled, user_ids=request.notify.user_ids
            )

        create_request = CreateJobRequest(
            name=request.name,
            schedule=schedule,
            payload=payload,
            owner_id=request.owner_id,
            bot_id=request.bot_id,
            session_target="isolated",
            enabled=request.enabled,
            notify=notify,
            # 引擎特有参数配置
            engine_properties=(
                request.engine_properties.model_dump(exclude_none=True)
                if request.engine_properties is not None
                else None
            ),
        )

        _bump_input_epoch(cron_api)
        job = await cron_api.add_job(create_request)
        _bump_input_epoch(cron_api)
        _remember_input(cron_api, job)
        return {"success": True, "data": job.model_dump(), "warning": warning}

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.put("/{task_id}")
async def update_task(task_id: str, request: UpdateTaskRequest):
    """
    更新定时任务
    PUT /api/scheduled-tasks/{task_id}
    """
    log.info(f"[update_task] PUT /api/cron/{task_id}")
    warning = check_capability(Capability.CRON_UPDATE)
    try:
        cron_api = get_cron_api()

        # 构建 update 请求
        update_data = {}
        if request.name is not None:
            update_data["name"] = request.name
        if request.enabled is not None:
            update_data["enabled"] = request.enabled
        if request.schedule is not None or request.timezone is not None:
            update_data["schedule"] = {"kind": "cron"}
            if request.schedule is not None:
                update_data["schedule"]["expr"] = request.schedule
            if request.timezone is not None:
                update_data["schedule"]["tz"] = request.timezone
        if (
            request.command is not None
            or request.timeout_secs is not None
            or request.model is not None
            or request.runtime is not None
        ):
            # 先获取现有任务，保留其他 payload 字段
            existing_job = await cron_api.get_job(task_id)
            if existing_job:
                update_data["payload"] = existing_job.payload.copy()
                # 更新 message 字段（kind 由引擎层根据 message 前缀自动检测）
                if request.command is not None:
                    update_data["payload"]["message"] = request.command
                if request.timeout_secs is not None:
                    update_data["payload"]["timeout_secs"] = request.timeout_secs
                if request.model is not None:
                    update_data["payload"]["model"] = request.model
                if request.runtime is not None:
                    update_data["payload"]["runtime"] = request.runtime
                # engine_properties 不在 payload 内（由各引擎按需展平），而 relay 的
                # cron.update 对 payload 是整体替换，因此这里须把现存 engine_properties
                # 原样带回，避免改 message/timeout/model/runtime 时丢掉 reuse_session 等
                # 引擎特有参数。仅当本次未显式提供 engine_properties 时才回带。对 openclaw /
                # claude_code 等不使用 engine_properties 的引擎是 no-op（其值为 None）。
                if request.engine_properties is None and existing_job.engine_properties:
                    update_data["engine_properties"] = existing_job.engine_properties
            else:
                raise HTTPException(status_code=404, detail="Task not found")

        # 处理 notify 更新（支持部分更新）
        if request.notify is not None:
            notify_patch = CronNotifyPatch()
            if request.notify.enabled is not None:
                notify_patch.enabled = request.notify.enabled
            if request.notify.user_ids is not None:
                notify_patch.user_ids = request.notify.user_ids
            update_data["notify"] = notify_patch

        if request.engine_properties is not None:
            update_data["engine_properties"] = request.engine_properties.model_dump(
                exclude_none=True
            )

        if not update_data:
            raise HTTPException(status_code=400, detail="No fields to update")

        update_req = UpdateJobRequest(**update_data)
        _bump_input_epoch(cron_api)
        job = await cron_api.update_job(task_id, update_req)
        _bump_input_epoch(cron_api)
        _remember_input(cron_api, job)
        return {"success": True, "data": job.model_dump(), "warning": warning}

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.delete("/{task_id}")
async def delete_task(task_id: str):
    """
    删除定时任务
    DELETE /api/scheduled-tasks/{task_id}
    """
    log.info(f"[delete_task] DELETE /api/cron/{task_id}")
    warning = check_capability(Capability.CRON_DELETE)
    try:
        cron_api = get_cron_api()
        _bump_input_epoch(cron_api)
        success = await cron_api.remove_job(task_id)

        if not success:
            raise HTTPException(
                status_code=404, detail="Task not found or delete failed"
            )

        _bump_input_epoch(cron_api)
        _inputs.get(cron_api, {}).pop(task_id, None)
        return {"success": True, "message": "Task deleted", "warning": warning}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post("/{task_id}/run")
async def run_task(
    task_id: str,
    force: bool = False,
):
    """
    立即执行定时任务
    POST /api/scheduled-tasks/{task_id}/run?force=false

    """
    log.info(f"[run_task] POST /api/cron/{task_id}/run force={force}")
    warning = check_capability(Capability.CRON_RUN)
    try:
        cron_api = get_cron_api()
        result = await cron_api.run_job(task_id, force)
        return {"success": True, "data": result, "warning": warning}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post("/auto-initiate/run-single")
async def run_single_auto_initiate(request: RunSingleAutoInitiateRequest):
    """为单个需求/工作项直接发起会话，跳过批量查询/过滤。

    POST /api/cron/auto-initiate/run-single
    """
    log.info(
        "[run_single_auto_initiate] work_item_url=%s, user_id=%s, agent_id=%s",
        request.work_item_url,
        request.user_id,
        request.agent_id,
    )
    try:
        from engine.community.manager import EngineManager

        manager = EngineManager.get_instance()
        engine = manager._require_engine()
        plugin = getattr(engine, "auto_initiate", None)
        if plugin is None:
            raise HTTPException(
                status_code=501, detail="AutoInitiate not supported by current engine"
            )

        result = await plugin.execute_single(
            work_item_url=request.work_item_url,
            user_id=request.user_id,
            agent_id=request.agent_id,
            workflow=request.workflow,
            append_message=request.append_message,
            model=request.model,
        )

        from dataclasses import asdict

        return {"success": True, "data": asdict(result)}
    except HTTPException:
        raise
    except Exception as e:
        log.exception("[run_single_auto_initiate] failed")
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/{task_id}/runs")
async def get_task_runs(task_id: str, limit: int = 20):
    """
    获取任务的执行历史。runs 是执行记录，input 仅供展示上次读取的任务配置。
    缓存未命中时 input 为 null，其他客户端修改后可能过期，不能作为历史执行输入。
    GET /api/cron/{task_id}/runs?limit=20
    """
    log.info(f"[get_task_runs] GET /api/cron/{task_id}/runs limit={limit}")
    warning = check_capability(Capability.CRON_HISTORY)
    try:
        cron_api = get_cron_api()

        input_command = _inputs.get(cron_api, {}).get(task_id)
        async with asyncio.timeout(_RUNS_TIMEOUT_SECONDS):
            runs = await cron_api.get_runs(task_id, limit)

        return {
            "success": True,
            "data": {"input": input_command, "runs": [r.model_dump() for r in runs]},
            "warning": warning,
        }
    except TimeoutError as exc:
        raise HTTPException(
            status_code=504, detail="Cron history request timed out"
        ) from exc
    except Exception as e:
        log.warning("[get_task_runs] failed for task_id=%s", task_id)
        raise HTTPException(status_code=500, detail="Failed to fetch cron runs") from e
