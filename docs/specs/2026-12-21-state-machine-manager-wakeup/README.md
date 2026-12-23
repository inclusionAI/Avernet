# #2610 · StateMachine 失败与取消通知交付清单

2026-12-23 · [Issue #2610](https://github.com/inclusionAI/Avernet/issues/2610) · 目标分支 `oss-camp2026` · 合并基点 `e8e220099e`

[观看 86 秒演示](demo-0744b3ab45.mp4) · [逐次验收报告](acceptance-0744b3ab45.md) · [完整联合覆盖率](regression.md)

**真实模型下，10 次随机终止玩家进程后，主持人均在 60 秒内自动重开当前阶段，卡死 0 次。** 从 SIGKILL 到首次同阶段新 Run 的中位数为 11.021 秒，最长 14.400 秒。首个后继 Run 直接完成 9/10。第 9 次重开后另一名玩家出现模型错误，批量脚本中断，主持人再次自动重开完成发言。第 10 次保留原抽签，在第 6 局执行。全部 10 个阶段最终完成。

| 实测版本 | 环境与边界 | 证据 |
| --- | --- | --- |
| `0744b3ab45` | 本机 Singlebox，六个 OpenClaw Bot 使用 `qwen4-max`。常规发言和投票各 5 次，无人工催办 | [逐次观测](acceptance-0744b3ab45.md#逐次观测)及[脱敏数据](acceptance-0744b3ab45.json) |
| `79a40f13c0` | 仅新增重跑、取消与创建者隔离测试。完整 Singlebox 使用真实服务栈与模拟模型。首轮有 7 项 BCS 断言失败，第二轮 12 个模块、后端 63/63、BCS 门禁及产物校验均通过 | [四轮记录](regression.md#四轮完整联合验证)及[覆盖率摘要](coverage-79a40f13c0.json)。最终 BCS 变更行覆盖率 **61.68%**（6,973/11,305），要求严格超过 60% |

## 逐项核对

| 要求 | 交付与验证 |
| --- | --- |
| 基线复现 | [复现记录](research.md)与[脚本](reproduce.py)。人类节点超时或主动取消后再等 60 秒，主持人仍未收到结果，正常完成对照可收到 |
| 设计与实现 | [设计文档](spec.md)说明终态事务、公开事件、私有正文、与 TaskResult 的异同和[主持人自身激活失败](spec.md#42-主持人自身激活失败)。实现入口见 [BCS 失败处理](../../../apps/bcs/crates/services/bcs-collaboration-runtime/src/runtime_failure.rs)和[主持人技能](../../../singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/SKILL.md) |
| 竞争、重放与投递资格 | [终态竞争](../../../apps/bcs/crates/services/bcs-collaboration-store/tests/support/terminal_contract.rs#L306)、[同键重放](../../../apps/bcs/crates/bootstrap/bcs/src/run_result_tests.rs#L21)、[群关闭](../../../apps/bcs/crates/bootstrap/bcs/src/run_result_tests.rs#L168)、[会话结束](../../../apps/bcs/scripts/e2e-test/run_result_story.py#L424)和[人类重跑后取消](../../../apps/bcs/scripts/e2e-test/run_result_story.py#L310) |
| 迟到产物与隐私 | [WebSocket 场景](../../../apps/bcs/scripts/e2e-test/undercover_recovery_story.py)及[实测核对](acceptance-0744b3ab45.md#通知隐私与迟到事件)。11 个失败 Run 各有一条私有通知，玩家实收 0 条。公开事件和私有正文未检出玩家词或节点产物 |
| 自动恢复与兜底 | [游戏 README](../../../singlebox/agents/6bots_undercover_game_profile/README.md)和 [SX 诊断](../../../singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/references/phase-machine.md#sx-卡住诊断)。主持人核验后按同轮最多两次重开，主动取消不重试，「卡住了」仅作最后兜底 |
| 回归与正常路径 | [Cargo 回归](regression.md#通过轮次与新增断言)通过 runtime 388 项、message-flow 693 项、CLI `custom_collaboration_test` 13 项。另见[正常完成对照](../../../apps/bcs/scripts/e2e-test/run_result_story.py#L208)及[复测命令](regression.md#复测入口) |
| AI 使用策略 | [AI 使用与核验记录](ai-usage.md)区分开发辅助、对局模型决策和脚本行为 |
| 提交与 PR | 代码、测试、报告与视频在本地分支。尚未推送，未创建 PR |

## 演示与复核

[演示视频](demo-0744b3ab45.mp4)为实测数据绘制的中文无声回放，未录制现场屏幕。H.264，1600 × 900，24 帧/秒，时长 86 秒，符合 2 分钟上限。片中慢放和跳转不影响实测计时。

| 播放位置 | 画面与来源 |
| --- | --- |
| 00:00–00:07 | 预抽玩家 P5，第 1 局第 4 席接单 |
| 00:07–00:50 | [最慢样本](acceptance-0744b3ab45.md#演示对应的最慢样本)从终止进程、私有通知、`uc status`、`open-round --retry` 到首次重开、重连和后继完成 |
| 00:50–01:04 | [第 9 次额外故障](acceptance-0744b3ab45.md#第-9-次为何重开两次)与第 10 次续测 |
| 01:04–01:16 | 全部 10 次首次重开耗时 |
| 01:16–01:26 | 人类重跑后取消、创建者通知隔离与联合门禁结果 |

在仓库根目录用 Python 3.11 及以上版本复算两批独立的预抽签、计时和计数。原始模型日志及数据库留在本机。完整联合门禁和官方产物校验需使用[完整报告目录](regression.md#复测入口)。

```bash
cd docs/specs/2026-12-21-state-machine-manager-wakeup
python3 -B verify_acceptance.py
shasum -a 256 -c <<'SHA256'
f89063eae77f2e86a736dc0d508b0df719fb4124ab68dfe7b44990b4804b1fc8  demo-0744b3ab45.mp4
1fdc46cbd28dbb409be76cdeaced14c74091bdab93d08df5c3891946544eb7cf  coverage-79a40f13c0.json
SHA256
```
