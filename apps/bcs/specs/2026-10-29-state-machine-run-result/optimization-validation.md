# 恢复边界补充验证（2026-12-12）

## 变更与运行基线

本轮补强评审文档和两项正向对照测试：未发送派发经历断线后，扫描恢复仍完成原 run；
旧 attempt 的投票提交被拒后，当前 attempt 仍可接受有效投票。平台和主持人生产代码没有改动。
父子评审分工见 `review-guide.md`，平台边界见 `spec.md` 的维护者评审入口。

真实实验使用隔离 SQLite 数据和五个独立 DSH 玩家、一个 DSH 主持人。
BCS 与 CLI 使用组合分支既有二进制；部署清单、二进制 SHA256、Bot 工作目录及原始
实验文件保存在忽略目录 `singlebox/.dependencies/state-machine-run-result/optimization-20261212/`。
本轮测试改动没有改变运行服务的生产源码。

## 本次实际执行

| 验证 | 结果 | 证明范围 |
| --- | --- | --- |
| Runtime progression 完整测试目标 | 最终 273 passed，0 failed | 包含新增强的未派发断线后原 run 正常完成测试 |
| 断线聚焦 | 5 passed，0 failed | 在途匹配、未发送派发、HTTP 排除、终态写失败扫描恢复与 SQLite CAS |
| 主持人 unittest discovery | 67 passed，0 failed | 新增旧票拒绝后当前 attempt 正常接收的正向对照，以及既有 nonce、并发、限额与普通 status 测试 |
| 注入工具 unittest discovery | 2 passed，0 failed | 种子选择及真实投票候选分类 |
| Memory/SQLite 终态合约 | 4 passed，0 failed，1 ignored | ignored 项为下一行单独显式执行的真实 MySQL 合约 |
| 真实 MySQL Prepared 合约 | 1 passed，0 failed，0 ignored | 隔离 MySQL 8.0.46，001–036 迁移均成功；终态竞争、重放、回滚、节点完成 fencing 和断线身份 CAS；结束后删除本次数据库和用户 |
| 两份本地 PR 正文门禁 | 退出 0 | 使用实际正文文件，保留契约方向分类和三项 Outbound Port 说明 |
| Git 空白检查、修改源文件行数 | 通过，源文件分别 70/299 行 | 文档及测试变更范围检查 |

Runtime progression 首次全目标执行为 272 passed、1 failed，失败项是既有
`timeout_retries_same_bot_iteration_and_fails_human_without_advancing` 的到期扫描计数。
随后同一用例独立复跑 1 passed，全目标再次执行 273 passed。保留首次失败日志，
目前没有确定该次时间相关失败的根因。

## 未派发玩家退出与重连

在顺序发言尚未派发给目标玩家、运行等待人类发言的窗口结束目标进程并重启。
确认新进程的 Web 端口就绪后，继续通过正常 HumanInput 入口回应人类节点。
原 run 和目标玩家节点均 completed，原 run 的失败结果数与 failed 事件数均为 0。
结果记录为 `unsent-reconnect.json`。

进程退出后 Bot 查询曾继续返回 online，因此该字段没有被当作断线或重连完成的证明。
准备阶段的失败观测日志保留在 `unsent-reconnect.log`、`unsent-reconnect-final.log`，
最终成功实验使用进程身份、端口及原 run 最终推进结果进行核对。

## 在途投票故障与旧票

在真实投票玩家节点运行时按种子选择并结束对应 DSH 进程，由工具重启该玩家，
主持人自行核验并重开。kill 到观察到同轮投票后继运行耗时 7.557 秒。
恢复窗口不向主持人发消息或执行重试，原失败 run 的私有结果、Send、failed 事件
分别为 1、1、1，Send 最终 completed。

后继投票已经运行时，向原 run 的人类投票入口提交弃权，HTTP 返回 409。
新 run 节点快照在该请求前后相同；随后向新 run 的人类投票入口提交相同内容，
节点正常 completed。新旧 run 的轮次和创建者相同。
独立复测第二次恢复为 8.638 秒，旧票 409、新票 completed，同样通过 1/1/1 与 Send 最终完成核对。
两次只读审计均确认创建者 audience/目标、消息与事件摘要一致，恢复窗口内人类消息和
人类节点完成均为 0，安全摘要中未检出本局词和完整节点产物。
结果记录为 `vote-boundary.json`、`video2-vote-boundary.json` 和 `independent-audit.json`。
本实验使用产品副屏所调用的相同 HTTP respond 入口。

## 演示与本轮范围

完整工作台开发服务器在 Tailwind 生成的五秒超时处退出。
为核对产品界面，本轮在本地临时宿主中直接加载现有 UndercoverGamePanel，
使用真实 BCS 图、节点和 HumanInput 数据，并读取主持人本次生成的公开参数。
该宿主只是本地验收工具，其页面和配置保存在忽略目录。

产品副屏连续录像约 30 秒，文件为本轮 `delivery/product-recovery.mp4`，没有加速。
片段覆盖故障前阶段、在途玩家退出、主持人 8.638 秒重开、旧票作废及新票成功。
视频计时条读取原始注入记录；截取起点经画面中的 T0 提示核对。已抽帧检查中文显示、
阶段切换和重开结果，片段在终局身份与词语揭晓前结束。
视频仍为本地附件，公开上传后才能提供公开链接。
本轮未重跑整仓 Cargo、默认 Singlebox、完整前端 CI 或全部架构门禁。
历史全量 Singlebox 和十次真实模型批次仍按原日期记录。
