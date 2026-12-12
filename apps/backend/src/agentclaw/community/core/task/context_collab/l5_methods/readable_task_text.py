"""Render structured task/feedback data without escaped JSON wrappers."""

import json


def readable_lines(value, indent: str = "") -> list[str]:
    """Unwrap stored JSON iteration context, without assuming all history is JSON."""
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (ValueError, TypeError):
            return [indent + value]
        if not isinstance(decoded, (dict, list)):
            return [indent + value]
        value = decoded
    if isinstance(value, dict):
        labels = {
            "schema_version": "上下文格式版本",
            "action": "总体动作",
            "original_content": "原始任务内容",
            "previous_context": "前一轮任务内容",
            "feedback": "历史用户反馈",
            "instruction": "已有调整指令",
            "content": "任务内容",
            "stage_adjustments": "历史逐阶段规划决策",
            "stage": "阶段",
            "type": "动作",
            "adjustment": "调整说明",
        }
        lines = []
        for key, item in value.items():
            lines.append(f"{indent}{labels.get(key, key)}：")
            lines.extend(readable_lines(item, indent + "  "))
        return lines
    if isinstance(value, list):
        lines = []
        for index, item in enumerate(value, 1):
            lines.append(f"{indent}{index}、")
            lines.extend(readable_lines(item, indent + "  "))
        return lines
    return [indent + str(value)]
