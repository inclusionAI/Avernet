"""Compose read-only publication checks for an authorized service Bot."""
import asyncio
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentclaw.community.kernel.file_count import FileCountError, FileCountQuery
from agentclaw.community.kernel.publish_ignore import PublishIgnoreError, PublishIgnoreQuery
from agentclaw.community.log import get_logger

logger = get_logger()
COUNT = "ARTIFACT_FILE_COUNT"
LINKS = "SYMLINK_CONFLICT"
TOTAL_SECONDS = 32
ITEM_SECONDS = {COUNT: 10, LINKS: 35}


class PublishPrecheckRequest(BaseModel):
    """Check draft counts before build, or also check an existing deployment target."""

    model_config = ConfigDict(extra="forbid")
    phase: Literal["BEFORE_BUILD", "BEFORE_DEPLOY"] = Field(description="Publication phase to inspect.")
    stage: Literal["verify", "online"] = Field(description="Target publication environment.")
    version: int | None = Field(default=None, strict=True, ge=1, description="Built version, required only before deploy.")

    @model_validator(mode="after")
    def check_version(self):
        if (self.phase == "BEFORE_DEPLOY") != (self.version is not None):
            raise ValueError("Supply version only for BEFORE_DEPLOY and always for that phase.")
        return self


def _solution(kind, title, description, action="OPEN_DIALOG"):
    return dict(type=kind, title=title, description=description, action_type=action,
                requires_rebuild=kind == "ADD_BUILD_IGNORE")


def _item(key, status, decision, reason, message, result=None, solutions=()):
    return dict(check_id=key, check_name="发布物文件数量检查" if key == COUNT else "软链冲突检查",
                scope="DRAFT" if key == COUNT else "TARGET_INSTANCES",
                status=status, decision=decision, reason_code=reason, message=message,
                result=result or {}, solutions=list(solutions))


def _failure(key, reason, status="FAILED", result=None):
    return _item(key, status, "WARN" if key == COUNT else "STOP", reason, "检查未完成，请核对环境后重试",
                 result, [_solution("RETRY_CHECK", "重新检查", "确认版本和实例可用后重试", "RETRY")])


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
    return _item(COUNT, "SUCCESS", "CAN_RUN", "draft_count", "当前草稿有效文件数，仅供参考", result,
                 [_solution("ADD_BUILD_IGNORE", "配置构建排除项", "修改后需重新构建")])


def _conflicts(data):
    rows = data["results"]
    checked = [r for r in rows if r["status"] == "success"]
    paths = sorted({p for r in checked for p in r["conflicts"]})
    # These roots are validated before publish ignores take effect.
    mandatory = {"workspace", "workspace/skills", "workspace/skills-pool", "claude", "claude/skills"}
    conflicts = [dict(path=p, can_ignore=p not in mandatory) for p in paths]
    result = dict(instance_count=len(rows), checked_instance_count=len(checked),
                  conflict_count=len(paths), conflicts=conflicts)
    if not checked or len(checked) != len(rows):
        return _failure(LINKS, "incomplete_target_scan", "PARTIAL" if checked else "FAILED", result)
    if not paths:
        return _item(LINKS, "SUCCESS", "CAN_RUN", "no_conflict", "未发现软链冲突", result)
    solutions = []
    if any(c["can_ignore"] for c in conflicts):
        solutions.append(_solution("ADD_PUBLISH_IGNORE", "配置发布排除项", "仅选择可忽略路径，配置作用于当前阶段所有实例"))
    if mandatory.intersection(paths):
        solutions.append(_solution("MANUAL_FIX", "人工检查受管目录", "核对链接用途和数据后恢复正常目录", "SHOW_GUIDE"))
    return _item(LINKS, "SUCCESS", "STOP", "symlink_conflict", f"发现 {len(paths)} 个软链冲突", result, solutions)


async def run(bot_id, entity_id, actor, request_id, body, counts, links):
    clock = asyncio.get_running_loop().time
    start = clock()
    deadline = start + TOTAL_SECONDS

    async def check(key):
        began = clock()
        progress = []
        try:
            async with asyncio.timeout_at(min(deadline, began + ITEM_SECONDS[key])):
                if key == COUNT:
                    query = FileCountQuery(bot_id, entity_id, "draft", ".", request_id, "effective")
                    item = _counts(await counts.query(query, actor, is_admin=False))
                elif body.phase == "BEFORE_BUILD":
                    item = _item(key, "SKIPPED", "CAN_RUN", "before_build", "构建后检查目标实例")
                else:
                    target = PublishIgnoreQuery(bot_id, entity_id, body.stage, request_id)
                    item = _conflicts(await links.symlinks(
                        target, body.version, actor, is_admin=False, progress=progress))
        except TimeoutError:
            result = _conflicts({"results": progress})["result"] if progress else {}
            checked = result.get("checked_instance_count", 0)
            logger.warning("precheck.timeout id=%s item=%s checked=%d total=%d",
                           request_id, key, checked, len(progress))
            item = _failure(key, "check_timeout", "PARTIAL" if checked else "TIMEOUT", result)
        except (FileCountError, PublishIgnoreError) as exc:
            if exc.code in {"permission_denied", "bot_not_found", "not_service_bot"}:
                raise
            item = _failure(key, exc.code)
        except Exception as exc:
            logger.warning("precheck.failed id=%s item=%s error=%s", request_id, key, type(exc).__name__)
            item = _failure(key, "operation_failed")
        item["duration_ms"] = int((clock() - began) * 1000)
        logger.info("precheck.item id=%s phase=%s item=%s status=%s reason=%s duration_ms=%s",
                    request_id, body.phase, key, item["status"], item["reason_code"], item["duration_ms"])
        return item

    items = await asyncio.gather(check(COUNT), check(LINKS), return_exceptions=True)
    for item in items:
        if isinstance(item, BaseException):
            raise item
    decisions = [i["decision"] for i in items]
    summary = dict(total=len(items), passed=sum(i["status"] == "SUCCESS" and i["decision"] == "CAN_RUN"
                                                for i in items),
                   warning=decisions.count("WARN"), blocked=decisions.count("STOP"),
                   skipped=sum(i["status"] == "SKIPPED" for i in items),
                   failed=sum(i["status"] in {"FAILED", "TIMEOUT", "PARTIAL"} for i in items))
    return dict(precheck_id=request_id, **body.model_dump(), items=items, summary=summary,
                decision=max(decisions, key=("CAN_RUN", "WARN", "STOP").index),
                duration_ms=int((clock() - start) * 1000))
