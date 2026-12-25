# #3389 相对 #3366 的评审指南

## 实现与增量

#3366 负责异常终态事务、定向 Send、公开事件、创建者查询、断线判定与主持人恢复。
#3389 基于父实现补充以下验证。review 前可直接比较父、子分支，避免重复评审父提交。
本轮开始时父子差异为 11 个文件、388 行新增、10 行删除；后续新增测试以实际 diff 为准。

| 增量 | 为什么需要 | 证据入口 |
| --- | --- | --- |
| 断线写入失败后 scanner 收敛 | 节点失败已经提交，但 run 终态事务失败时仍应最终失败 | `disconnect_terminal_write_failure_is_recovered_by_progression_scanner` |
| status 与提交边界 | 查询不能消耗重试额度；事实在查询后变化时不得错误重开；重复唤醒只提交一次 | `test_run_recovery.py` 的 ordinary status、open rechecks、concurrent duplicate 用例 |
| 不确定提交对账 | 提交响应丢失后只确认相同 nonce 的服务端运行 | `test_lost_response_with_unrelated_nonce_cannot_be_reconciled` |
| 随机在途注入 | 防止把 vote_start 或单候选冒充真实多候选投票 | `inject_player.py`、`test_inject_player.py` |
| 观测与脱敏 | 保留未观测与失败；独立核对旧 run 通知与同阶段后继，不用后继 chat-result 充当失败通知 | `record_demo.py`、`summarize_evidence.py` 与逐次验收报告 |
| R25 检查 | 输出管道 SIGPIPE 和 Cargo 失败不能误报通过 | `test_r25_discovery.py` |

## 各批次如何使用

| 批次 | 故障、计时与通过条件 | 已有结果与边界 |
| --- | --- | --- |
| 2026-11-01 真实模型 | 发言和真实玩家投票各 5 次；kill 到同轮同阶段后继 run 已运行；原失败 run 结果、Send、事件各一条并核对最终 completed | 10/10，6.732–13.626 秒；队列 off，五个自然并行投票候选；是独立故障场景 |
| 受控并发队列实验 | 使用暂停窗口保留多个实际投票候选，队列 off/enforce 各 10 次；保存实际策略、候选和种子 | 历史实验需核对原始批次和实际部署版本，再用于当前发布声明；工具参数标签本身不能证明配置 |
| 2026-11-02 mock Singlebox | 队列开关下节点失败、超时、取消和会话删除共 8 个 HTTP 场景；默认全量门禁及产物校验 | 退出 0；HTTP 166/166、CLI 66/66、变更行 61.22%；不替代真实模型恢复批次 |

## 本轮补强

增加未发送派发经历断线后能继续完成原 run 的正向验证，以及旧阶段提交被拒后
当前阶段仍可正常提交的正向对照。真实重连、产品入口旧票与视频的实跑结果另记
`optimization-validation.md`。原始数据库、日志和录像保存在忽略目录，公开摘要只发布脱敏内容。
