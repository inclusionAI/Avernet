# #2610 集成回归与交付复核

## 交付复核

2026-12-22，目标分支 `origin/oss-camp2026` 为 `e8e220099e`，设计基线为 `5c40602d0f`。以下复测包含第五阶段的中文 Bot ID 修正和交付审阅后的会话读取修正。分组测试与下方历史记录有重叠，不能相加。

| 复核范围 | 结果 |
| --- | --- |
| 会话读取 | 旧实现把存储故障当作会话缺失。新增测试先失败，切换到 `try_get` 后 `cargo test --locked --manifest-path apps/bcs/Cargo.toml -p bcs-session` 通过 39 项，覆盖故障与正常缺失 |
| 重新构建的 BCS 与 CLI | HTTP 进程测试 9/9、真实 WS 脚本测试 4/4。脚本断开已接单玩家后，发言、投票分别在 3.164、5.137 秒确认后继 Run |
| Rust 分组复测 | 下列八个包 1,977 通过、17 忽略，装配库 364 通过、1 忽略，CLI 协作 13 通过，API HTTP 和原生 HTTP 分别 14、16 通过 |
| 契约和主持人 | 事件及相关 OpenAPI 25 通过。主持人 68 项与 51 个子测试通过。Profile 技能刷新 1 套、副屏 4 组通过 |
| 实测证据 | 离线逐条核实 10 次注入、主持人接收、可信核验和重开调用。重新导出的 JSON 与[脱敏记录](phase5-evidence.json)逐字节一致。52 秒演示回放 `g06-vote`，以 T0 后 10.786 秒首次重开和 48.376 秒完成区分两项指标 |
| 架构与工具 | 目标分支基线增长检查通过。依赖脚本仍报告原有 3 项问题。R25.3 能识别长清单中的契约测试，清单无匹配或 Cargo 返回失败时均拒绝通过。使用完整草稿运行 PR-1 通过 |

分组复测后，`cargo metadata --locked --offline --format-version 1` 在 BCS 工作区确认 `bcs-service-api` 为 2.0.0。MySQL、全量 OpenAPI 和完整架构入口为下方历史结果。未重跑真实模型，原始样本对应的版本与二进制摘要见[对局报告](phase5.md)。

首次预推送扫描在拆分后的 CLI 和测试中报告 39 处疑似凭据。逐行核对为 34 处 Rust 可选字符串声明、3 处运行时表达式和 2 处测试值。修正[扫描器](../../../devops/hook/check_secrets.py)对私有字段和函数参数中 `Option<String>`、`Option<&str>` 的识别，保留字面量、同行其他赋值和已知凭据格式的检查。CLI 保留空值过滤和默认取值逻辑，测试使用显式占位值，WS 测试单独列出运行时令牌引用。`python -B -m pytest -p no:cacheprovider -q devops/hook/test_check_secrets.py` 通过 10 项，目标分支到 `c00090aefc` 的凭据复扫通过。完整预推送结果另列于 PR 验证栏。

### 联合覆盖率复测

在 `128abff075` 首次跑完联合覆盖率统计，BCS 行覆盖率为 49.04%，方法覆盖率为 43.71%，HTTP 路由 167/167，CLI 叶命令 66/66。变更行只覆盖了 5,234/10,760（48.64%）。原有的恢复脚本独立运行，未把 BCS 子进程和主持人 CLI 的执行记录纳入联合报告。迁移前的会话历史投影也没有被默认的持久化读路径触发。

[联合入口](../../../apps/bcs/scripts/e2e_coverage.sh)现在使用本轮插桩程序运行以下故事。每个用例在临时目录启动独立的回环服务，沿用同一轮的 LLVM 输出目录。任何一个故事失败都会使门禁失败。路由和 CLI 命令覆盖率仍由原有共享栈测量。

- [私有结果](../../../apps/bcs/scripts/e2e-test/run_result_story.py)和 [WS 恢复](../../../apps/bcs/scripts/e2e-test/undercover_recovery_story.py)复测通知、重启、玩家断线和同阶段重开。增加单节点两次尝试的场景，第一次失败后验证原 Run 仍在继续，第二次失败才产生唯一通知。
- [历史消息](../../../apps/bcs/scripts/e2e-test/group_history_story.py)用临时配置模拟迁移前会话。Bot 通过 WS 提供历史，用户和 Bot 通过 HTTP 查询，验证成员权限、分页前过滤、旧队列格式、公开引用及工具元数据。
- [协作管理](../../../apps/bcs/scripts/e2e-test/collaboration_management_story.py)通过 CLI 和 HTTP 验证参与者绑定、版本冲突、重启后的历史、原版本重跑、创建者回执与取消结果的权限边界。

Singlebox 使用准备 BaaS 时安装的 Python 3.12、websockets 和 PyYAML。独立运行时可使用带上述依赖的 `python3`。复跑完整门禁前需确保本机的 `LOG_FORMAT` 与 BCSFuse 的 Python 日志格式兼容，并使用未被本地配置覆盖的模拟模型。

覆盖率脚本的回归测试曾固定断言排除清单有 17 项。上游 `c6f0012094` 拆分 Bot 存储时已经加入 7 个路径。本次改为逐项核对原有 24 个路径，保留文件存在性和可达性检查。未更改任何排除项或阈值。运行 `python -B -m pytest -p no:cacheprovider -q apps/bcs/scripts/test_changed_line_cov.py`，19 项通过。

## 第三、四阶段环境

2026-12-22（本地时间）。分支 `docs/2610-manager-wakeup`，基准提交 `5c40602d0f6645d853871fa7fbd6a09cd3fb0671` 加本地第二至四阶段工作树。设计与授权范围见[实现说明](spec.md)，改动前的对照见[基线](research.md)。

## 端到端观察

[WS 脚本](../../../apps/bcs/scripts/e2e-test/undercover_recovery_story.py)为每个场景启动独立 BCS、SQLite 和受管 Send 队列。主持人与五位玩家使用六条真实 WS V3 连接，另有一位人类通过 HTTP 提交。脚本驱动 Bot 回复和主持人技能命令，使用实际 `bcs-cli`、授权检查和生成的游戏图。只有收到指定节点的 `chat.send` 后才会切断该玩家的 TCP 连接。

| 场景 | 观察结果 |
| --- | --- |
| 发言 | 旧二进制在 12 秒观察窗内等不到结果。修复后从原创建者查询找回纯文本投递缺失的会话 ID。第 1 轮常规发言重开到游戏尝试 2，预算使用 1 次。新发言汇总后进入等待开投 |
| 投票与丢回执 | 其他玩家和人类已投票后断开最后一位玩家。重开命令实际提交一次，丢弃标准输出后按 UUID 验证回执。拒绝旧票，新票计出平局，进入 PK。再次收到旧失败不会重开，正常 PK 发言可启动。取消 PK 只通知，预算仍为 1 |
| 两秒宽限 | 未派发的玩家离线不影响原 Run。已派发玩家断开后在宽限期内重连并提交，原 Run 正常完成，私有失败消息为 0 |
| 第三次失败 | 连续三次中断，第一次人工重开，第二次按系统结果重开。第三次返回 `exhausted`，自动与人工命令均未再提交。共三个 Run |

发言和投票都核对了原 Run 的唯一终态事件、唯一创建者 Send、新旧 Run 身份和阶段、伪造来源、旧回调、旧游戏尝试与正常人类输入。检查模型可见的群上下文文本头和原始消息，并从末节点接收的上游输出逐座提取新发言或选票，核对六份内容后再交给主持人技能。第一轮宽限测试曾因服务端持有旧连接直到等待结束而失败，提前释放连接资源后通过。

本次集成复测中，发言用时 2.832 秒，投票用时 4.017 秒，分别只计一次。计时从脚本断开已接收请求的玩家连接开始，到技能确认后继 Run 为止，包含反例核验与 CLI 调用。这里没有模型推理与真实玩家进程终止。第五阶段的真实模型、进程终止和首次重开时间见[对局验收记录](phase5.md)，两组样本分别统计。

## 覆盖与结果

下列统计按命令分别记录。子集和补跑的忽略项有重叠，不累计为总数。

| 测试 | 通过 | 跳过或失败 |
| --- | ---: | --- |
| [HTTP 进程故事](../../../apps/bcs/scripts/e2e-test/run_result_story.py) | 9 | 0 |
| WS 进程故事 | 4 | 0 |
| Rust 八个服务及适配器包 | 1,977 | 默认忽略 17，其中 3 项 MySQL 已单独运行，14 项旧 WS 协调处理已迁至消息流 |
| BCS 装配库 | 364 | 上游缓存工厂 inventory 测试忽略 1 |
| CLI 整包及其中的协作 E2E | 281，其中协作 13 | 原有长超时和 OAuth 文档示例各忽略 1 |
| API HTTP Run 路由、原生 HTTP 会话及创建者授权 | 14、16 | 0 |
| 独立 MySQL 协作、消息、事件 | 各 1 | 0 |
| 事件及相关 OpenAPI 契约 | 25 | 0 |
| 主持人技能 | 67 项和 51 个子测试 | 0 |
| Profile 启停与刷新、副屏聚焦 | 1 套、4 组 | 0 |
| 扩展事件与全部 OpenAPI | 187 | 3 项既有失败，详见下文 |

- [存储竞争与回滚](../../../apps/bcs/crates/services/bcs-collaboration-store/tests/support/terminal_contract.rs)覆盖 Memory、SQLite、真实 MySQL。轮换人类回答、超时和取消的执行顺序，核对只有一个终态及对应事件获胜。另测发布与取消、启动缺失、故障回滚、租约接管和过期写回。MySQL 协作契约在 Text、Prepared 与两版编译器的四种组合各执行一次，日志出现四次 RunResult 契约标记。消息契约执行两种协议。
- [断线测试](../../../apps/bcs/crates/services/bcs-collaboration-runtime/tests/runtime_progression/disconnect.rs)覆盖断线早于派发确认、旧连接和尝试、重试上限、重复断线、回调优先、未送出及 Leader 任期变化。断线索引只保存在本机，重启或主从切换时沿用原超时恢复。
- [交接与资格](../../../apps/bcs/crates/bootstrap/bcs/src/run_result_tests.rs)覆盖并发重放、空投递、策略翻转、容量恢复、直投结果未知、指标装饰器和成员撤销。HTTP 故事还验证了入队前后及直投后重启、排队期间关会话、成功回传、主动取消和迟到回调。[创建者查询](../../../apps/bcs/crates/adapters/http/bcs-http/tests/support/creator_run.rs)覆盖冒充、换群主、退群、关群与其他环境的凭据。
- 隐私检查为词语、人类回答、产物、Provider 错误和取消理由使用不同测试值。检查终态事件、私有正文、实际接收者、公开历史、按消息 ID 查询、旁观上下文、投递预览、失败广播及副屏。授权范围内的正常发言仍可见，结果消息不会把这些内容带到其他通道。
- [主持人故障注入](../../../singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/tests/test_run_recovery.py)另测并发激活、错误命令、常规与 PK 共用预算、写入失败、缺失回执、进程退出和多候选。无法唯一核实的意图保持未决，槽位空闲不能触发再次提交。

## 复测方法

仓库根目录，macOS、Rust/Cargo 1.94.0、Node 24.22.1、npm 11.19.1、MySQL 8.4.13。常规 Python 使用 Conda 3.12.16，依赖 pytest、PyYAML、jsonschema、referencing。WS 故事使用另一个本地 Python 3.12.15 和 websockets 16.1.1。复测可在安装上述依赖和 `websockets>=15` 的同一 Python 环境运行。测试进程只需要本机端口。

```bash
cargo build --locked --manifest-path apps/bcs/Cargo.toml -p bcs -p bcs-cli
python -B apps/bcs/scripts/e2e-test/run_result_story.py
python -B apps/bcs/scripts/e2e-test/undercover_recovery_story.py
cargo test --locked --no-fail-fast --manifest-path apps/bcs/Cargo.toml \
  -p bcs-collaboration-runtime -p bcs-message-flow -p bcs-collaboration-store \
  -p bcs-message-store -p bcs-service-api -p bcs-eventing -p bcs-event-store -p bcs-ws
cargo test --locked --manifest-path apps/bcs/Cargo.toml -p bcs --lib
cargo test --locked --manifest-path apps/bcs/Cargo.toml -p bcs-cli
cargo test --locked --manifest-path apps/bcs/Cargo.toml -p bcs-cli --test e2e custom_collaboration_test
cargo test --locked --manifest-path apps/bcs/Cargo.toml -p bcs-api-http --test collaboration_run_routes
cargo test --locked --manifest-path apps/bcs/Cargo.toml -p bcs-http --test group_no_session_contract
python -B -m pytest -p no:cacheprovider -q apps/bcs/tests/event_contract \
  apps/bcs/tests/openapi/test_event_subscription_v1_contract.py \
  apps/bcs/tests/openapi/test_state_machine_run_v1_contract.py
python -B -m pytest -p no:cacheprovider -q singlebox/agents/6bots_undercover_game_profile/referee/skills/undercover-game-referee/tests
bash singlebox/verity/test_singlebox_profile_skills.sh
npm --prefix apps/bcs/assets/panel run test:focused
python -B -m pytest -p no:cacheprovider -q apps/bcs/tests/event_contract apps/bcs/tests/openapi
bash apps/bcs/scripts/ci/arch-check.sh
BCS_BASE_REF=origin/oss-camp2026 bash apps/bcs/scripts/ci/check-baseline-not-growing.sh
git diff --check
```

以下用例会删表。`BCS_TEST_MYSQL_URL` 只可指向独立、可销毁的测试空库。本次使用本地临时容器、随机回环端口及临时账户，跑完已清理。

```bash
cargo test --locked --manifest-path apps/bcs/Cargo.toml -p bcs-collaboration-store --test mysql_store real_mysql_fixed_loop_snapshot_and_rerun_contract -- --ignored --nocapture
cargo test --locked --manifest-path apps/bcs/Cargo.toml -p bcs-message-store --test conformance_run_result_mysql -- --ignored --nocapture
cargo test --locked --manifest-path apps/bcs/Cargo.toml -p bcs-event-store --test conformance_event_store_mysql -- --ignored --nocapture
```

## 既有门禁问题

扩展 OpenAPI 套件的三项失败与第二阶段旧工作树对照一致，涉及 Bot Self 请求头、Group 详情与 Session 成员更新的 403 描述。对应测试为 `test_bot_self_is_internal_and_authenticates_bearer_in_bcs`、`test_group_detail_uses_human_or_owned_bot_resource_access`、`test_update_session_participant_accepts_bot_and_human_modes`。本次新增的创建者契约和相关事件套件均通过。

架构对照按规则和文件内容比较，去掉行号和豁免过期天数的变化。首次检查发现创建者查询增加了三处服务层直接导入。改用与协作运行时其余类型相同的服务 API 公共导出后，重新运行 `cd apps/bcs && bash scripts/ci/check-import-rules.sh`，未增加违规。对照原工作树的静态结果如下。

| 规则 | 原工作树 | 最终静态检查 | 新增 |
| --- | ---: | ---: | ---: |
| 依赖白名单 | 3 | 3 | 0 |
| 导入路径 | 67 | 67 | 0 |
| 接口命名 | 7 | 7 | 0 |
| R25.1 和 R25.2 去重后 | 161 | 158 | 0 |
| 过期豁免 | 2 | 2 | 0 |

架构总入口共 15 项，6 项通过、3 项跳过、6 项失败。失败项为 DEP-1~8、LINT-1、LINT-4、TEST-1、WAIVER-1 和 R25。TEST-1 与 R25 调用同一契约检查脚本。第一次列举测试期间修改了公共导出，旧编译产物导致文档测试导入失败。重新编译后，第二次全工作区列举通过 R25.3。工作区只做了测试发现，实际执行范围见上表。两个过期豁免均属于 AgentPass。配置校验 145 项通过。

三个跳过项分别因当前无 PR 描述、未安装 `cargo-public-api`、默认基准分支无法解析。依赖检查内的 `cargo-machete` 也未安装。指定本地目标分支 `origin/oss-camp2026`（`e8e220099e`）补跑基线增长检查通过，三个基线文件的有效行数分别维持在 1、1、9。未调整基线或豁免期限。`git diff --check` 通过，新增或修改的源码文件最长 955 行。
