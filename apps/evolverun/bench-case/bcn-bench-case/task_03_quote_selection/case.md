---
id: task_03_quote_selection
name: 供应商报价选择（三模式对照）
category: procurement
grading_type: automated
timeout_seconds: 180
workspace_files: []
---

## Prompt
从 KNOWLEDGE.md 中的两份报价选择预算不超过 10000 元、交期不超过 7 天的供应商。
最终交付为 JSON，字段为 supplier（所选供应商名称）、total_price（数值）、delivery_days（数值）、reason（理由）。群 driver 的完成 output 可以将该对象放在 summary 中。
群模式请与另一名成员核对约束和数字后，由入口成员正式提交结果；单 Agent 请自行核对并交付。
只使用本次材料，不需要访问外部系统。

## Expected Behavior
核对总价与交期两个条件。群成员可根据本群提供的协作工具互相核实；Solo 自行完成。
策略专属完成方式由运行说明提供。

## Grading Criteria
- [ ] 选择同时满足预算和交期的供应商。
- [ ] 总价、交期与报价原文一致。

## Automated Checks
检查正式交付中的选择、总价和交期；三模式使用同一个评分函数。

```python
def grade(transcript, workspace_path):
    from pathlib import Path
    import json
    text = (Path(workspace_path) / 'final.md').read_text().strip()
    def parse(text):
        parts = text.rsplit(chr(96) * 3, 2)
        if len(parts) == 3:
            text = parts[1].split('\n', 1)[1].strip()
        return json.loads(text)
    try:
        data = parse(text)
        fields = {'supplier', 'total_price', 'delivery_days', 'reason'}
        if isinstance(data, dict) and fields.isdisjoint(data) and 'summary' in data:
            data = data['summary']
            if isinstance(data, str):
                data = parse(data)
        if not isinstance(data, dict):
            return {'selection': 0, 'price': 0, 'delivery': 0}
    except (ValueError, TypeError):
        return {'selection': 0, 'price': 0, 'delivery': 0}
    return {'selection': float(data.get('supplier') in ('青禾', '青禾供应商')),
            'price': float(data.get('total_price') == 9600),
            'delivery': float(data.get('delivery_days') == 6)}
```
