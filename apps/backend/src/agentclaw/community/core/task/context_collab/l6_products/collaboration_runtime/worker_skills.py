"""Repository lookup policy for the four standard, name-only task operations.

Scope it to a single Host call, not task text, caller bindings or proxy logging.
The runtime supplies the frozen operation set across async and to_thread hops.
"""

from contextlib import contextmanager
from contextvars import ContextVar

from ...l4_context_primitives.task_handoff import SkillBinding


STANDARD = {
    "read_dependencies": "context-collab-task-context",
    "plan_next": "context-collab-relay-next",
    "report_final": "context-collab-task-report",
    "report_error": "context-collab-task-report",
}
_DEFAULTS = [SkillBinding(op, name).to_dict() for op, name in STANDARD.items()]
_ENABLED = ContextVar("task_repository_skills", default=False)


def standard_operations(bindings):
    return len(bindings) == len(_DEFAULTS) and all(b in bindings for b in _DEFAULTS)


@contextmanager
def worker_skill_scope(recruitment):
    enabled = (
        isinstance(recruitment, dict)
        and (
            recruitment.get("version") == 2
            or (recruitment.get("version") == 1 and recruitment.get("scenario") == "task")
        )
        and recruitment.get("worker_skills") == "openclaw-repo@1"
    )
    token = _ENABLED.set(enabled)
    try:
        yield
    finally:
        _ENABLED.reset(token)


def repository_allowed(bindings):
    return _ENABLED.get() and standard_operations(bindings)


def repository_instruction(roots):
    lines = [
        "仅执行当前冻结的 operation 与 task_id/attempt_id 授权。本棒不可重建根任务或自行拉群。",
        "已激活时使用唯一有效的同名绑定。仅未激活且宿主允许时按需读取下列 SKILL.md，"
        "只读取当前所需 Skill 的完整绝对路径，不枚举目录、不扫描仓库、不搜索同名包。按先后顺序选首个受信、可读且名称匹配的包，脚本及引用相对命中包目录解析。",
        "路径不是授权。无授权、明确拒绝、同名冲突或校验失败不得改走其他路径。"
        "必要包均不可读则停止并说明阻塞；有可用且获准的报告能力才提交 report_blocked。",
    ]
    for name in dict.fromkeys(STANDARD.values()):
        ops = [op for op, skill in STANDARD.items() if skill == name]
        lines.append(f"{' / '.join(ops)}：")
        for root in (roots.pool_repo, roots.legacy_repo):
            lines.append(f"{root}/infra/task-context-collab/{name}/SKILL.md")
    lines.append(
        "先 read_dependencies 读取冻结交接；仅持有效 relay_grant 时可 plan_next，"
        "成功分支先提交接力或结束提案，再 report_final。失败如实 report_error。"
    )
    return "\n".join(lines)
