# BCS V1 API Auth 显式配置切换与 Compat 清理

## Record

- 创建日期：2026-11-11；修订日期：2026-11-13。
- 状态：需求方批准清理目标，待实施；本文不是代码已交付或已发布的证明。
- Owner：公共 BCS bootstrap、HTTP adapter 及本地启动工具。
- 审阅基线：`origin/dev` at `916883e251edf8c0ed0d5c630edd180d748f1606`。
  当前工作树代码仍在 `99ca65a9e244d8378e8236b20db05701af0afdaf`；两者之间
  本项鉴权接线与启动入口没有变化。实施前重新比较变更，不能把文档更新当作 rebase。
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

2026-11-13 本次修订只改 spec/plan，不修改实现、配置、测试源文件或运行状态。
已将 plan 的 Shell/Python helper 与测试提取到临时目录验证：缺 helper 时均非零
（RED）；写入示例 helper 后 Shell 矩阵 PASS，Python 5 个测试 PASS（GREEN）。
Bash fences 逐段 `bash -n`、Python fences `ast.parse`、Markdown 相对路径/围栏/
尾随空白检查通过。测试中使用公开测试值，临时目录已清理。

未执行 BCS Cargo、Singlebox、Gateway live proof、真实 E2E 或部署验证；Rust 示例
尚未集成编译。实现验证命令、成功/失败及未执行项在执行计划完成后另行记录。
文档内代码示例的临时运行结果不能替代真实 BCS/Singlebox 验收。
