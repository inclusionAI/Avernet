# #2610 复核与复测

目标分支为 `origin/oss-camp2026`，本轮合并基点为 `e8e220099e`。需求、事务边界和恢复限制见[设计](spec.md)，原始故障见[基线复现](research.md)。

## 随机中断玩家

[进程测试](../../../apps/bcs/scripts/e2e-test/undercover_disconnects.py)在本机启动隔离的 BCS 和 SQLite。每次从五名玩家中等概率、有放回地选择一人，让独立子进程持有该玩家的 WebSocket。收到派发并确认数据库里对应的请求仍在等待且没有产物后，测试向子进程发送 SIGKILL。主持人由脚本驱动，收到私有 Send 后实际执行技能和 CLI，无模型调用。

计时从终止玩家前开始，到技能确认同轮、同阶段的后继 Run 为止。十次在各自独立的对局中连续执行，遇到失败即停。2026-12-23 的完整一轮如下，玩家编号按连接顺序排列。

| 次序 | 阶段 | 抽中玩家 | 重开耗时（秒） |
| ---: | --- | --- | ---: |
| 1 | 发言 | P5 | 6.558 |
| 2 | 投票 | P5 | 7.870 |
| 3 | 发言 | P5 | 8.004 |
| 4 | 投票 | P1 | 7.459 |
| 5 | 发言 | P5 | 5.595 |
| 6 | 投票 | P5 | 6.114 |
| 7 | 发言 | P2 | 4.330 |
| 8 | 投票 | P4 | 5.622 |
| 9 | 发言 | P3 | 4.702 |
| 10 | 投票 | P5 | 6.158 |

十次均在 60 秒内重开，卡死、人工催办和重复重开均为 0。每次只扣一次预算，重放未触发新 Run，旧回调没有写入产物，后继 Run 全部完成。投票组还模拟提交成功但丢失 CLI 回执。调试时曾因测试进程切换连接出错而中止，修正后从第一项重新抽签、计数。

## 专项检查

- Rust 九个服务、存储及适配器包共 2,060 项通过，含 `bcs-collaboration-runtime` 388 项、`bcs-message-flow` 693 项。默认忽略 17 项，其中 3 项在独立的 MySQL 8.4.13 空库补跑通过。协作存储覆盖两版编译器、Text 和 Prepared 两种协议，另两项覆盖消息投递与事件存储。测试结束后已清理临时实例。
- 装配库 370 项通过、1 项忽略。原生 HTTP 会话及创建者授权 17 项、API HTTP 路由 14 项通过。`bcs-cli` 共 281 项通过、2 项忽略，其中 `custom_collaboration_test` 13 项全部通过。
- [存储](../../../apps/bcs/crates/services/bcs-collaboration-store/tests/support/terminal_contract.rs)检查终态竞争、事务回滚、租约接管和过期写回。[交接](../../../apps/bcs/crates/bootstrap/bcs/src/run_result_tests.rs)检查接收者资格、排队容量、重复交接、策略变化和回执不明的处理。
- [HTTP](../../../apps/bcs/scripts/e2e-test/run_result_story.py)覆盖失败、超时、主动取消、正常完成、关闭会话、进程重启和创建者授权。19 项通过。并行编译期间有一次在创建 Run 时返回 409，尚未执行关闭会话步骤。目标分支已有前台启动与后台扫描竞争同一 pending Run 的路径。保留原断言，完整重跑通过。
- [历史](../../../apps/bcs/scripts/e2e-test/group_history_story.py)检查时间前缀、空白和分页情况下的私有结果过滤，2 项通过。事件目录和相关 OpenAPI 契约 32 项通过，副屏 4 组测试通过。
- [WebSocket](../../../apps/bcs/scripts/e2e-test/undercover_recovery_story.py)覆盖断线宽限、延迟回调、失败与结算的先后顺序、重复激活、取消和预算耗尽。首次并行运行有一次在第一轮投票应答时返回 409，尚未到达下一轮的取消步骤。保留原断言，完整重跑 22 项通过。
- [主持人测试](../../../singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/tests/test_run_recovery.py)所在套件的 91 项测试及 87 个子测试通过。使用目标分支的 Singlebox 启动脚本验证了技能安装、重启和刷新。

## 复测命令

在仓库根目录运行。使用 Rust 1.94、Python 3.12、pytest、PyYAML、jsonschema、referencing 和 websockets 16。进程测试需要本机回环端口。各套件包含交叉用例，统计不相加。

```bash
(
  cd apps/bcs
  cargo build --locked -p bcs -p bcs-cli
  cargo test --locked --no-fail-fast -p bcs-collaboration-runtime -p bcs-message-flow \
    -p bcs-collaboration-store -p bcs-message-store -p bcs-service-api \
    -p bcs-eventing -p bcs-event-store -p bcs-ws -p bcs-session
  cargo test --locked -p bcs --lib
  cargo test --locked -p bcs-http --test group_no_session_contract
  cargo test --locked -p bcs-api-http --test collaboration_run_routes
  cargo test --locked -p bcs-cli
  cargo test --locked -p bcs-cli --test e2e custom_collaboration_test
)
python3 -B apps/bcs/scripts/e2e-test/group_history_story.py
python3 -B apps/bcs/scripts/e2e-test/run_result_story.py
python3 -B apps/bcs/scripts/e2e-test/undercover_recovery_story.py
python3 -B apps/bcs/scripts/e2e-test/undercover_disconnects.py
python3 -B -m pytest -q -p no:cacheprovider apps/bcs/tests/event_contract \
  apps/bcs/tests/openapi/test_{state_machine_run,event_subscription,message_delivery}_v1_contract.py
python3 -B -m pytest -q -p no:cacheprovider \
  singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/tests
bash singlebox/verity/test_singlebox_profile_skills.sh
npm --prefix apps/bcs/assets/panel run test:focused
python3 -B docs/specs/2026-12-21-state-machine-manager-wakeup/verify_acceptance.py
```

以下用例会创建和删除测试表。`BCS_TEST_MYSQL_URL` 只可指向独立、可销毁的 MySQL 空库。

```bash
cd apps/bcs
cargo test --locked -p bcs-collaboration-store --test mysql_store real_mysql_fixed_loop_snapshot_and_rerun_contract -- --ignored
cargo test --locked -p bcs-message-store --test conformance_run_result_mysql -- --ignored
cargo test --locked -p bcs-event-store --test conformance_event_store_mysql -- --ignored
```

## 基线与限制

运行 `python3 -B -m pytest -q -p no:cacheprovider apps/bcs/tests/event_contract apps/bcs/tests/openapi`，本分支 189 项通过、3 项失败，基点 183 项通过、3 项失败。失败用例完全相同，涉及 Bot Self 认证请求头、Group 详情与 Session 成员更新的 403 文案。

同一环境对照基点和本次代码，依赖白名单均报 3 项、导入规则 67 行、接口命名 7 项、过期豁免 2 项。按规则、文件和内容核对，忽略代码移动造成的行号变化，未发现新增项。端口纯度、禁用符号、存储边界、拦截器链、协议兼容及基线非增长检查通过。未修改检查器、阈值或豁免。

[真实模型验收](acceptance-3899f554e8.md)来自 `3899f554e8`，本次用[离线脚本](verify_acceptance.py)复核了[脱敏记录](acceptance-3899f554e8.json)。五局共十次，最慢 10.337 秒，中位数 9.079 秒。早期人工干预单列于[专项对局](phase5.md#专项对局与人工介入)。离线检查只验证证据内部一致性。本次未重新调用模型。

`0e03443f1c` 上曾通过完整预推送、Singlebox 联合覆盖率和产物校验。当时完整架构检查仍有依赖、导入、命名、契约覆盖和过期豁免问题。本轮未重跑这些完整入口。上述历史结果不计入本次专项复测。
