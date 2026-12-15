"""L4 task/attempt identity and frozen task handoff. No L5/L6 dependency."""

from dataclasses import dataclass, asdict
from hashlib import sha256
import json
import re

from ..errors import ContextCollabValidationError as Invalid

OPERATIONS = ("read_dependencies", "report_final", "report_error", "plan_next")


def canonical(value):
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


@dataclass(frozen=True)
class SkillBinding:
    operation: str
    skill_name: str
    # Only historical frozen handoffs carry an exact source/version. New
    # platform configuration and dispatches bind the active skill by name.
    skill_version: str | None = None
    skill_ref: str | None = None
    protocol_ref: str = "context-collab/task-commands@1"

    def __post_init__(self):
        if any(
            type(v) is not str
            for v in (
                self.operation,
                self.skill_name,
                self.protocol_ref,
            )
        ):
            raise Invalid("handoff skill binding values must be strings")
        if self.operation not in OPERATIONS or not re.fullmatch(
            r"[a-z0-9][a-z0-9_-]{0,127}", self.skill_name
        ):
            raise Invalid("invalid handoff skill name/operation")
        if self.protocol_ref != "context-collab/task-commands@1":
            raise Invalid("incompatible handoff skill protocol")
        if self.skill_version is not None or self.skill_ref is not None:
            if (
                type(self.skill_version) is not str
                or not self.skill_version
                or self.skill_version == "latest"
                or len(self.skill_version) > 64
                or type(self.skill_ref) is not str
                or not self.skill_ref
            ):
                raise Invalid("legacy skill binding requires exact source/version")

    @classmethod
    def from_dict(cls, value):
        fields = {"operation", "skill_name", "protocol_ref"}
        legacy = {"skill_version", "skill_ref"}
        if type(value) is not dict or set(value) not in (fields, fields | legacy):
            raise Invalid("invalid handoff skill binding fields")
        if "skill_version" in value and (
            value["skill_version"] is None or value["skill_ref"] is None
        ):
            raise Invalid("legacy skill binding requires exact source/version")
        return cls(**value)

    def to_dict(self):
        value = asdict(self)
        if self.skill_version is None:
            del value["skill_version"], value["skill_ref"]
        return value


@dataclass(frozen=True)
class HandoffSkillBindings:
    bindings: tuple[SkillBinding, ...]

    def __post_init__(self):
        names = [b.operation for b in self.bindings]
        sources = {}
        for binding in self.bindings:
            identity = (binding.skill_version, binding.skill_ref, binding.protocol_ref)
            if (
                binding.skill_name in sources
                and sources[binding.skill_name] != identity
            ):
                raise Invalid("skill name maps to conflicting exact sources/versions")
            sources[binding.skill_name] = identity
        if len(set(names)) != len(names) or not set(OPERATIONS[:3]) <= set(names):
            raise Invalid("three base handoff skill operations are required")

    def for_task(self, relay: bool):
        operations = [
            b.to_dict() for b in self.bindings if relay or b.operation != "plan_next"
        ]
        if relay and not any(v["operation"] == "plan_next" for v in operations):
            raise Invalid("distributed relay requires plan_next skill binding")
        return operations


@dataclass(frozen=True)
class TaskHandoffPayload:
    task_id: str
    attempt_id: str
    task_revision: int
    trace: str
    task: str
    predecessor_tasks: str
    operations: tuple[SkillBinding, ...]
    execution_context: str
    relay_grant: str | None = None
    schema: str = "context-collab/task-handoff@1"

    def __post_init__(self):
        if (
            not self.task_id
            or not self.attempt_id
            or type(self.task_revision) is not int
            or self.task_revision < 1
        ):
            raise Invalid("invalid task/attempt identity")
        HandoffSkillBindings(self.operations).for_task(self.relay_grant is not None)
        if self.relay_grant is None and any(
            b.operation == "plan_next" for b in self.operations
        ):
            raise Invalid("non-relay task cannot receive next capability")
        for value in (
            self.trace,
            self.task,
            self.predecessor_tasks,
            self.execution_context,
        ):
            json.loads(value)

    def to_dict(self):
        result = asdict(self)
        for key in (
            "trace",
            "task",
            "predecessor_tasks",
            "execution_context",
            "relay_grant",
        ):
            result[key] = json.loads(result[key]) if result[key] is not None else None
        result["operations"] = [v.to_dict() for v in self.operations]
        result["payload_digest"] = sha256(canonical(result).encode()).hexdigest()
        return result

    @classmethod
    def from_dict(cls, data):
        keys = {
            "task_id",
            "attempt_id",
            "task_revision",
            "trace",
            "task",
            "predecessor_tasks",
            "operations",
            "execution_context",
            "relay_grant",
            "schema",
            "payload_digest",
        }
        if (
            type(data) is not dict
            or set(data) != keys
            or data["schema"] != "context-collab/task-handoff@1"
        ):
            raise Invalid("invalid frozen handoff schema")
        fields = {k: v for k, v in data.items() if k != "payload_digest"}
        if sha256(canonical(fields).encode()).hexdigest() != data["payload_digest"]:
            raise Invalid("frozen handoff digest mismatch")
        for key in (
            "trace",
            "task",
            "predecessor_tasks",
            "execution_context",
            "relay_grant",
        ):
            fields[key] = canonical(fields[key]) if fields[key] is not None else None
        fields["operations"] = tuple(
            SkillBinding.from_dict(v) for v in fields["operations"]
        )
        return cls(**fields)

    def render_task(self):
        task = json.loads(self.task)
        required = {"objective", "acceptance", "constraints", "need_manual_review"}
        if (
            type(task) is not dict
            or not required <= set(task)
            or type(task["objective"]) is not str
            or not task["objective"]
            or type(task["acceptance"]) is not list
            or any(type(item) is not str for item in task["acceptance"])
            or type(task["constraints"]) is not dict
            or type(task["need_manual_review"]) is not bool
        ):
            raise Invalid("invalid frozen task document for rendering")
        lines = [f"目标：{task['objective']}"]
        acceptance = task["acceptance"]
        if acceptance:
            lines.append("验收要求：")
            lines.extend(f"{index}. {item}" for index, item in enumerate(acceptance, 1))
        else:
            lines.append("验收要求：无")
        lines.append("约束：")
        labels = {
            "namespace": "任务命名空间",
            "completion": "完成策略",
            "quorum": "通过人数门槛",
        }
        for key, value in task["constraints"].items():
            label = labels.get(key, key)
            if key == "quorum" and value is None:
                value = "无"
            elif key == "completion":
                descriptions = {
                    "all": "all（全部成员完成）",
                    "quorum": "quorum（按通过人数门槛完成）",
                }
                value = descriptions.get(value, value)
            elif not isinstance(value, str):
                value = json.dumps(value, ensure_ascii=False, sort_keys=True)
            lines.append(f"- {label}：{value}")
        manual_review = task["need_manual_review"]
        lines.append(f"需要人工审核：{'是' if manual_review else '否'}")
        return lines

    def render(self):
        operations = {v.operation: v for v in self.operations}
        labels = {
            "read_dependencies": "获取任务执行最新上下文、前序依赖节点及其产物信息",
            "report_final": "上报最终产物",
            "report_error": "上报执行异常或任务阻塞",
            "plan_next": "规划下一棒接力任务",
        }
        lines = [
            f"你的 task id 是：{self.task_id}",
            f"你的 task 本次 attempt id 是：{self.attempt_id}",
            "",
        ]
        for operation, binding in operations.items():
            name = binding.skill_name
            if binding.skill_version is not None:
                name += "@" + binding.skill_version
            lines.append(
                f"当你需要{labels[operation]}的时候，使用 {name} skill 的 {operation} 操作。"
            )
            if operation == "report_error":
                lines.append(
                    f"当任务进行不下去（例如需要 Human 确认）时，使用 {name} skill 的 "
                    "report_blocked 操作上报状态 RUN_BLOCKED，并给出具体 reason。"
                )
        lines.extend(
            [
                "上述操作必须使用本消息的 task_id 和 attempt_id，不使用前序任务身份。",
                "",
                "本次任务信息如下：",
                *self.render_task(),
            ]
        )
        if self.relay_grant is not None:
            lines.append(
                "下一棒仅可按许可提出 single/open 提案；完成总体目标时提交 finish，平台验证后才派发。"
            )
        return "\n".join(lines)
