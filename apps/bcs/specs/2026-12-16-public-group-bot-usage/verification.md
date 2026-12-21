---
status: local-delivery
date: 2026-12-18
owner: BCS bot collaboration and edge permission
---

# 公开群 Bot 使用授权验收记录

> §1–11 保留 2026-12-18 的候选版本记录。PR #5458 后续改为按名称唯一，旧槽位设计和当时的 MySQL 验证状态由文末 §12 更新。

本记录只陈述本机隔离环境实际执行的结果。`通过` 指对应命令或用例真实运行并通过；
`未验证` 指环境缺失或未执行，不能以跳过、模拟或代码阅读代替。MySQL 专项门禁在本环境
没有隔离数据库，因此没有运行；真实 Gateway/Frontend 双用户联调同样没有运行。

## 1. 基线与候选

| 项目 | 值 |
| --- | --- |
| 设计/计划基线 | `origin/dev` @ `4d102ca01e` |
| 当前 `origin/dev` | `1748484ec5`（不是本分支祖先） |
| shell 门禁比较基线 | `BCS_BASE_REF=origin/dev` 由 `scripts/ci/ci-env.sh::resolve_bcs_base_ref` **按字面值原样使用**（解析器不做 merge-base）；与 merge-base `4d102ca01e` 的比较另以 `git diff --check origin/dev` 等命令记录 |
| T1–T14 候选代码 | `9ff1d66f44` |
| T15 测试提交 | `cd915d46a4` |
| T15 文档提交 | 本文件所在提交 |

## 2. 15.6 交付范围核销

| 检查项 | 结果 | 证据 |
| --- | --- | --- |
| 只新增 `/bots/{bot_id}/policy` 的 GET/PATCH | 通过 | `api-contracts/v1/openapi.yaml` 仅新增该子资源路径；`bot-policy.yaml` 只有 `get`/`patch`；HTTP 路由测试 `policy_mounts_no_other_methods_and_head_never_reads` |
| 普通 Bot 接口和 `mine` 不变 | 通过 | `bots.yaml` 的 `mine` 与普通 PATCH 字段集合无 diff；`ordinary_bot_routes_never_touch_the_policy_service`；T11 `ordinary_flows_never_read_the_policy` |
| 无 Backend 改动 | 通过 | `git diff --stat 4d102ca01e..HEAD -- apps/backend` 为空 |
| 无 Session 表变更 | 通过 | 迁移只涉及 `permission_profiles`；Session 测试仅作回归 |
| 无 Bot 新列 | 通过 | 12 月 18 日草稿曾在 `permission_profiles` 使用生成列，未在 `bcs_bots` 加列。§12 的最终方案两表均不加列。 |
| 无旧迁移重写 | 通过 | `git diff --name-status 4d102ca01e..HEAD -- apps/bcs/migrations` 只有 README 和两个新增文件 |

`bcs-service-api` 从基线 `16.0.0` 升到 `17.0.0`（新增 `ApplicationError` 变体会破坏穷举
匹配），所有工作区消费者一起重新编译。DTO 构造、错误枚举、存储和装配的传播范围由
T1/T7/T10/T11 的契约与测试覆盖，逐项见 §3。API-1 公开 API 差异检查在本环境跳过（见
§4），因此版本号本身的机器校验**未验证**；上表的主版本变化来自源码 diff。

### 2.1 API 传播分析（本次没有 PR）

- **影响的 consumer**：所有依赖 `bcs-service-api` 的工作区 crate，包括 `bcs-bot`、
  `bcs-group`、`bcs-edge-permission(-store)`、`bcs-app-{bot,group,session}`、
  `bcs-api-http`、`bcs-http` 和 bootstrap；它们随工作区一起重编译。
- **主版本**：`bcs-service-api` 16.0.0 → 17.0.0；新增的 `ApplicationError::NonPublicParticipants`
  使下游穷举匹配必须显式处理。
- **DTO 构造**：新增只有 `bot_id` 与 `allow_public_workflow_usage` 的 Policy 视图和 PATCH
  请求；普通 Bot DTO 和 `mine` 不变。
- **错误枚举**：V1 公开群准入新增 `409 non_public_participant` 和可选
  `data.details.blocking_bot_ids`；其他错误语义不变。
- **存储与装配**：`permission_profiles` 新增非默认 `bot_policy` 槽；SQLite/MySQL 群写入在
  事务内复核；Memory 共享 Bot 写锁；bootstrap 在两个组合根注入同一个策略 Core。

## 3. AC-01–AC-18 结果

| AC | 结果 | 实际证据 | 缺口 |
| --- | --- | --- | --- |
| AC-01 | 通过（BCS HTTP/SQLite） | `integration_friend_cutover/bot_policy.rs::policy_controls_public_group_admission_and_participant_adds`：409 只列 B → Owner `/policy` PATCH → 公开 → 非成员建会话；B 保持 `protected` | 真实 Gateway 未联调 |
| AC-02 | 通过（BCS HTTP/单元） | 同一集成用例断言 Human→Bot 与 Bot→Bot 好友请求仍为 pending；T3 `authority_runtime_isolation` 证明策略不可作为运行时模板 | 无 |
| AC-03 | 通过（BCS HTTP/SQLite） | `ordinary_flows_never_read_the_policy`：两个公开群关闭 B 后，新建/继续/恢复会话、临时增员、Channel、失败状态机重跑、`/groups/my` 均成功且策略读写增量为零 | MySQL 锁/零读门禁未验证 |
| AC-04 | 通过（SQLite/Memory） | `public_visibility_with_denied_policy_is_rejected`、`private_visibility_with_granted_policy_is_allowed_on_existing_group_transition`、建群/增员策略用例；DM、`same_owner`、邀请限制的既有用例保留 | MySQL 未验证 |
| AC-05 | 通过（authority fixture） | `owner_authority_follows_pending_accept_and_cancel`、`one_owner_check_authorizes_a_patch_even_across_acceptance`、`historical_version_zero_owner_is_accepted_only_with_compatibility` | 真实转交联调未运行 |
| AC-06 | 通过（SQLite/Memory） | `new_public_group_requires_every_bot_policy`、`private_to_public_rechecks_all_members`、`public_to_public_checks_only_the_delta`、`public_private_public_checks_the_new_public_transition`；Chat/ManagerWorker/StateMachine 的既有管理用例保留 | MySQL 事务未验证 |
| AC-07 | 通过（Jest） | `botPolicy.test.ts`、`useBotPolicy.test.tsx`、`BotGeneralConfigDialog`/`ExternalBotGeneralConfigDialog` 用例：完整 ID、失败重载、切换身份丢弃晚到响应 | 浏览器与真实后端未联调 |
| AC-08 | 部分通过 | `admission_batch_cost_is_pinned`、`facts_rejects_an_oversized_batch`、回填 0/1/100/101/名单位置用例；100 条分批与末批失败回滚 | MySQL 批量与锁证据未验证 |
| AC-09 | 通过（SQLite/Memory） | `policy_and_visibility_do_not_change_each_other_or_sibling_fields`；T11 启动后切换可见性布尔值不变 | MySQL 未验证 |
| AC-10 | 通过（SQLite/BCS HTTP） | `adding_c_never_reads_the_closed_policy_of_b`、`removed_then_reinvited_bot_is_checked_again`；T11 增 C 成功、增 D 只列 D | MySQL 未验证 |
| AC-11 | 通过（HTTP/模拟网关/前端单元） | 路由非法体 400、HEAD 405、401/403/404/409/5xx；Gateway ASGI 转发不改方法/路径/体并重签身份；OpenAPI 契约集合；前端客户端零 `mine` 字段 | 真实 Gateway 进程未运行 |
| AC-12 | 部分通过 | `concurrent_first_get_initializes_once`、`first_get_and_patch_converge_on_one_row`、`revoked_after_the_application_precheck_is_denied_at_commit`、Memory 并发门闩用例 | MySQL `performance_schema` 锁等待未验证 |
| AC-13 | 通过（authority fixture） | `historical_version_zero_owner_is_accepted_only_with_compatibility`：兼容打开时旧 Owner 无需 `mine`，关闭时 403 | 真实兼容开关未联调 |
| AC-14 | 通过（SQLite/Memory） | `public_is_only_an_initializer`、`save_before_first_get_keeps_explicit_false`、`ensure_uses_exact_visibility_once_and_never_recomputes`；T11 删除策略后 GET 补齐、显式关闭不被覆盖 | MySQL 未验证 |
| AC-15 | 通过（SQLite） | 旧版共存测试、`save_preserves_unknown_keys_and_never_reseeds` 和错误默认标志测试；默认/其他非默认模板保持 | 当时未执行 MySQL 054，后续结果见 §12 |
| AC-16 | 通过（SQLite/Memory） | `bot_policy_is_not_a_runtime_profile`、`corrupt_and_duplicate_keys_fail_every_read_and_write_without_mutation`、`escape_aliased_duplicate_keys_are_rejected`、`tombstone_policy_with_a_live_bot_is_an_integrity_error`；Store 直写重复键用例 | MySQL 未验证 |
| AC-17 | 通过（SQLite/Memory） | `memory_agent_restart`、`authority_lifecycle` 的注销/同 UUID 复活用例、Provider 复活 HTTP 用例 | MySQL 生命周期未验证 |
| AC-18 | 部分通过；兼容回退未演练 | 迁移 fresh/upgrade/保留名冲突/重复启动/跨批回填；T11 启动补齐、坏 JSON/末页失败阻断启动 | MySQL 054 与兼容回退未验证 |

## 4. 15.3 回归矩阵

所有命令在 `apps/bcs` 执行，`cargo` 使用 `PATH="$HOME/.cargo/bin:$PATH"`。
`exit 77` 表示跳过，不记为通过。

| # | 命令 | 退出码 | 结果与失败名 |
| --- | --- | --- | --- |
| 1 | `cargo check --workspace --all-targets --locked` | 0 | 通过 |
| 2 | `cargo test --locked --no-fail-fast -p …`（15 个包，见 brief） | 0（修复后重跑） | 首轮 101；修复后全矩阵与 doc-tests 通过；`authority_cutover` 5 passed |
| 3 | `cargo test -p bcs --test integration_friend_cutover --test directed_friend_interop --test integration_group_visibility -- --test-threads=1` | 0 | 10 + 6 + 30 passed，0 failed（名细见 §4.1） |
| 4 | `python3 -m pytest -q tests/openapi` | 1 | 4 failed / 195 passed；仅下列 4 个既有失败 |
| 5 | `BCS_BASE_REF=origin/dev bash scripts/ci/check-public-api.sh` | 77 | 跳过：`cargo-public-api` 未安装；**未验证** |
| 6 | `bash scripts/ci/check-store-boundaries.sh` | 0 | `PASS [R10]` |
| 7 | `bash scripts/ci/check-r25-conformance.sh` | 1 | R25.1 91 项、R25.2 110 项全仓既有缺口；R25.3 报发现失败，原因是探针的 `pipefail`/SIGPIPE 缺陷（见下）；日志无任何 `BotPolicy`/`bot_policy` 条目 |
| 8 | `BCS_BASE_REF=origin/dev bash scripts/ci/arch-check.sh` | 6 | `Total: 15 Pass: 7 Skip: 2 Fail: 6`；失败项 `DEP-1~8 LINT-1 LINT-4 TEST-1 WAIVER-1 R25`，均为全仓既有；无 `bot_policy` 条目 |
| 9 | `(cd ../frontend-nextgen && npm run check:open-core && npm run ci)` | 0 | 安静环境重跑：open-core、guardrails、typecheck、lint、Jest 1103 suites / 11042 passed、build 全部通过 |
| 10 | `(cd ../gateway && uv run --locked pytest -q …)` | 0 | 162 passed |

`tests/openapi` 的 4 个既有失败（执行前基线与候选一致，未合并计数）：

- `test_bot_self_internal_contract.py::test_bot_self_is_internal_and_authenticates_bearer_in_bcs`
- `test_group_v1_contract.py::test_group_detail_uses_human_or_owned_bot_resource_access`
- `test_group_v1_contract.py::test_update_group_accepts_only_the_current_patch_fields`
- `test_session_v1_contract.py::test_update_session_participant_accepts_bot_and_human_modes`

`check-r25-conformance.sh` 的 R25.1/R25.2 在全仓报出既有缺口。R25.3 在独立运行和
`arch-check` 的两轮执行中都报告 `cargo test did not discover conformance_ tests`；直接复现
显示 `cargo test --workspace --no-fail-fast -- --list` 退出 `0` 且有 218 个
`conformance_` 匹配，但脚本中的 `if echo "$listed" | rg -q 'conformance_'` 在
`set -o pipefail` 下得到 141（SIGPIPE：`rg -q` 提前退出使 `echo` 收到 EPIPE）。这是仓库既有
发现探针的缺陷，不是缺少 conformance 测试；本次没有修改该门禁，也没有把它计为通过。逐行
检索确认没有 `BotPolicyRepoPort`、`BotPolicyCoreService` 或 `bot_policy` 相关的新失败。
因此本功能没有新增 R25 失败，但该门禁整体仍是既有失败状态。`arch-check` 同时把
`DEP-1~8`、`LINT-1`、`LINT-4`、`TEST-1`（委托 R25）、`WAIVER-1` 列为失败，均与本功能文件
无关；`DEP-8`（cargo-machete）、`PR-1`（非 PR 环境）和 `API-1`（cargo-public-api）为跳过。

### 4.1 首轮失败、修复与重跑

`cargo test` 首轮发现一个此前任务遗漏的测试夹具缺口：

- 失败名：`bcs-group --test authority_cutover::public_group_rejects_non_public_controlled_bot`
- 现象：`Err(Service(InternalError("public group policy unavailable")))`
- 原因：T10 把公开群准入改为读取独立策略后，`authority_cutover.rs` 的 Fixture 没有注入
  `BotPolicyCoreService`；测试意图（公开群拒绝非公开 Bot）仍然有效，缺的是策略事实源。
- 修复：在该测试内增加显式的 `TestBotPolicy`（按注册可见性初始化，缺少条目即阻断），
  注入 `GroupManagement`；断言和负向意图未放宽。该修复随 T15 测试提交交付。

修复后重跑退出码：`0`（全矩阵与 doc-tests 通过；`authority_cutover` 5 passed /
0 failed）。

集成测试结果：退出码 `0`；`directed_friend_interop` 6 passed，`integration_friend_cutover`
10 passed，`integration_group_visibility` 30 passed（均 0 failed）。

`arch-check`：退出码 `6`，失败项 `DEP-1~8 LINT-1 LINT-4 TEST-1 WAIVER-1 R25`（全仓既有；
无 `bot_policy` 条目）。

前端 `check:open-core && npm run ci`：退出码 `0`；open-core、guardrails、typecheck、lint、
Jest（1103 suites / 11042 passed）和 build 均通过。首轮在同机 cargo 编译负载下曾出现与
本功能无关的 `test/pages/Lab/TodoDetail.test.tsx` 时序失败（该文件不在本功能 diff 内）；
该用例单独重跑通过，安静环境整门禁重跑通过。

## 5. 15.1 隔离 E2E 故事

### 5.1 命令与退出码

| 命令 | 退出码 | 说明 |
| --- | --- | --- |
| `bash scripts/e2e-test/e2e.sh --test stories`（改动前，无栈） | 2 | `BCS not healthy after 30s`；当时没有隔离栈 |
| `bash scripts/e2e-test/e2e.sh --test stories`（启动独立 BCS 后） | 2 | 聚合套件要求 5 个演示 Bot；独立栈只跑 BCS，未 onboard 演示 Bot，UUID 解析失败 |
| `python3 scripts/e2e-test/session_management_edges_story.py --base-url http://127.0.0.1:21000` | 0 | 129 HTTP checks passed |
| `python3 scripts/e2e-test/provider_scope_story.py --base-url … --owner 001` | 0 | 52 live API assertions passed |
| `python3 scripts/e2e-test/fuse_cards_story.py --binary ./target/debug/bcs` | 0 | 67 HTTP/publication checks passed；持久重启无启动回填 |
| `test_update_group_visibility`（`group.sh` 注册、`e2e.sh` stories 套件经 `story_user_operates_group_workspace` 内联调用；本次为在已启动独立 BCS 上以 harness 环境单独调用该用例） | 0 | 8 个断言通过，含失败清理 |

`e2e.sh --test stories` 作为整套命令**未通过**（预置依赖缺失），但四个被修改的用例在真实
隔离 BCS 进程上单独执行并通过；没有把单独执行说成整套通过。

### 5.2 用例行为

- `set_usage(base_url, owner, bot_id, value)` 只走 `/openapi/.../bots/{bot_id}/policy`
  PATCH 后 GET，核对完整 ID 和布尔值；不直改库，不增加旧协议入口。
- Provider scope：各 Owner 先授权 local/cloud/outsider/third，再断言 `same_owner` 和
  邀请限制的 403，避免策略拒绝掩盖 Provider 拒绝。
- Session management：以 `self.manager`（Driver 的注册 Owner）授权 Driver，不以 Manager
  角色代替 Owner。
- Fuse cards：用该独立进程的 Owner 和该进程的 Principal 签名密钥授权 target。
- Group visibility：独立可清理 Owner Bot，验证 `false → 公开失败（400
  exist_none_public_bots）→ GET 仍为 false → 显式开启 → 公开成功`，共享演示 Bot 未改授权。

## 6. 15.2 端到端证据分级

| 证据层级 | 实际证据 | 结论 |
| --- | --- | --- |
| 真实端到端（真实 Gateway + BCS + Backend/Frontend，两个用户，平台与外部入口） | 本环境没有运行的 Gateway/Backend/Frontend 联调栈 | **未验证** |
| BCS HTTP 真实进程（两个 Human Principal、真实 SQLite 存储） | T11 `integration_friend_cutover/bot_policy.rs`；隔离栈上的四个故事 | 通过（SQLite） |
| 模拟网关 | Gateway `tests/integration/test_forward_route.py` 的 ASGI 上游 | 通过（模拟，不是真实 Gateway 进程） |
| Frontend 单元/集成（mock 后端） | Jest `botPolicy`、`useBotPolicy`、组件与 workspace 用例 | 通过（不是浏览器端到端） |

spec §6 的业务链在 BCS HTTP 层有完整证据：拒绝公开 → Owner 授权 → 公开 → 非成员建会话 →
撤销 → 原群再开会话 → 新增 C 成功 → D 失败只列 D → 另一群无法公开。范围收窄/恢复、转交、
重连和同 UUID 复活分别由可见性切换用例、authority fixture、`memory_agent_restart` 和
Provider 复活用例覆盖；这些都不是真实跨服务联调。存量回填、新注册初值、缺策略仅已鉴权
GET 补齐、普通发布不重算均有 SQLite/BCS HTTP 证据。

## 7. 15.4 回退判断

- 兼容回退需要同时保留策略存储、索引、运行时隔离、注册/注销生命周期和新的准入规则。
- 本仓库没有此前发布的、认识 `bot_policy` 的兼容构建；`4d102ca01e` 及更早版本不认识该
  策略，一旦发生任何 Policy 写入（回填、SQLite 启动补齐或注册初始化）就不再是回退候选。
- 隔离环境的“停写 → 升级 → 回填/复核 → 切换 → 显式关闭 → 兼容回退 → 资料修改/重连 →
  再升级”没有执行；本记录标记为 **兼容回退未演练**。
- 没有用关闭前端入口、隐藏开关或暂停准入代替兼容性。当前结论是保持维护并前向修复。

## 8. 15.5 文档门禁与 E2E 选择

| 命令（仓库根） | 退出码 | 结果 |
| --- | --- | --- |
| `python3 tests/e2e/cli.py select-cases --base-ref origin/dev --out /tmp/e2e-selection.json` | 0 | 生成选择；因 `origin/dev` 已分叉，选择包含无关的 Backend/BaaS 场景，且没有 BCS bot-policy 场景 |
| `python3 tests/e2e/cli.py check-map` | 0 | `OK: 3 FEATURE-MAP files are in sync` |
| `python3 scripts/check_agent_docs.py` | 0 | 通过（含新增链接） |
| `python3 scripts/check_doc_references.py` | 0 | 通过 |
| `git diff --check origin/dev` | 0 | 通过 |
| `git status -sb` | 0 | 仅本任务文件（提交前） |

选择结果中的 Backend/BaaS 场景需要 Simulator/多服务栈，本环境未运行，记为**未验证**；
本功能的实际验证使用上面的 BCS/Gateway/Frontend 门禁和隔离故事，不把未运行的
Simulator 场景计为通过。

## 9. 终审发现与修复（final fix wave）

本分支整体终审提出的问题在本节核销。红绿证据：红灯为修复前的失败转录（`assert
left == right`、`expect_err` 或语句形状断言），绿灯为同命令复跑通过。

| 终审发现 | 判定与修复 | 红 → 绿证据 |
| --- | --- | --- |
| C1：SQL 群准入/事实读取只认 `status='active'`，存活 Bot 的活性行 + 墓碑兄弟可静默准入，与 GET/PATCH 及 Memory 不一致 | 已修复：`facts_statement` 让任意状态的保留名行参与 JOIN 并多选一列 `p.status`，`decode_facts` 拒绝非 active 行、重复 ID 与损坏文本；MySQL 事件/复核语句补 `p.env`/`p.bot_id` 二进制残余 | `invalid_policy_history_is_an_integrity_error_not_an_admission` 红（曾 `Ok(())` 落地群）→ 绿；`active_and_deleted_policy_siblings_fail_every_read_and_write`、`tombstone_only_policy_fails_facts_not_as_a_denial` 红（曾静默返回事实/空）→ 绿 |
| C2：`save_token` 对损坏 `bot.json` 用默认记录覆盖，抹掉名称/可见性/归属/能力/AgentCard/策略 | 已修复：读改经 `read_stored_profile`，已存在文件解析失败即报错，只有缺文件走默认记录；`update_visibility`/`save_created_by` 复核为失败跳过、不写降级文件，无需改动 | `save_token_refuses_to_overwrite_a_corrupt_policy_record` 红（曾 `Ok(())` 并改写文件）→ 绿 |
| C3：普通同 ID 重注册在墓碑旁分配第二条策略行 | 已修复：普通重注册改走与 Provider 恢复相同的 `stage_policy_reactivate`（同 ID 复用、revision +1、按新注册可见性重建 JSON/摘要）；`stage_policy_seed` 增加保留历史守护，GET/PATCH 不再静默复活墓碑 | `ordinary_reregistration_reuses_the_retained_policy_tombstone` 红（`records_for_bot` 曾 2，`next_id` 曾前进）→ 绿 |
| I1a：`needs_ddl` 先查保留名再查形态，已完成 053 体但缺版本记录的库在存在策略行后无法收敛 | 已修复：先核对完整目标形态（只写历史），仅旧形态/走 DDL 路径时执行保留名守护；半成品形态仍拒绝 | `complete_target_shape_records_the_missing_version_even_with_policy_rows` 红（曾 `bail`）→ 绿 |
| I1b：MySQL 策略读中的 `p.env`/`p.bot_id` 无二进制残余 | 已修复（随 C1 实现） | `mysql_facts_statement_adds_binary_residuals`、`mysql_recheck_statement_adds_profile_binary_residuals` 红 → 绿 |
| M1：`ensure` 在锁内守卫失效时返回 5xx 而非 `PolicyWrite::Conflict` | 已修复：可重试回滚（条件失败/绑定缺行/转换/重复键）映射为 `Conflict`，由应用层返回 409；Bot 锁缺失仍是 `Missing` | `ensure_reports_a_concurrent_policy_change_as_conflict` 红（曾 `InternalError(... column 'ok' is missing or NULL)`）→ 绿 |
| M2（本验收文档）：门禁基线词不准、部分条目缺内联退出码/忽略计数、群用例缺调用形式、AC-08/12 与报告措辞不一致 | 已修复：§1 记明 `resolve_bcs_base_ref` 按字面值使用 `$BCS_BASE_REF`；§4 行 3 内联退出码；§5.1 补群用例注册与调用形式；task-15-report AC-08/12 判词对齐 §3 | 文档变更，随本提交交付 |

终审修复回归（`apps/bcs`，`PATH="$HOME/.cargo/bin:$PATH"`）：

| 命令 | 退出码 | 结果 |
| --- | --- | --- |
| `cargo test -p bcs-edge-permission-store -p bcs-group-store -p bcs-bot-store --no-fail-fast` | 0 | 83 个测试目标全绿：751 passed / 0 failed / 12 ignored（均为 MySQL 门禁用例） |
| `cargo test -p bcs-admin migrate` | 0 | 40 passed / 0 failed / 5 ignored（4 个新增 `needs_ddl` 形态用例通过） |
| `cargo test -p bcs --test integration_friend_cutover --test directed_friend_interop --test integration_group_visibility -- --test-threads=1` | 0 | 10 + 6 + 30 passed / 0 failed / 0 ignored |

## 10. 交付状态

| 状态 | 值 |
| --- | --- |
| 本地实现 | 是（T1–T15，本地分支） |
| 本地验收 | 是；MySQL 专项门禁、真实跨服务联调和兼容回退除外 |
| 合并 | 否 |
| 宿主集成 | 否 |
| 部署/发布 | 否 |
| 推送 | 未授权，未执行 |

## 11. 运行版本与测试后端

| 项目 | 值 |
| --- | --- |
| rustc / cargo | 1.94.0 |
| Node / npm | 22.22.1 / 10.9.4 |
| Python / uv | 3.11.13 / 0.13.16 |
| BCS 存储后端 | SQLite 与 Memory |
| MySQL | 未运行（无隔离 `BCS_TEST_MYSQL_URL`） |
| Gateway | pytest + ASGI 模拟上游 |
| Frontend | Jest（node/jsdom），mock 后端 |

## 12. 2026-12-21：按名称唯一（PR #5458）

[MySQL 054 与 SQLite 051](../../migrations/README.md#permission-profile-name-key-mysql-054--sqlite-051) 改为 `UK(bot_id, env, name, status)`，不加生成列或 `CHECK`。此项替代 §2 中的旧生成列方案及 AC-15、AC-18 的索引验证记录。

- SQLite：全新库、050 升级、重复启动、保留名冲突、同名记录回滚均通过。名称不同的 `reader`、`writer`、`default` 和 `bot_policy` 可共存；即使另一名称带 `is_default=1`，默认模板查询也不选它。
- 独立 MySQL 8.4.6：`full_mysql_migration_chain_applies_and_preserves_history` 四阶段通过。另以 014 建表并应用 054，验证索引列序、两种状态共存、同名同状态冲突，以及升级遇重复数据时保留旧索引与所有记录。
- 受影响的九个 BCS 包 `cargo nextest` 通过 1,615 项、跳过 17 项；好友、公开群和迁移集成测试另通过 84 项。未连接业务数据库，未验证 OceanBase、`permission_profiles` 实时锁序或兼容回退。
- 后续复核：`directed_friend_interop` 改用同一四列索引后 7 项通过。新增用例验证 `reader` 即使带默认标志也不会参与好友关系判定；重新授予和撤销 `default` 时，原 `reader` 授权保持不变。四个存储及迁移相关包复跑 716 项通过，14 项跳过。

## 13. 2026-12-23：PR #5487 评审修复

在候选 `280261c3cd` 上补充用例，先复现四个问题，再验证修复：

- CR-01：Memory 中暂停已鉴权的 PATCH，同 UUID 换 Owner 复活后恢复，旧请求返回冲突，新 Owner 仍读到关闭。普通转交用例仍只鉴权一次并成功。SQLite 与 MySQL 的实际 Provider 复活事务均拒绝旧批次的 GET/PATCH；SQLite 另验证预读后批次变化不能通过首次插入或重试写入。
- CR-02：严格 MySQL 8.4.6 在原表上复现错误 1406。追加 [055](../../migrations/mysql/055_profile_audit_user_ids.sql) 后，在存储层以 64、65、128 个 ASCII 字符的操作人分别验证预先初始化和直接首次 PATCH 两条路径，开启、撤回、读回及审计字段原文均通过。未改 054。
- CR-03：异常同名记录 `deleted/is_default=1` 与有效授权并存时，SQLite HTTP 的 Owner GET/PATCH 和群公开均返回完整性错误，群仍私密且两行原文不变。另在预读后、提交前插入异常记录，验证群写入回滚。
- CR-04：SQLite 与 Memory 均经 `/admin/bots/{bot_uuid}/ensure` 注册，在未调用策略接口时直接公开群，public 通过、protected 拒绝。Memory 重连及首次持久化后重启保留初值。

`cargo check --locked --workspace --all-targets` 通过。12 个包的 `cargo nextest` 通过 2,237 项、跳过 17 项；另一次 HTTP 和策略专项组合通过 122 项（含重叠用例）。独立 MySQL 完整迁移链、Provider 复活隔离和 30 项生命周期场景通过。OAuth 进程级 E2E 通过 21 组场景、2,041 项 HTTP 检查和 85 项启动拒绝检查。没有操作线上数据库，未验证 OceanBase 或真实 Gateway + 前端联调。

独立 `arch-check.sh`：8 项通过、1 项跳过、6 项失败。与修复前 `280261c3cd` 比对，DEP、LINT-1/4、WAIVER-1 及 TEST-1/R25 的静态问题清单一致。R25.3 仍报未发现测试，直接运行 `cargo test --locked --workspace --no-fail-fast -- --list` 成功，输出含 223 行 `conformance_`。API-1 缺 `cargo-public-api`，未计为通过。
