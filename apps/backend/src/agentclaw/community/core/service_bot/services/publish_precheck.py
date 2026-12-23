"""Compose read-only publication checks for an authorized service Bot."""
import asyncio
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agentclaw.community.kernel.build_ignore import BuildIgnoreError, normalize_build_ignore_path
from agentclaw.community.kernel.file_count import FileCountError, FileCountQuery
from agentclaw.community.kernel.publish_ignore import PublishIgnoreError, PublishIgnoreQuery
from agentclaw.community.log import get_logger

logger = get_logger()
COUNT = "ARTIFACT_FILE_COUNT"
LINKS = "SYMLINK_CONFLICT"
TOTAL_SECONDS = 32
ITEM_SECONDS = {COUNT: 15, LINKS: 35}


class PublishPrecheckRequest(BaseModel):
    """Check the current draft before building."""

    model_config = ConfigDict(extra="forbid")
    stage: Literal["verify", "online"] = Field(description="Target publication environment.")


def _solution(kind, title, description, action="OPEN_DIALOG"):
    return dict(type=kind, title=title, description=description, action_type=action,
                requires_rebuild=False)


def _item(key, execution_status, status, reason, message, result=None, solutions=()):
    return dict(check_id=key, check_name="发布物文件数量检查" if key == COUNT else "软链冲突检查",
                scope="DRAFT" if key == COUNT else "TARGET_INSTANCES",
                status=status, decision=status, execution_status=execution_status,
                reason_code=reason, message=message,
                result=result or {}, solutions=list(solutions))


def _failure(key, reason, status="FAILED", result=None):
    return _item(key, status, "WARN", reason, "检查未完成，请核对环境后重试",
                 result, [_solution("RETRY_CHECK", "重新检查", "确认实例可用后重试", "RETRY")])


def _counts(data):
    rows = data["results"]
    # A draft with multiple replicas is one logical source. Never sum copies.
    valid = [r for r in rows if r["status"] == "success"]
    if not valid:
        return _failure(COUNT, "count_unavailable", "TIMEOUT" if any(
            r["status"] == "timeout" for r in rows) else "FAILED")
    largest = max(valid, key=lambda r: r["file_count"])
    complete = len(valid) == len(rows) and all(
        r["complete"] and r["file_count"] == largest["file_count"] for r in valid)
    result = dict(file_count=largest["file_count"], skills_local_file_count=largest["skills_local_file_count"],
                  complete=complete, ignore_revision=data["ignore_revision"])
    if not complete:
        return _failure(COUNT, "incomplete_draft_count", "PARTIAL", result)
    large = result["file_count"] > 6000
    return _item(COUNT, "SUCCESS", "WARN" if large else "PASS",
                 "draft_count_high" if large else "draft_count",
                 "草稿有效文件数超过 6000，建议减少发布文件" if large else "当前草稿有效文件数", result,
                 [_solution("ADD_BUILD_IGNORE", "配置构建排除项", "保存后重新预检")])


def _conflicts(data, engine):
    rows = data["results"]
    checked = [r for r in rows if r["status"] == "success"]
    paths = sorted({p for r in checked for p in r["conflicts"]})
    # These roots are validated before publish ignores take effect.
    mandatory = {"workspace", "workspace/skills", "workspace/skills-pool", "claude", "claude/skills"}
    mandatory.update({"workspace/config", "workspace/config/mcporter.json"})
    if engine == "openclaw":
        mandatory.update({"openclaw.json", "openclaw_verify.json", "openclaw_online.json", "openclaw_eval.json"})

    def can_ignore(path):
        try:
            return path not in mandatory and normalize_build_ignore_path(path) == path
        except BuildIgnoreError:
            return False

    conflicts = [dict(path=p, can_ignore=can_ignore(p)) for p in paths]
    result = dict(instance_count=len(rows), checked_instance_count=len(checked),
                  conflict_count=len(paths), conflicts=conflicts)
    partial = len(checked) != len(rows)
    if not paths and (not checked or partial):
        return _failure(LINKS, "incomplete_target_scan", "PARTIAL" if checked else "FAILED", result)
    if not paths:
        return _item(LINKS, "SUCCESS", "PASS", "no_conflict", "未发现软链冲突", result)
    solutions = []
    if any(c["can_ignore"] for c in conflicts):
        solutions.append(_solution("ADD_BUILD_IGNORE", "配置构建排除项", "排除不需要的路径后重新预检"))
    solutions.append(_solution("MANUAL_FIX", "人工处理软链", "核对链接用途和数据后恢复正常路径", "SHOW_GUIDE"))
    return _item(LINKS, "PARTIAL" if partial else "SUCCESS", "STOP", "symlink_conflict", f"发现 {len(paths)} 个软链冲突", result, solutions)


async def run(bot_id, entity_id, actor, request_id, body, counts, links):
    clock = asyncio.get_running_loop().time
    start = clock()
    deadline = start + TOTAL_SECONDS

    query = FileCountQuery(bot_id, entity_id, "draft", ".", request_id, "effective", timeout_seconds=10.0)
    try:
        async with asyncio.timeout_at(deadline):
            policy = await counts.prepare_draft(query, actor)
    except Exception as exc:
        if isinstance(exc, FileCountError) and exc.code in {"permission_denied", "bot_not_found", "not_service_bot"}:
            raise
        logger.warning("precheck.policy_failed id=%s error=%s", request_id, type(exc).__name__)
        policy = None

    async def check(key):
        began = clock()
        progress = []
        try:
            async with asyncio.timeout_at(min(deadline, began + ITEM_SECONDS[key])):
                if policy is None:
                    item = _failure(key, "policy_unavailable")
                elif key == COUNT:
                    item = _counts(await counts.query(query, actor, is_admin=False, policy=policy))
                else:
                    target = PublishIgnoreQuery(bot_id, entity_id, body.stage, request_id)
                    item = _conflicts(await links.draft_symlinks(target, policy, actor, progress=progress),
                                      policy.engine)
        except TimeoutError:
            partial = _conflicts({"results": progress}, policy.engine) if progress else None
            result = partial["result"] if partial else {}
            checked = result.get("checked_instance_count", 0)
            logger.warning("precheck.timeout id=%s item=%s budget_s=%s checked=%d total=%d",
                           request_id, key, ITEM_SECONDS[key], checked, len(progress))
            if partial and partial["status"] == "STOP":
                item = dict(partial, execution_status="PARTIAL", reason_code="check_timeout")
            else:
                item = _failure(key, "check_timeout", "PARTIAL" if checked else "TIMEOUT", result)
        except (FileCountError, PublishIgnoreError) as exc:
            if exc.code in {"permission_denied", "bot_not_found", "not_service_bot"}:
                raise
            if key == LINKS and exc.code in {"stage_not_bound", "no_current_instances"}:
                item = _item(key, "SKIPPED", "PASS", exc.code, "当前阶段暂无目标实例")
            else:
                item = _failure(key, exc.code)
        except Exception as exc:
            logger.warning("precheck.failed id=%s item=%s error=%s", request_id, key, type(exc).__name__)
            item = _failure(key, "operation_failed")
        item["duration_ms"] = int((clock() - began) * 1000)
        logger.info("precheck.item id=%s stage=%s item=%s status=%s execution=%s reason=%s duration_ms=%s",
                    request_id, body.stage, key, item["status"], item["execution_status"],
                    item["reason_code"], item["duration_ms"])
        return item

    items = await asyncio.gather(check(COUNT), check(LINKS), return_exceptions=True)
    for item in items:
        if isinstance(item, BaseException):
            raise item
    statuses = [i["status"] for i in items]
    status = max(statuses, key=("PASS", "WARN", "STOP").index)
    summary = dict(total=len(items), passed=sum(i["execution_status"] == "SUCCESS" and i["status"] == "PASS"
                                                for i in items),
                   warning=statuses.count("WARN"), blocked=statuses.count("STOP"),
                   skipped=sum(i["execution_status"] == "SKIPPED" for i in items),
                   failed=sum(i["execution_status"] in {"FAILED", "TIMEOUT", "PARTIAL"} for i in items))
    return dict(precheck_id=request_id, **body.model_dump(), items=items, summary=summary,
                status=status, decision=status,
                duration_ms=int((clock() - start) * 1000))
