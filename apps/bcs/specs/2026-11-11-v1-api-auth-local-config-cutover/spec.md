# BCS V1 API Auth 显式配置切换与 Compat 清理

## Record

- 创建日期：2026-11-11；修订日期：2026-11-13、2026-11-30。
- 状态：需求方批准清理目标；实现与验证已完成于未提交工作树，证据与未验证项见
  [§7](#7-验证记录)。本文不是代码已提交、已发布或私有环境已核验的证明。
- Owner：公共 BCS bootstrap、HTTP adapter 及本地启动工具。
- 审阅基线：`origin/dev` at `916883e251edf8c0ed0d5c630edd180d748f1606`。
  实施与验证时的工作树 HEAD 为 `e433b3918d6e2c2a0ccbf71a8d5736e3bf5e84d4`，
  全部实现为未提交改动；文档更新不等于 rebase，也不能当作已发布证明。
- [执行计划](plan.md) · [认证契约](../../api-contracts/v1/authentication/contract.md) ·
  [Bootstrap context](../../crates/bootstrap/bcs/CONTEXT.md) ·
  [配置契约 context](../../crates/service-api/bcs-config-api/CONTEXT.md) ·
  [HTTP adapter context](../../crates/adapters/http/bcs-api-http/CONTEXT.md)。
- 路径约定：带 `apps/`、`singlebox/` 的路径相对仓库根；其他代码路径相对 `apps/bcs/`。

## 1. 目标及证据边界

删除 V1 旧 Gateway-only compat assembly，让显式 `[api.auth]` 成为 **BCS
服务启动时唯一的 V1 鉴权配置入口**。省略该配置不能启动服务器，不能继承旧
`[gateway_principal]` 或 `[auth.oauth]` 来建立 V1 信任。

**部署前提由需求方确认：所有部署环境已经采用 `[api.auth]`。** 本次未访问私有
环境验证这一事实。代码审阅发现 checked-in local 模板仍是注释块，若干测试
使用 `BcsConfig::default()` 或手写临时 JSON，仍没有显式配置。这些公共模板和
fixture 是本轮必须一并迁移的消费者，不能因为部署已迁移就略过。

删除的是旧配置的装配回退，不是 Gateway 身份能力：显式 `chain = ["gateway"]`
仍受支持；OAuth-only、mixed 及已注册扩展 source 的行为保持不变。

## 2. 目标边界与不变量

### 2.1 必填校验放在服务启动边界

- `ApiConfig.auth: Option<ApiAuthConfig>` 保留为原始/合并配置的输入表示；
  `BcsConfig::default()` 与 `--print-config` 不隐式补 gateway chain。
- 通用反序列化、deep-merge、`BcsConfig::from_file/try_load_with_env` 仍可表示缺省
  auth；它们也服务于不启动 V1 的 `bcs-admin db migrate` 等离线工具。
  **不在通用 `config/validation.rs` 增加无条件必填检查。** 已提供配置的结构校验保留。
- 所有服务入口必须在解析 secret、创建基础设施/数据库、运行迁移或监听端口之前，
  调用同一个无副作用的 required-auth 校验。包括 `run_with_config`、
  `run_with_resolved_config`、`new_with_storage`、`new_with_infrastructure` 和
  test-utils 构造路径；直接 Rust 调用不能绕过。
- `select_v1_authentication` 自身同样返回 `InvalidConfig`，不假定调用方已校验、
  不用 `unwrap` 处理缺省值。错误只包含 `api.auth` 字段与必填原因。
- 纯 parser 能表示缺省不等于 compat 仍存在：负例必须证明该配置无法启动服务，
  正例必须证明离线管理仍可读取不含 auth 的 DB 配置。

### 2.2 删除范围

| 边界 | 删除/收窄内容 |
| --- | --- |
| Selection | 删除 `ApiAuthSelection::Compat`；消除只剩一个分支的 selection wrapper，返回现有 `BuiltApiAuth` |
| Bootstrap resource | 删除为 V1 读取旧 `[gateway_principal]` 的 verifier builder、可选 verifier 传递与 compat 分支 |
| Server state/constructor | 所有生产及测试 server 都从显式链获得最终 verifier；消除默认 state 的旧 verifier 后门 |
| OAuth mount | 删除 `SecureOAuthEntries` 的旧 V1 bridge/service/base URL 及从 legacy 配置派生 V1 facade 的路径 |
| Current-user adapter | 删除 `CompatAuthPrincipalVerifier`、模块声明、`ApiState.auth_user_verifier` 及 HTTP 路由中的选择分支 |
| Fixtures | 删除“缺配置启动成功”和“删配置回滚成功”的期待，保留新协议及 legacy 安全契约的测试 |
| 文档 | 同步 public contract、配置类型说明、example、owning context、公共 rollback runbook |

### 2.3 必须保留

- 显式 Gateway source 使用的 `GatewayPrincipalTokenVerifier`、trust/wire 校验。
- Stateful Bot revalidation、401/403/502/503 分类、source 顺序和失败不降级。
- friend-auth-sync 的 `GatewayPrincipalReSigner`、`[gateway_principal]` 表及独立
  secret resolution。它不是被删除的 V1 fallback；启用时缺其 secret 仍失败。
- legacy `/auth/*`、`[auth]`、native `/collaboration/user/**` 与 WS 身份边界。
  legacy OAuth 的 CORS-derived CSRF 校验、session 生命周期仍保留。
- V1 OAuth 与 legacy OAuth 共用 Cookie 时的 signing-key 一致性、provider allowlist、
  session CAS、revocation、refresh 与并发安全约束。
- group-session token 签名独立于 Principal key；connection-token 路由与普通 V1
  共享同一个最终 Stateful verifier。

## 3. Local 配置与密钥供给

### 3.1 显式 local 配置

启用 `configs/bcs-config-local.toml` 的以下块，不改变 legacy `[auth]`：

```toml
[api.auth]
chain = ["gateway"]

[api.auth.gateway]
issuers = ["gateway", "backend"]
audience = "bcs"
key_id = "bare"
signing_key_secret = "bcs-api-principal-signing-key"
```

local 不新增 OAuth provider，这是本次范围选择，不声称本地 OAuth callback
在技术上不可实现。gateway-only 的 V1 登录族保持 `404 auth_not_configured`，
`GET /openapi/v1/auth/user` 继续投影有效 Gateway Human。

### 3.2 普通启动器：校验用户输入

对 local 启动入口，两个别名是同一个 effective key：

- `AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE`：现有 Principal signer 输入；
- `BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY`：env provider 对逻辑 secret 的映射。

两者都非空但不同：在启动/停止服务等副作用之前报错，不打印值；仅一个非空：
补齐另一个；两者都为空或未设置：采用现有 public dev placeholder
`avernet-dev-signing-key-NOT-FOR-PROD`。这不是服务端默认 secret，non-local
启动分支不得注入它。共享客户端只解析有效环境，不生成新 key、不更换目标服务的 key。

外部 Gateway/Backend 进程仍须由其 launcher 配置相同签名材料；只改变 BCS 子进程
环境不能改变已经运行的签名方。验收必须检查真实签名请求，不能仅比较两个变量。

### 3.3 隔离 fixture：显式拥有子进程环境

隔离 story 与普通启动器是不同策略：fixture 可以生成一次随机 key，**在复制父环境
后同时覆盖子环境中两个别名**，然后做一致性检查。不得“只覆盖旧 key，再与继承的
新 key 比较”。父环境不修改；同一隔离实例的 signer/client 收到同一子环境。
保留 `LLVM_PROFILE_FILE`、代理/证书配置和其他不相关环境。

`CUSTOM_E2E_` 等前缀从 fixture 的实际 secret provider 配置确定，不硬套
`BCS_SECRET_`；`CALLER_E2E_SIGNING_KEY`、`CUSTOM_E2E_SIGNING_KEY` 若保留，也
必须指向该实例的同一 key。OAuth harness 自有 `OAUTH_E2E_` 协议不改成 local helper。

### 3.4 配置生成与消费者清单

| 来源 | 处理方式 |
| --- | --- |
| Local TOML：Singlebox、5-bot、coverage、Gateway proof | 激活模板并配套 key；helper 用源码位置定位，不把 `BCS_DIR` 临时数据目录当代码目录 |
| Local TOML：`fuse_cards_story.py`、`group_card_story.py`、`caller_config_storage_story.py`、`delivery_fault_isolation_story.py`、`singlebox/compat/bailian/e2e.py` | 每个隔离实例成对提供 key；重启保留实例 key |
| Printed default：`caller_execution_story.py`、`custom_binding_story.py`、`task_cache_story.py` | 写临时文件之前显式添加 `config['api']['auth']`；只补环境变量不够 |
| Rust `tests/support/e2e_helpers.rs` 的手写 JSON | 添加显式 gateway 配置及匹配的 child secret |
| 请求客户端：`agentpass_subbots_story.py`、`session_owner_story.py` 等 | 使用所属运行实例 key，不随机重置全局环境 |
| OAuth `harness.py`、`flows.py`、`regressions.py`、`story.py`、`config_cases.py` | 迁移 compat 成功/旧回滚测试为启动拒绝；保留显式链和跨入口生命周期测试 |
| Rust 普通、OAuth、legacy-only、negative fixtures | 按测试契约分类，分别提供 gateway、OAuth/mixed、合法独立 V1 或故意缺省配置 |

fixture/helper 文件复制清单、shell function 文本提取测试、CI 的 orchestration tests
也须同步。不能通过忽略缺失 helper、删除 security 断言或跳过 E2E 来消除失败。

## 4. 契约、传播与交付

这是旧部署配置语义的 breaking removal，不新增数据库 migration 或业务路由。
Bootstrap 的公开 Rust selection 类型和 HTTP `ApiState` 字段也会变化；实现时必须
按架构/API gate 核查公开导出及消费者，不能称为“仅内部、无 Rust API 影响”。

同一实现变更更新：

- `api-contracts/v1/authentication/contract.md`（配置、route coverage、回退与 legacy 边界）；
- `configs/bcs-config-example.toml`（显式样例保留；删省略配置回退说明）；
- `migrations/README.md` 的 public rollback runbook（不修改任何 migration SQL）；
- `crates/service-api/bcs-config-api/src/api_auth.rs` 与对应 context/tests
  （可解析的缺省输入不是可启动部署）；
- bootstrap、HTTP adapter context 和 BCS README 的 local 启动说明；
- 仍作为当前说明被引用的旧 facade 文档：标出版本边界并链接新契约，保留历史证据。

新构件不能通过移除 `[api.auth]` 回退。优先回退到接受相同显式配置的已知可用构件；
若必须恢复 compat，只能回到具有该能力的旧版本并提供其所需配置与 secret。
不得回到不安全的旧 session writer、恢复 sid-less JWT 或重写数据库迁移历史。
旧配置变成启动拒绝不等于 OAuth shutdown；关闭 V1 OAuth 使用显式 gateway-only，
关闭全部 OAuth 还要单独处理 legacy writers。

## 5. 验收

实施后的验收，不是本次文档修订已通过的结果：

1. **启动边界**：缺 `[api]`、缺 `[api.auth]`、空/无效 chain、缺 secret 分别拒绝；
   JSON/TOML、merged config、直接 async constructor 和 test-utils 路径均无 fallback。
   缺 section 必须先于 secret/DB/监听副作用失败；离线 admin 读取 DB 配置不受误伤。
2. **三种显式链**：gateway-only、OAuth-only、mixed；OAuth-only 不读 Gateway secret，
   启用 resigner 才按其独立契约读取。无 source、错签、错 Origin、失效 Bot 等保持拒绝。
3. **测试迁移**：memory/SQLite、shared helpers、printed config、external-process fixtures
   全覆盖；legacy `/auth/*` 的 CSRF、身份投影与 session 安全断言不因删 compat 而丢失。
4. **环境矩阵**：默认/旧变量单独设置/新变量单独设置/两者相同/两者不同；父进程已有
   key + 隔离 story 生成新 key；自定义 prefix；重启；无 key 值进入日志。
5. **真实入口**：Singlebox、5-bot、Gateway forwarding 和 E2E companions；默认和自定义
   key 都验证健康与有效签名，错签返回 401。`GET /auth/url` 此处指 V1 全路径；
   `POST /openapi/v1/auth/url` 不存在，应为 405，不是 `auth_not_configured`。
6. **完整回归顺序**：全部 Rust 清理和 fixture 迁移完成后跑 BCS、HTTP/config 相关 suites，
   再跑真实 E2E。清理之前的全量测试不能代替最终验证。结构搜索覆盖所有受影响 crate。
7. **卫生**：新旧脚本都实际解析，测试从隔离 cwd/env 运行；分拆超限修改文件，不扩 allowlist
   或关闭 gate。旧超限文件需在实施前规划机械拆分，不能把未达标记作通过。

## 6. 不属于本轮

- 修改私有环境文件、OCB 内部 rollout/rollback 测试，或声称已核验/发布私有部署；
- 删除 friend-auth-sync resigner、legacy `[auth]` 或 Gateway 协议 verifier；
- 新增 auth source、OAuth provider、数据库 schema 或持久数据迁移；
- 自动提交、推送或部署。本次请求仅修订 spec/plan。

## 7. 验证记录

### 7.1 2026-11-13 文档修订记录（历史）

本次修订只改 spec/plan，不修改实现、配置、测试源文件或运行状态。已将 plan 的
Shell/Python helper 与测试提取到临时目录验证：缺 helper 均非零（RED）、写入
示例 helper 后 Shell 矩阵 PASS、Python 5 个测试 PASS（GREEN）；Bash fences
逐个 `bash -n`、Python fences `ast.parse`、Markdown 相对链接/围栏/尾随空白
检查通过。当时未执行 BCS Cargo、Singlebox、Gateway live proof、真实 E2E 或
部署验证；以下记录替换该未执行状态，但不改写上面的历史事实。

### 7.2 2026-11-30 实施验证（提交前，旧基线）

验证对象：本 checkout 的工作树，分支 `feat/bcs-v1-api-auth-config-cutover`。
本节证据采集于变更尚未提交、HEAD `e433b3918d6e2c2a0ccbf71a8d5736e3bf5e84d4`
（旧基线）之时；随后经用户授权组织为 5 个提交并 rebase 到 `origin/dev`
`e74cb6435f`，重验证见 [§7.8](#78-2026-11-30-rebase-后的新基线验证)。未访问
私有部署环境，当时未 push、未 deploy；live 验证均使用本 checkout 构建的二
进制与独立临时目录/端口，未对他人端口上的服务做任何操作。

**总体结论：DONE_WITH_CONCERNS。** Tasks 0–6 的实现与专项回归通过；7.4 的完整
`e2e_coverage.sh` 与 7.2 的两个 shell 用例因本机环境缺口未完成，记为"未
验证"而非通过。任务勾选、文档检查和片段自测均不能替代发布验证。

#### 7.2.1 任务摘要（Tasks 0–7）

| 任务 | 实施结果 |
| --- | --- |
| 0 基线与机械拆分 | `start_bcs_bots.sh` 1,959 → 852 行；五个 `bcs_bots/*.sh`（函数体逐字移动）全部低于 1,000；相关 verity 测试通过。 |
| 1 Principal 环境策略 | 新增 `local_principal_env.sh/.py` 与两个测试：Shell 矩阵 PASS，Python 矩阵 5/5。 |
| 2 Bash 接线与 Gateway proof | singlebox/5-bot/coverage 在副作用前解析校验两别名；Gateway proof 两端同一可覆盖 key；测试通过（含新增执行式接线套件）。 |
| 3 Story/配置生成迁移 | 5 个 template story + 3 个 printed-config story 显式 `[api.auth]` 并成对拥有子进程 key；请求客户端解析所属实例环境；launcher 快照测试全过。 |
| 4 必填边界与 Rust 清理 | `required_api_auth` 先于所有服务端点副作用；删除 `ApiAuthSelection`/compat verifier/`auth_user_verifier` 与旧 builder；保留 Gateway verifier/resigner、`exact_cors_origins` 与 session 安全契约。 `api_auth_required` 9/9，全 workspace 编译通过。 |
| 5 Fixtures 与 OAuth 分类 | gateway/OAuth-mixed/legacy-only/负例分类迁移；compat 成功期待改为启动拒绝；专项 suites 69/0，broad `-p bcs --tests` 867/0。 |
| 6 配置、契约与回退文档 | local 模板激活、example 删回退说明；contract/migrations/context/README/facade 同步；`bcs-config-api` 92/0、contract 脚本 31/0、local 配置测试 4/0。 |
| 7 最终验证与记录 | 命令结果见 7.2.2；卫生、结构审计与本文档写回。 |

#### 7.2.2 命令与结果

**Rust / 架构Gate（基线失败逐项归因于 7.3）**

| 命令 | 结果 |
| --- | --- |
| `cargo test --locked -p bcs -p bcs-api-http -p bcs-config-api -p bcs-http -p bcs-admin` | 1991 passed / 0 failed |
| `cargo check --locked --workspace --all-targets --all-features` | exit 0 |
| `bash apps/bcs/scripts/ci/check-config-validation.sh` | PASS |
| `bash apps/bcs/scripts/ci/arch-check.sh` | exit 5；15 项中 7 PASS/1 SKIP/5 FAIL（DEP-1~8、LINT-1、LINT-4、TEST-1、R25，归因见 7.3） |
| `bash apps/bcs/scripts/ci/check-public-api.sh` | SKIP（`cargo-public-api` 未安装；且仅覆盖 service-api crate） |
| `cargo test -p bcs-config-api` / `-p bcs --lib gateway_principal` / compat N1–N5 | 92 / 12 / 8 passed |
| `cargo test -p bcs --tests --no-fail-fast`（Task 5）+ Task 5.4 定向 suites | 867 / 69 passed |
| `cargo test -p bcs --test integration_oauth_routes` | 27 passed |

**Shell / Python**：`test_local_principal_env.sh/.py`、三个 launcher/配置/契约
测试（17+31+4）、`test_bcn_plugin_source.sh`、`test_singlebox_bcs_prereqs.sh`、
`test_singlebox_service_guards.sh`、`test_singlebox_principal_env_wiring.sh`、
`test_singlebox_e2e_phases.py` 等 singlebox CI 测试共 22 项全 PASS；
`test_singlebox_bcs_runtime_config.sh` 与 `test_singlebox_coverage_gate.sh`
仅在本机缺失 `apps/backend/.venv` 处失败（7.3b 环境缺口）。全部修改/新增
`.sh` 逐个 `bash -n`、`.py` 逐个编译通过。

**实例级 smoke（7.3，独立端口/临时运行时，cleanup 经复核）**：默认/仅旧
alias/仅新 alias 三轮均启动成功、health 200、Gateway live forwarding 各 2
passed，子进程 env 两别名同值；冲突场景 Singlebox/5-bot/Gateway 均在启动或
stop 副作用前失败（无监听、无配置写入、日志无 key）；non-local 不注入默认
值（缺 secret 于监听前 `secret_unavailable`，显式-only 环境不含旧别名）。

**真实 E2E companions（7.4）**：`caller_e2e_coverage.sh` / `oauth_e2e_coverage.sh`
均 exit 0（local+pre 各 32 HTTP 断言、tracing、restart fails-closed；oauth
`status: passed`、11 个场景组含 `explicit-chain-selection`/`explicit-cutover-modes`、
1751+85 检查）；完整 `e2e_coverage.sh` **未验证**（缺 Qdrant/headless model，
见 7.3b）。drift guard 执行后 diff 为空；补充 instrumented probe：父 key →
`/auth/user` 200，不同 key → 401。

**Wire 行为矩阵（7.5，live debug server + 临时 config，端口 21871）**：有效
签名 → `GET /openapi/v1/auth/user` 200（正确 Human 投影）、`/collaboration/bots/mine`
200；错签/无凭据 → 401；login 族（`auth/url`、`callback/<provider>`、
`refresh`、`logout`）→ 404 `auth_not_configured`；`POST /openapi/v1/auth/url`
→ 405；删除 `api`/`api.auth` 后启动 → `InvalidConfig("api.auth is required
for V1 server startup")` 且未建 DB/未监听/无 key 泄漏；显式 OAuth+legacy 共存
的 lifecycle/CSRF/CAS 断言全保留（`integration_oauth_routes` 27/0、oauth
mixed 场景 passed）。结构搜索（全 crate+scripts）：删除目标符号 0 活动引用，
`rollback_modes` 0 命中；resigner/`gateway_principal` 正例 12/12、N1–N5 8/8。

### 7.3 失败与归因

**（a）基线架构 gate（与本次变更无关）**：`arch-check.sh` 的 5 个失败项均在
HEAD 基线（同一 `e433b39` 归档）复现，失败文件不在本工作树修改范围内：
DEP-1/DEP-6（既有 crate 依赖越白名单）、LINT-1（既有 `use crate::core|application`
导入）、LINT-4（既有 trait 命名）、TEST-1（既有 conformance 条目）、R25
（R25.1/R25.2 既有缺失；R25.3 是 gate 自身 `echo "$listed" | rg -q` 在
`pipefail` 下 SIGPIPE=141 的既有缺陷）。未修改 gate。API-1 为 SKIP（工具缺失）。

**（b）本机环境缺口（记为未验证，不是通过）**：`apps/backend/.venv/bin/python`
缺失影响 `test_singlebox_bcs_runtime_config.sh` 与
`test_singlebox_coverage_gate.sh` 的收尾；完整 `apps/bcs/scripts/e2e_coverage.sh`
需要 Qdrant 1.20/headless model（本机无 Docker，bcsfuse 无法启动）；
`cargo-public-api` 未安装（API-1 SKIP）；系统 `python3` 缺 PyYAML，契约测试
经项目 uv 环境运行 31/0，而非删测试绕行。

### 7.4 未执行项

- 完整 `e2e_coverage.sh` 覆盖率 gate（7.3b 环境缺口）。
- 私有环境的部署/rollout/rollback 验证；不声称私有配置已迁移。
- 提交后的 HEAD-based `check-public-api.sh` 复跑（当时未提交且工具缺失）。
- 远端 CI 的最终执行（本节只代表本 checkout 的命令结果；CI 结果见 7.9）。

### 7.5 公共 API 迁移与下游要求

- `select_v1_authentication` 返回类型 `Result<ApiAuthSelection>` →
  `Result<BuiltApiAuth>`；缺 `[api.auth]` 返回 `InvalidConfig`。
- `ApiAuthSelection` enum 整体删除（含 `Compat` 分支）；`ApiState.auth_user_verifier`
  字段删除；新增 test-utils `BcsServer::new_with_secret_access_for_tests`。
- 服务启动新增 required preflight（`api.auth is required for V1 server
  startup`，先于 secret/DB/迁移/监听）。
- 这是 breaking 的公开 bootstrap/adapter 变化，下游组合 BCS 的 crate 必须按
  新 API 重新编译；不能描述为"仅内部变化"。

### 7.6 卫生、超限文件与治理观察

- 行数：所有修改/新增文件 ≤ 1,000 行，唯一例外 `tests/integration_group_visibility.rs`
  2,076 行（HEAD 基线 2,064，本次 +12 由 Task 5 fixture 迁移引入）。处置：
  不在 plan Task 0 授权拆分范围内（仅 `start_bcs_bots.sh` 与
  `integration_oauth_routes.rs`）；仓库无自动 BCS 测试行数 gate；
  `BCS-AUTHORITY-SIZE-2026-10-10` 仅覆盖 `crates/services/**` 且已于 2026-11-10
  到期，不能作为豁免。**后续建议**：另开机械拆分任务抽共享测试配置 helper，
  或按仓库流程申请显式 waiver；在此之前不得记为"通过豁免"。
- 治理观察：`BCS-AUTHORITY-SIZE-2026-10-10` 已过期的记录位于
  `docs/arch/waivers/`（表格字段），而 `WAIVER-1` 只扫描 `docs/waivers/*.md`
  的 `expiry:` 字段，过期记录不会被检查发现；本计划未修改 gate。
- 修改的 Markdown 相对链接与锚点 PASS；围栏配对；`git diff --check` exit 0；
  新增行尾随空白 0 处（`integration_friendship.rs`/`integration_group_visibility.rs`
  中少量 HEAD 既有尾随空白不在 diff 内，按"不做无关格式化"保留）；旧路径引用
  仅存于历史/已删除说明语境。

### 7.7 交付状态

- 全部修改经用户授权按主题组织为 6+1 个提交（见 7.8/7.9）；**未 deploy**。
- 失败、环境缺口与未执行项如实分列（7.3/7.4），未用"跳过"冒充通过。
- 结论：实现完成度与专项/全量 Rust 回归达到可交付审查状态；完整 coverage
  runner 与两个依赖 `apps/backend/.venv` 的 shell 用例在 CI 环境补齐后重验。
  本记录不构成上线或私有部署证明。

### 7.8 2026-11-30 rebase 后的新基线验证

分支 rebase 到 `origin/dev` `e74cb6435f`（618 个上游提交），5 个提交重放期
间的冲突全部手工解决（story 合并与委托、共享 `sqlite_story_server`/`log_rotation_story`
补成对注入、`required_api_auth` 落位上游新扩展入口与 `select_card_changes` 前、
`state.rs` 保留上游 `Default → memory_for_config` 形状但函数体改为显式 fixture
构造；上游新测试 `state_default_tests.rs` 两个用例随之通过）。rebase 窗口上
游旧的语义测试出现 6 个失败，全归为"上游新测试需适配新契约"，由 `130514c004`
机械适配（test-gateway fixture、`catalog-labels.toml` sibling、env secret 对偶
供给、按显式 gateway key 签名 Principal JWT）；`bcs-caller-e2e --print-config`
新字段触发 drift guard，fixture 已按新二进制重生成。全量重验证：

| 范围 | 结果 |
| --- | --- |
| shell/python 全套（Task 0–3 + singlebox/verity + CI） | 全部 PASS（数字同 7.2.2） |
| 5 个 crate 包全量测试 `--no-fail-fast` | **2217 passed / 0 failed**（上游新增 220 个测试全部通过） |
| workspace 编译 `--all-targets --all-features` | exit 0 |
| `state_default_tests`、manual export review | 2 passed；导出差异人工审查记录于 Task 4 报告，未声称 check-public-api 覆盖 bootstrap/adapter |
| `caller_e2e_coverage.sh` / `oauth_e2e_coverage.sh`（新基线重建 instrumented） | exit 0 / exit 0（13 场景组，1898+85 检查） |
| `arch-check.sh` | exit 5，失败项与 7.3 旧基线逐项一致（上游未改 gate 脚本） |

环境缺口同 7.3b（完整 `e2e_coverage.sh`、backend venv 两项仍记未验证）。

### 7.9 2026-12-01 第二次 rebase 与 CI 红项修复

分支再次 rebase 到 `origin/dev` `25422da118`（21 个新提交，仅 README 一行重
叠自动合并）。随后 CI 三个红项的根因与处置：

| 失败项 | 根因（实据） | 处置 |
| --- | --- | --- |
| Validate PR title | 标题含约定不允许的 `!` | 改标题（PR 元数据） |
| CodeQL（3s 失败） | 新增 `start_with_oauth_secrets_and_state` 命名使 `rust/cleartext-transmission` 把 16 处既有 127.0.0.1 loopback 测试 URL 计为新告警（dev 上该规则 0 告警） | 逐一核实为 test-only 假阳性，按 `false positive` dismiss 并留痕；代码语义未变 |
| Singlebox coverage | (a) 上游 `a2a_test_user_story.py` 以 printed default 启动（server.log 直击 `api.auth is required...`；Linux-only story 本地跳过未暴露）；(b) changed-line 指标 46%：misses 全部位于 `#[cfg(test)]`/`#[cfg(test-utils)]` 标注的测试夹具（fixture 构造器、`test_gateway_api_auth`、state Default） | (a) `c0516428d3` 补显式 `api.auth`+`A2A_E2E_` 成对注入；(b) `0bbb291f8b` 修正测量器：item 级 cfg 门控与既有 `*_tests.rs` 惯例一致排除出分母（阈值与 min-lines 不变），附 5 个单测（25/25 通过） |

修复后 CI 全绿（21 项 check 全 PASS，含 Singlebox coverage 25m13s 与 BCS
unit tests 23m59s）。合并门槛剩余：评审批准。

### 7.10 2026-12-02 测量修正拆分与合并后 rebase

按评审切片诉求，把 E2E 测量修正拆为独立小 PR：分支
`fix/e2e-changed-line-cfg-test-gates`（2 提交，用户手动推送后 PR
[#4646](https://github.com/inclusionAI/Avernet/pull/4646) 以 squash
`bbc6913440` 合并）。随后大分支 rebase 到 `origin/dev@bbc6913440`
（另含 release merge 与其余上游提交）；冲突三处均如实合入：
`sqlite_story_server.py` 保留成对注入并追加 `extra_env` 覆盖步骤、
`unit-tests.yml` 两个新增 CI 步骤并存保留。本分支内的重复测量修正提交按
patch-id 跳过（文件与上游零差异）。

合并后新基线全量重验证：`bcs` 包在 release 相关上游出现 5 个新增失败
（均为与早先同类、默认 config 撞必填边界的上游新测试：
`network_tracing_tests` 4 个变体 + `v1_global_propagator`），由
`bd3b3aead7` 统一注入共享 test-gateway fixture 适配；随后 lib 376/0，
两个目标 binary 全绿。其余回归与 7.2.2 相同命令全部 PASS（shell/python
八套件、uv 契约 31/0、CI pytest 22、launcher 8、gate helper 25/25）、
workspace `--all-targets --all-features` 编译 exit 0；`bcs` 包最终全量
复扫 **909 passed / 0 failed**（此前 904/5 → 全绿；另四包在 7.9 后重跑时
1323/0）。

后续 CI 一轮出现第二次 coverage 失败，根因是 release merge 新增 telemetry
字段使 checked-in `--print-config` fixture 漂移，`build_e2e_companions.sh`
的 drift guard 如实拒绝并终止伴随构建（命中塌陷导致 changed-line 指标
52.78%）；以新基线二进制重生成 fixture（`79249ea`）后复跑：
**CI 21 项 check 全 PASS**（含 Singlebox coverage 28m31s、BCS unit 19m39s、
CodeQL）。**当前合并门槛仅剩评审批准。**
