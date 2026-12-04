# 可复制的策略示例

每个目录都是一份可独立注册的示例。`strategy.py` 是上传的源码，`strategy.json` 是注册清单；Binding 不属于示例，它由测试 Bot 单独保存。

| 示例 | 实现 | 声明 |
| --- | --- | --- |
| HelloWorld：只返回摘要，不需要模型 | [strategy.py](hello-world/strategy.py) | [strategy.json](hello-world/strategy.json) |
| Persona：只对授权的人设文件提出更新候选 | [strategy.py](persona-edit/strategy.py) | [strategy.json](persona-edit/strategy.json) |
| Skill：只对授权的本地 Skill 提出更新候选 | [strategy.py](skill-edit/strategy.py) | [strategy.json](skill-edit/strategy.json) |

从任一目录起步：复制整个目录，给新策略取一个 `dev/<name>`，在 `Strategy.run(ctx)` 中改行为，在清单中声明匹配的能力和范围。Persona 和 Skill 的入口会检查本次 Run 的范围，再调用通用 Worker 已提供的 [BehaviorRefinement](../../src/avernet_evolution/core/evolution_strategy/strategies/behavior_refinement.py)：读取获准的 Markdown 和会话证据、请求模型提出修改、验证并提交候选。它们不自动 Apply。只改示例源码不需要重建包含该依赖的 Worker。

从 Avernet 根目录，在安装了对应 SDK 并配置了本机注册令牌和端口的环境中：

```bash
python -m avernet_evolution.register_strategy apps/evolution/examples/strategies/persona-edit apps/evolution/examples/strategies/skill-edit
```

每个目录返回一个 `strategy_ref`。同一清单、源码和 Worker 镜像 digest 重复注册，返回同一 ref；改源码会得到新版本。旧 Binding 不会自动切换，旧 Run 不会重跑。如何选 ref、设置匹配的范围并运行，见[接口参考 §1–3](../../docs/strategy-api-reference.zh-CN.md)。
