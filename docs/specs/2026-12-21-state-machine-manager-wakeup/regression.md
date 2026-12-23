# Issue #2610 回归与 Singlebox 联合覆盖率

**2026-12-23，`79a40f13c0` 第二轮完整联合门禁和产物校验均通过。** BCS 变更行覆盖率为 61.68%（6,973 / 11,305），高于仓库要求的 60%。[覆盖率数据](coverage-79a40f13c0.json)与[真实模型故障注入](acceptance-0744b3ab45.md)分开记录。真实模型实测在父提交 `0744b3ab45` 上完成。`79a40f13c0` 只改了一个测试文件，未再次调用真实模型。

## 四轮完整联合验证

四轮均使用真实 Singlebox 服务栈、项目默认模拟模型配置和[清单](../../../singlebox/ci/singlebox_coverage_modules.yaml)中的全部 12 个模块。后端验收和 BCS 用户故事共享服务栈。覆盖率以 `origin/oss-camp2026` 与被测分支的共同祖先 `e8e220099e956b37ac81c1565b16bbb711894f88` 为基点。后两轮在父提交的独立检出上应用测试补丁，提交后逐字节核对了补丁和文件内容。各轮独立统计。

| 提交与轮次 | 后端通过 | BCS 主脚本通过 / 失败 | BCS 变更行 | 联合门禁 / 产物校验退出码 |
| --- | ---: | ---: | ---: | ---: |
| `0744b3ab45` 第 1 轮 | 62/63 | 783 / 0 | 6,713/11,305（59.38%） | 1 / 1 |
| `0744b3ab45` 第 2 轮 | 63/63 | 783 / 0 | 6,717/11,305（59.42%） | 1 / 1 |
| `79a40f13c0` 第 1 轮 | 63/63 | 769 / 7 | 6,978/11,305（61.72%） | 1 / 1 |
| **`79a40f13c0` 第 2 轮** | **63/63** | **783 / 0** | **6,973/11,305（61.68%）** | **0 / 0** |

- 父提交首轮个人 Bot 网关启动超过 90 秒，专家聊天验收超时，Core 和 Router API 覆盖率分别为 40.09% 和 63.64%。第二轮限制 Node 资源并关闭局域网发现，两项恢复至 62.14% 和 100%，但 BCS 仍差 67 行才达到严格超过 60% 所需的 6,784 行。
- 补充测试后首轮有 5 个公共会话请求返回 401，另有 2 个后续断言失败。执行期间系统时间出现长时间跳变，这组请求共用[有效期 60 秒的测试凭证](../../../apps/bcs/scripts/e2e-test/group_session_ws_probe.py)。保留原认证和超时设置，单独归档失败结果，在临时阻止系统空闲休眠的情况下从干净的服务数据完整重跑。
- [匿名搜索探测](../../../apps/bcs/scripts/e2e-test/edge_permission.sh#L517-L520)每轮均返回 HTTP 200，只增加总数。因此通过轮次主脚本共计 784 项，783 项计为通过，0 项失败。以下独立进程套件单列。

## 通过轮次与新增断言

| BCS 指标 | 仓库要求 | 实测 |
| --- | ---: | ---: |
| 运行时行覆盖率 | ≥ 41% | 69,125/134,244（51.49%） |
| 方法覆盖率 | ≥ 36% | 8,129/17,779（45.72%） |
| HTTP 端点 | 100% | 167/167 |
| CLI 叶子命令 | 100% | 66/66 |
| 变更行覆盖率 | 至少 20 行时 > 60% | 6,973/11,305（61.68%） |

后端和 BaaS 总覆盖率分别为 49.10% 和 46.11%，12 个模块的适用指标均达标。后端验收有 18 条弃用警告（Pydantic 17 条、Starlette 1 条），BaaS 的 coverage.py 报告无法解析 `dependency_injector/providers.pyx`，父提交也有该警告。两项未阻止产物校验。归档副本复验通过，仓库仅收录脱敏摘要。

[新增用例](../../../apps/bcs/scripts/e2e-test/run_result_story.py#L310)让玩家发言失败，原创建者 Bot 收到一次私有通知。人类在同一 Chat 重跑并取消。玩家的迟到回调到达后，再次请求重跑仍返回同一个已取消的 Run。公开取消事件只有一个，不含取消原文。原 Bot 读取自身结果得到 200，读取人类重跑结果得到 403。重跑没有私有通知检查点，原 Bot 仍只有一次 Send。测试独立连续运行 3 次通过。

按 Git 差异和 Cobertura 逐文件复核，84 个文件的可统计变更行数与父提交相同。与父提交第二轮相比，`runtime_launch.rs` 多命中 75 行，`sql_create.rs` 多命中 125 行。总增量 256 行还包括其他执行路径和轮次波动。生产代码、覆盖率脚本、分母规则和豁免均未修改。

- [结果通知](../../../apps/bcs/scripts/e2e-test/run_result_story.py)从 19 项增至 20 项，独立复测和两轮联合运行均通过。联合运行另有[卧底恢复](../../../apps/bcs/scripts/e2e-test/undercover_recovery_story.py) 22 项、[群历史隐私](../../../apps/bcs/scripts/e2e-test/group_history_story.py) 2 项，均通过。群历史两项属于 `GroupHistoryStory`，单独的随机中断脚本不在联合脚本内。
- 本次 Cargo 回归通过 `bcs-collaboration-runtime` 388 项、`bcs-message-flow` 693 项、`bcs-cli` 的 `custom_collaboration_test` 13 项及[创建者投递专项](../../../apps/bcs/crates/bootstrap/bcs/src/run_result_tests.rs) 11 项。

## 复测入口

在具备 Singlebox 依赖的干净检出根目录运行。复测本次提交时使用 `79a40f13c0`，确认合并基点与上文一致。比较后续分支时应先更新目标分支引用并重新取共同祖先。下列命令显式设置 [AGENTS.md](../../../AGENTS.md) 要求的门槛，保留两条命令的退出码。脚本会刷新本地报告目录，复跑前请另存需要保留的旧报告。

```bash
(
  set -e
  base=$(git merge-base HEAD origin/oss-camp2026)
  unset SINGLEBOX_COVERAGE_MODULE SINGLEBOX_COVERAGE_ACCEPTANCE_TARGET SINGLEBOX_COVERAGE_ROOT
  export BCS_E2E_CHANGED_BASE_REF="$base" BCS_E2E_CHANGED_LINE_MIN=60 BCS_E2E_CHANGED_LINE_MIN_LINES=20
  export SINGLEBOX_COVERAGE_MODE=real SINGLEBOX_COVERAGE_MODEL_CONFIG_MODE=mock
  export SINGLEBOX_COVERAGE_BCS_LINE_MIN=41 SINGLEBOX_COVERAGE_BCS_METHOD_MIN=36
  export NODE_OPTIONS="--v8-pool-size=1 --max-semi-space-size=4" OPENCLAW_DISABLE_BONJOUR=1
  gate=0
  verify=0
  bash singlebox/ci/singlebox_coverage.sh || gate=$?
  python3 -B singlebox/ci/verify_singlebox_coverage_artifacts.py \
    --reports-dir singlebox/.dependencies/coverage/singlebox/reports || verify=$?
  printf 'gate=%s verify=%s\n' "$gate" "$verify"
  test "$gate" -eq 0 && test "$verify" -eq 0
)
```

单独复跑新增用例与本次 Rust 回归时，验证环境使用 Rust 1.94、Python 3.12、PyYAML 和 websockets 16。进程测试需要本机回环端口。

```bash
(
  set -e
  cd apps/bcs
  cargo build --locked -p bcs -p bcs-cli
  cargo test --locked -p bcs-collaboration-runtime
  cargo test --locked -p bcs-message-flow
  cargo test --locked -p bcs-cli --test e2e custom_collaboration_test
  cargo test --locked -p bcs --lib server::state_machine_result_tests::run_result::
)
python3 -B apps/bcs/scripts/e2e-test/run_result_story.py \
  RunResultStory.test_human_rerun_cancel_does_not_notify_original_creator
python3 -B apps/bcs/scripts/e2e-test/run_result_story.py
```

## 历史专项与限制

以下记录保留早期回归和已知失败，未在 `79a40f13c0` 上重新执行全部历史套件。各套件有交叉用例，计数不相加。需求和事务边界见[设计](spec.md)，原始故障见[基线复现](research.md)。

### 随机中断玩家（脚本驱动）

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

### 早期专项检查

- Rust 九个服务、存储及适配器包共 2,060 项通过，含 `bcs-collaboration-runtime` 388 项、`bcs-message-flow` 693 项。默认忽略 17 项，其中 3 项在独立的 MySQL 8.4.13 空库补跑通过。协作存储覆盖两版编译器、Text 和 Prepared 两种协议，另两项覆盖消息投递与事件存储。测试结束后已清理临时实例。
- 装配库 370 项通过、1 项忽略。原生 HTTP 会话及创建者授权 17 项、API HTTP 路由 14 项通过。`bcs-cli` 共 281 项通过、2 项忽略，其中 `custom_collaboration_test` 13 项全部通过。
- [存储](../../../apps/bcs/crates/services/bcs-collaboration-store/tests/support/terminal_contract.rs)检查终态竞争、事务回滚、租约接管和过期写回。[交接](../../../apps/bcs/crates/bootstrap/bcs/src/run_result_tests.rs)检查接收者资格、排队容量、重复交接、策略变化和回执不明的处理。
- [HTTP](../../../apps/bcs/scripts/e2e-test/run_result_story.py)覆盖失败、超时、主动取消、正常完成、关闭会话、进程重启和创建者授权。19 项通过。并行编译期间有一次在创建 Run 时返回 409，尚未执行关闭会话步骤。目标分支已有前台启动与后台扫描竞争同一 pending Run 的路径。保留原断言，完整重跑通过。
- [历史](../../../apps/bcs/scripts/e2e-test/group_history_story.py)检查时间前缀、空白和分页情况下的私有结果过滤，2 项通过。事件目录和相关 OpenAPI 契约 32 项通过，副屏 4 组测试通过。
- [WebSocket](../../../apps/bcs/scripts/e2e-test/undercover_recovery_story.py)覆盖断线宽限、延迟回调、失败与结算的先后顺序、重复激活、取消和预算耗尽。首次并行运行有一次在第一轮投票应答时返回 409，尚未到达下一轮的取消步骤。保留原断言，完整重跑 22 项通过。
- [主持人测试](../../../singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/tests/test_run_recovery.py)所在套件的 91 项测试及 87 个子测试通过。使用目标分支的 Singlebox 启动脚本验证了技能安装、重启和刷新。

### 早期专项复测命令

在仓库根目录运行。先按上面的命令构建 BCS 和 CLI。除上述依赖外，还需要 pytest、jsonschema 和 referencing。

```bash
(
  cd apps/bcs
  cargo test --locked --no-fail-fast -p bcs-collaboration-runtime -p bcs-message-flow \
    -p bcs-collaboration-store -p bcs-message-store -p bcs-service-api \
    -p bcs-eventing -p bcs-event-store -p bcs-ws -p bcs-session
  cargo test --locked -p bcs --lib
  cargo test --locked -p bcs-http --test group_no_session_contract
  cargo test --locked -p bcs-api-http --test collaboration_run_routes
  cargo test --locked -p bcs-cli
)
python3 -B apps/bcs/scripts/e2e-test/group_history_story.py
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

### 早期基线与限制

早期运行 `python3 -B -m pytest -q -p no:cacheprovider apps/bcs/tests/event_contract apps/bcs/tests/openapi`，当时分支 189 项通过、3 项失败，基点 183 项通过、3 项失败。失败用例完全相同，涉及 Bot Self 认证请求头、Group 详情与 Session 成员更新的 403 文案。

同一环境对照基点和当时的分支代码，依赖白名单均报 3 项、导入规则 67 行、接口命名 7 项、过期豁免 2 项。按规则、文件和内容核对，忽略代码移动造成的行号变化，未发现新增项。端口纯度、禁用符号、存储边界、拦截器链、协议兼容及基线非增长检查通过。未修改检查器、阈值或豁免。

[旧版真实模型验收](acceptance-3899f554e8.md)来自 `3899f554e8`，五局共十次，最慢 10.337 秒，中位数 9.079 秒。早期人工干预单列于[专项对局](phase5.md#专项对局与人工介入)。[离线脚本](verify_acceptance.py)只验证脱敏证据内部一致性。

`0e03443f1c` 上曾通过完整预推送、Singlebox 联合覆盖率和产物校验。当时完整架构检查仍有依赖、导入、命名、契约覆盖和过期豁免问题。`79a40f13c0` 已重跑完整 Singlebox 联合门禁和产物校验，未重跑整个预推送入口、完整架构检查、扩展 OpenAPI 套件或 MySQL 专项。
