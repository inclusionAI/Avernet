# 五表存储改造：开发进度与验证记录

日期：2026-11-27。状态：**第一阶段切换完成，完整执行协议尚未交付**。

以下初始实现与验证为历史记录，其中七个物理外键已被文末“移除物理外键”修订替代；不得将原外键测试结果作为当前数据库引用保护的证据。

## 已实现范围

1. 增加 [MySQL DDL](../../src/agentclaw/community/core/task/context_collab/sql/2026_11_27_product_relational_storage.sql)、三个新模型和共享 Collet/Event 新列、索引、七个真实外键。Stage 保留约定的 15 列，不含 attempt 等七项排除字段；Collet 只增加约定四列，Event 只增加两个关联列。
2. 增加严格 Profile config YAML 编解码、独立生命周期枚举及存储元数据记录；新创建 DRAFT、creator=modifer 来自可信主体；保留四字段 execution encode，不改变执行摘要。不向旧 snapshot Profile 解码器补造历史生命周期/审计事实。
3. 增加独立 Profile 使用授权 Protocol 与默认拒绝实现。业务仓储显式注入发布、使用及运行读取授权；不凭 creator/modifer 赋权。
4. 增加 `SqlProductBusinessRepository`：新建/读取 Profile；在 Profile 锁定并重读 ONLINE 后，一个事务建立真实 Collet、初始 rollout、静态 stages、current 指针和 creation Event；提供一致快照的授权业务历史/类型明确的子级定位。无旧六表读写、无控制快照、无通用回执/Outbox/slot。
5. 增加阶段 JSON/容量解码校验、按确切 YAML name 顺序加载、完整父子/axes 检查及 12 MiB 聚合边界。SQLite 显式 BEGIN/BEGIN IMMEDIATE，MySQL 显式 REPEATABLE READ；其他未验证方言拒绝。
6. 旧字符串版本 Profile ORM 指向 `_legacy_v1`，保留旧字节/摘要；L4 读写与 Task 解码拒绝 product roots，L4 append 保留 product audit 命名空间。已有环境部署前必须完成同名表检查和条件更名；本轮未执行数据库迁移。
7. 增加反馈确定性 event_id 编码，但**没有开放反馈 writer**；真实 SQLite 反例证明当前 Event 唯一索引不提供跨 context 仲裁。

当前能力与部署边界已提升到 owning [RELATIONAL-STORAGE.md](../../src/agentclaw/community/core/task/context_collab/l6_products/persistence/RELATIONAL-STORAGE.md)。该仓储只实现业务存储基础，不实现旧 `RolloutRepository` Protocol；新业务 view 不伪造 revision、attempt、route 或 MultiRollout 控制字段。

## 尚未完成，不能据此上线切换

- 方案第 4.1 节缺口：移除控制事实后，异步派发/回调、防陈旧、完整 session 路由、取消、运行恢复、策略 fence/预算/deadline 的替代合同及其真实宿主能力。
- 无 attempt/revision 的签名进度协议、执行适配器和消费者；自动观察/验收落库、父级汇总、human 反馈后 Agent 决策及后继 rollout 的完整执行链路。
- 方案第 4.3 节跨 context UUID 仲裁，以及 Agent 事务外执行后的合法提交依据。
- 五表仓储的正式服务/HTTP/DI 切换、正常 metadata 中旧六表退出、状态管理入口及历史数据迁移/回滚工具。当前 ProductProfileService/worker 继续使用旧 v2，不能把新业务 view 强塞给旧引擎。
- 真实 MySQL/OceanBase DDL、并发锁/隔离/字符集限制及真实 provider/host 验证。

未另建被排除的五张配套表，未将被删除的控制字段藏入其他业务列/Event；也未用默认空值或 process cache 冒充持久化。因此不能把本轮进度写成“开发和测试全部完成”。

## 实际验证

### 开发前基线

```bash
cd apps/backend
DEPLOY_PROFILE=test .venv/bin/python -m pytest \
  tests/community/core/task/context_collab/product_profile_service \
  tests/community/core/task/context_collab/multi_rollout \
  tests/community/repository/task/context_collab -q --tb=short
```

结果：594 passed，19 warnings。

### 新增存储套件

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest \
  tests/community/repository/task/context_collab/product_relational -q --tb=short
```

结果：45 passed。真实文件 SQLite、多连接、PRAGMA foreign_keys=ON；覆盖五表独立建库、原子创建与 Event 注入故障回滚、current/前驱/阶段复合 FK、跨用户配置使用与运行 owner、DRAFT/OFFLINE 拒绝、确定性反馈 ID 及唯一范围反例、纯读、原 YAML 阶段顺序、严格 YAML/JSON、8192/8193 字符及 65535/65536 UTF-8 字节边界。另使用真实 CommunitySqliteDatabase 验证其已经开启事务时不会再次 BEGIN，创建和查询均可通过真实插件独立读取验证。

### 原合同及新增测试组合

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest \
  tests/community/core/task/context_collab/product_profile_service/test_models_yaml.py \
  tests/community/repository/task/context_collab/test_models.py \
  tests/community/repository/task/context_collab/product_relational -q --tb=short
```

结果：114 passed。开发中曾有一次较大回归为 1937 passed / 3 failed：一处因尝试扩展旧四字段 ProductProfile，被恢复为原 execution value，并新增独立存储记录；另两处是 L4 新列的精确 schema 断言未同步，现已按新增 DDL 修改，未删除或放宽字段断言。上述 114 个组合测试已复验这三处。

### 完整 Backend CI

```bash
BACKEND_CI_PYTEST_WORKERS=8 bash scripts/ci_test.sh
```

结果分开记录：

- pytest 完整执行：**35602 passed、41 skipped、740 warnings，13 subtests passed**；耗时 736.22 秒。包含架构和现有 context_collab/HTTP/DI/legacy 回归，源文件在本次最终执行期间未再修改。
- 总行覆盖率 **90.81%**。标准报告检查器针对原 git 范围的变更行覆盖率 **90.83%（2784/3065）**。
- 包装脚本最后一步退出 **72**：其 `command -v python` 选到本机 `/usr/local/bin/python` 的 Xcode 占位程序，无法启动报告检查器；pytest 本身已成功完成。**不把这次包装脚本执行记为整体通过**，也没有改脚本或关掉门禁。
- 使用项目 `.venv/bin/python` 对相同 JUnit/XML、阈值和已 fetch 的同一 git 范围补跑 `singlebox/ci/report_check.py`：case pass rate 100%，line coverage ≥75%，change line coverage ≥80%，全部通过，退出 0。
- gate 的 base 为 `7c4545e6b4a1d21177d332e53326fb6dfa91956d`，head 为 `d10cb044b603068a137619ff923bcce5b7ae8a63`。`--head HEAD` 不包含本次未提交工作区，因此另基于 `git diff --unified=0 HEAD` 加全部新增 Python source，对 XML 的实际可执行行补算：**工作区新增/修改可执行行覆盖 393/419 = 93.79%**。不拿原 HEAD 范围的 90.83% 冒充本轮工作区覆盖。
- 再次运行包装器时应将项目 venv 放到 PATH 前面，例如 `PATH="$PWD/.venv/bin:$PATH" BACKEND_CI_PYTEST_WORKERS=8 bash scripts/ci_test.sh`。该整条修正后的包装命令未重复跑第三遍；已单独补验失败的报告门禁。

补验命令（仓库根目录，base 使用上次脚本已 fetch 的同一 merge target）：

```bash
apps/backend/.venv/bin/python singlebox/ci/report_check.py \
  --junit apps/backend/pytest_report/TEST-junit.xml \
  --coverage apps/backend/pytest_report/TEST-cov.xml \
  --source-root "$PWD/apps/backend/src" \
  --min-case-pass-rate 100 --min-line-coverage 75 \
  --base 7c4545e6b4a1d21177d332e53326fb6dfa91956d --head HEAD \
  --min-change-line-coverage 80
```

一次中间的四 worker 全量运行在修正真实 SQLite 插件事务适配后主动中止并重跑，不能算通过；上述八 worker 结果才是最终源码的完整 pytest 证据。

### 静态验证与未验证边界

- 改动 Python 的 ruff format 与 `ruff check --select F` 通过。
- 新增/修改 source 均未超过 1000 行；`git diff --check` 通过。
- 修改/新增 Markdown 的相对链接检查通过；`specs/README.md` 原有 `2026-11-23-swarm-execution-interactions/spec.md` 死链接在 HEAD 中已存在，本次保留并单列，不称整个旧导航全部无误。
- 新模型的 MySQL 方言编译/类型/默认值和实际 SQLite FK 已验证；不是目标 MySQL/OceanBase 执行证据。
- 当前机器没有可用的 mysql/docker 命令，未运行目标库、生产迁移/回滚、provider/host 集成。
- 未进行 commit/push，未执行部署或删除实际表。既有文档改动保留，当前仅在工作区继续开发。

## 后续调整：Profile config TEXT 与索引名（2026-11-27）

- 按用户要求将目标 `ac_context_collab_product_profile.config` 从 MEDIUMTEXT 改为 TEXT，DDL/ORM/方案保持一致；非唯一 scope/name 索引改名为 `idx_cc_profile_scope_name`，列顺序仍为 avernet_tenant/env/name。
- 完整 YAML 编解码上限同步从 1 MiB 收紧为序列化后 65535 UTF-8 字节；创建和读取均检查，超限不截断。旧字符串 Profile 和 snapshot v2 的 JSON 配置合同不变。
- 补充 MySQL 方言类型/索引断言、实际 SQLite 索引反射、ASCII/中文 65535/65536 字节边界、失败创建不遗留记录，以及拒绝直接写入 SQLite 的超限存储值。
- 当前容量约束及已有五表结构升级前的停写/容量检查要求已更新到 owning [RELATIONAL-STORAGE.md](../../src/agentclaw/community/core/task/context_collab/l6_products/persistence/RELATIONAL-STORAGE.md)。本次不改变执行链路/DI 切换的未完成状态。

实际验证（`apps/backend/`）：

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest \
  tests/community/repository/task/context_collab \
  tests/community/core/task/context_collab/product_profile_service -q --tb=short
```

结果：**508 passed，19 warnings**。修改 Python 的 Ruff lint/format、文件行数、Markdown 相对链接和 `git diff --check` 均通过。本次未重跑 Backend 全量 CI，未执行目标 MySQL/OceanBase ALTER、实际迁移或部署，未 commit/push。已有环境不能仅更新 bootstrap SQL；必须先处理超限历史配置，再按实际 schema 评审列类型调整和索引重命名。

## 后续调整：移除物理外键（2026-11-27）

- 按“研发规范禁止外键”的要求，移除 ColletRollout 的 `fk_cc_rollout_collet` / `fk_cc_rollout_predecessor`、StageRollout 的 `fk_cc_stage_rollout`；同份 SQL 中 Collet/Event ALTER 的其余四个外键也一并移除，避免后续步骤同样报错。ORM 不再注册任何上述外键，关联 ID 列、普通/唯一索引全部保留。
- 当前原子创建、Profile 行锁、current/前驱/阶段父子链和 creation Event writer 校验保持不变。将依赖数据库外键拒绝的测试改为在真实 SQLite 写入坏关联后，验证仓储读取明确拒绝；补充缺父/孤立 stage、审计写入前拒绝和唯一键回滚测试。
- 验证五表 metadata、MySQL 方言编译和实际 SQLite 反射均无物理外键，迁移 SQL 无外键语句；SQLite 仍保持 `PRAGMA foreign_keys=ON`，没有关闭检查或绕开门禁。两张新表的关联索引在 ORM 和实际 SQLite 中均精确验证。
- 同步方案全部六条 CREATE/ALTER 和 owning [RELATIONAL-STORAGE.md](../../src/agentclaw/community/core/task/context_collab/l6_products/persistence/RELATIONAL-STORAGE.md)。明确数据库不再提供引用 RESTRICT 保护；尚未开放的 stage/反馈 Event writer、后继运行和删除操作必须配套事务校验，不能宣称本次已补齐这些运行路径。
- 已存在的外键不会因更新 bootstrap 自动消失，需停写、核验实际 schema 后走评审过的升级操作；关联列/索引不得随之删除。此前部分 DDL 若已成功，续执行前先检查已增加列和索引，不盲目重跑整个脚本。

实际验证（`apps/backend/`）：

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest \
  tests/community/repository/task/context_collab/product_relational -q --tb=short
```

结果：**61 passed，18 warnings**。本次未执行目标数据库 DDL/迁移或部署，未 commit/push。

相关仓储、服务、MultiRollout 与架构回归：

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest \
  tests/community/repository/task/context_collab \
  tests/community/core/task/context_collab/product_profile_service \
  tests/community/core/task/context_collab/multi_rollout \
  tests/community/architecture -q --tb=short
```

结果：**1119 passed，45 warnings**，170.44 秒。修改 Python 的 Ruff check/format、source 行数（均不超过 1000 行）、Markdown 相对链接/锚点、六条 DDL 与方案逐条一致性及 `git diff --check` 均通过。本次未重跑完整 Backend CI，也没有目标 MySQL/OceanBase 执行证据；不将 MySQL 方言编译和 SQLite 验证写成目标库部署通过。

## 后续调整：Stage 唯一键与普通索引命名（2026-11-27）

- 按用户要求移除 `ac_context_collab_stage_rollout` 的 `uk_cc_stage_name`、`uk_cc_stage_parent_id` 两个唯一键；SQL/ORM/测试和 owning 文档同步更新。阶段名称重复不再由数据库拒绝，改由仓储按确切 Profile YAML 分组并在读取时 fail closed；新增反向用例证明无数据库约束时重复名称仍被业务读取拒绝。
- 五表本次新增的普通索引名统一改为 `idx_` 前缀：`idx_cc_collet_profile_status`、`idx_cc_collet_current`、`idx_cc_rollout_predecessor`、`idx_cc_rollout_scope_collet`、`idx_cc_stage_scope_rollout`、`idx_cc_event_rollout`、`idx_cc_event_stage`、`idx_cc_event_stage_parent`。DDL/ORM/实际 SQLite 反射和方案一致，当前迁移 SQL 中不存在 `ix_cc_` 名称。
- 已安装环境不会被 bootstrap 更新自动改名或删键：需停写、核验实际 schema，再经评审的升级操作把旧 `ix_cc_*` 改为对应 `idx_cc_*`；删除 Stage 两个唯一键前必须先清理或隔离重复阶段名。关联字段和保留索引不得删除。
- 测试补充 Stage 无二级唯一键、五表普通索引全部使用 `idx_` 且回归配置索引仍为 `idx_cc_profile_scope_name`；把仅依赖 Stage 唯一键的数据库 IntegrityError 测试收敛到 Rollout，Stage 的重复名由应用校验用例覆盖。

实际验证（`apps/backend/`）：

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest \
  tests/community/repository/task/context_collab/product_relational -q --tb=short
DEPLOY_PROFILE=test .venv/bin/python -m pytest \
  tests/community/repository/task/context_collab \
  tests/community/core/task/context_collab/product_profile_service -q --tb=short
```

结果：存储专项 **62 passed，18 warnings**；相关仓储和 ProductProfileService 回归 **523 passed，19 warnings**。Ruff format/check、DDL 与方案逐条一致性、Stage 唯一键不存在、新普通索引 `idx_` 前缀、Markdown 链接/格式和 `git diff --check` 均通过。未执行目标数据库 ALTER/迁移，未运行完整 Backend CI，本节变更尚未 commit/push。

## 后续调整：迁移 SQL 字段 COMMENT（2026-11-27）

- 按用户要求，`2026_11_27_product_relational_storage.sql` 中 Profile/ColletRollout/StageRollout 的全部 CREATE 字段，以及 Collet/Event 的所有 ADD COLUMN 字段都补充明确 MySQL `COMMENT`。方案中的 6 条 DDL 与 SQL 文件逐字保持一致，字段含义不再只依赖外部文档。
- 新增静态测试确保迁移 SQL 的 ADD COLUMN 和建表列都有 `COMMENT`，并保留无外键、`idx_` 索引前缀和 Stage 无唯一键的检查。SQLite 不反映 MySQL COMMENT，本项只验证 SQL 文本和方案一致性。

实际验证（`apps/backend/`）：

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest \
  tests/community/repository/task/context_collab/product_relational -q --tb=short
```

结果：**63 passed，18 warnings**。DDL 与方案逐条一致、SQL 中无 `ix_cc_` 新索引名、Stage 无两个业务唯一键、Markdown 链接/格式和 `git diff --check` 通过。未执行目标数据库 DDL/迁移，未 commit/push。


## 后续调整：第一阶段服务/DI 切换（2026-11-28）

按“长期方案，不再补建旧 `ac_product_*` 表”的要求，本阶段完成：

- `ProductProfileRuntimeModule` 不再绑定 `SqlProductRuntimeRepository`。`ProductProfileRepository` 和 `RolloutRepository` 均由新增 `ProductBusinessRepositoryAdapter` 提供，底层为 `SqlProductBusinessRepository`。
- Profile 创建通过五表正式存储，不再执行 publication/use allowlist/deny-all 检查；仍依赖已有认证 actor scope 和结构化配置编译，不要求执行/证据/MultiRollout 能力。
- Collet 创建在能力校验通过后写五表：Collet、首个 Rollout、静态 StageRollout、Event 和 current 指针。Profile 必须为 `ONLINE`，默认创建仍为 `DRAFT`。
- 服务查询 `get_collet`/`locate` 从五表业务历史重建，不读取旧表；未实现的 runtime mutation contract 不伪造，也不再回落到旧表。

明确限制：五表当前没有 runtime revision、attempt、lease、dispatch、route、receipt、outbox、slot 或 MultiRollout control facts。适配器对 `save`、late delivery、intent claim/finish 等修改路径显式拒绝；`replay` 不伪造回执。因此 interactive、进度上报、runtime worker 和完整 MultiRollout 控制流尚未切到五表。这解决的是 Profile/Collet 创建链路的生产报错，不是完整执行协议交付。

新增服务适配测试：

```bash
cd apps/backend
DEPLOY_PROFILE=test uv run --no-sync pytest \
  tests/community/repository/task/context_collab/product_relational/test_service_adapter.py -q
```

结果：**3 passed**。覆盖 DI 使用五表适配、Profile 创建不要求 execution/MultiRollout 能力、能力未安装时 Collet 不落库，以及 ONLINE Profile 在 capability 准入通过后原子写 Collet/Rollout/Stage/Event。

组合回归：

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest \
  tests/community/core/task/context_collab/product_profile_service \
  tests/community/repository/task/context_collab/product_relational -q
```

结果：**246 passed**（完整 ProductProfileService + 五表存储套房）。HTTP 与架构：

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest -q \
  tests/community/adapters/http/task/test_context_collab_products.py \
  tests/community/architecture
```

结果：**501 passed**。以上为 SQLite 单测、HTTP 协议替身和架构门禁结果；未执行目标 MySQL/OceanBase 迁移、生产部署、真实 Bot/provider 或 runtime worker 验证。


## 后续调整：结构化 Profile stages YAML（2026-11-28）

- 按“存储内 stages 也要求 YAML 格式、config 总体更可读”的要求，将新写入的 Profile schema 升级为 `product-profile/config@2`。`stages` 现在是结构化 YAML 列表，不再是带 `\n` 转义和续行反斜杠的字符串。
- API 输入仍然接收 `stages: str`。写入前先执行既有 `compile_stages` 严格校验，再规范化为存储原生 stage/candidates/depends_on/acceptance 图；用户缩进、注释和折行不再作为配置权威字节保留。
- 读取兼容旧 `product-profile/config@1` 字符串 stages 格式，因此部署前已创建的 Profile 不会失效；新写入只使用 `config@2`。
- 服务对外 `ProductProfile.stages` 类型仍为 YAML 字符串。新写 Profile 读回时返回规范化的 YAML 字符串，而不是调用方的原始文本。
- 更新编码/解码测试：验证新 YAML 列表、schema 校验、重复/别名/未知字段拒绝、旧字符串格式兼容、以及 MySQL TEXT 65535 UTF-8 字节边界。

验证：

```bash
cd apps/backend
DEPLOY_PROFILE=test uv run --no-sync pytest \
  tests/community/core/task/context_collab/product_profile_service \
  tests/community/repository/task/context_collab/product_relational -q
```

结果：**246 passed**。包括 HTTP 与架构后的组合回归：

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest -q \
  tests/community/core/task/context_collab/product_profile_service \
  tests/community/repository/task/context_collab/product_relational \
  tests/community/adapters/http/task/test_context_collab_products.py \
  tests/community/architecture
```

结果：**747 passed**。本次不需要新增数据库列或执行 DDL；不迁移已有 `config@1` 行，也尚未执行目标库部署。


## 后续调整：受限 ProductProfile 更新接口（2026-11-28）

- 新增 `ProductProfileServiceProtocol.update_product_profile`，Repository seam 同步提供 `update_profile`，并由 `ProductBusinessRepositoryAdapter` 直接写入 `ac_context_collab_product_profile`。更新在 Profile 行锁事务中校验 tenant/env、生命周期、YAML 和完整 config 65535 字节边界。
- 生命周期规则：DRAFT 可修改 `name`、`description`、`stages`，也可在同一次请求中 `DRAFT -> ONLINE`；ONLINE 只允许 `ONLINE -> OFFLINE`。`DRAFT -> OFFLINE`、`OFFLINE -> ONLINE` 和仅重复当前状态的 no-op 拒绝。ONLINE/OFFLINE 配置内容禁止修改，避免历史 Collet/rollout/stage 与上线时配置失配。
- 更新不开放 composition 参数，服务固定重新使用默认 MultiRollout NEST Swarm。修改 stages 时先重新编译校验，再写 `product-profile/config@2` 结构化 YAML。运行能力仍不在 Profile 更新链路中检查。
- 服务先通过记录的 Profile owner 做现有 runtime authorization，再调用仓储；`creator` 保持不变，`modifer` 写入可信调用者，响应通过 `ProductProfileRecord` 返回 description/status/creator/modifer。
- 新增 HTTP：`PATCH /api/v1/collaboration/task/products/profiles/{profile_id}`。请求字段全部可选但至少一个，`status` 仅接受 `ONLINE`/`OFFLINE`，strict schema 拒绝未知字段/DRAFT，入口日志只记录字段名和字节数，不打印 stages/description 原文。本阶段不新增外部 `/openapi/v1` 路由。

验证：

```bash
cd apps/backend
DEPLOY_PROFILE=test uv run --no-sync pytest -q   tests/community/core/task/context_collab/product_profile_service \
  tests/community/repository/task/context_collab/product_relational
```

结果：**257 passed，19 warnings**。

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest -q   tests/community/adapters/http/task/test_context_collab_products.py \
  tests/community/architecture
```

结果：**504 passed，45 warnings**。本次不改变 DDL、不新增表列、不迁移历史 `config@1` 行，也未执行目标 MySQL/OceanBase、生产部署或真实 Bot/provider 验证。

## 后续调整：宿主 Product runtime 能力接入（2026-11-28）

按“不能修改测试契约造假，能力必须真实接入”的要求，本阶段将
`ProductProfileRuntimeModule` 从静态 fail-closed 绑定升级为共享组合根：

- `OpenApiBotDeliveryPort`、`BotRepository` 与 `NotifyMessagesProvider` 已由当前部署基础设施安装时，自动装配 `BotRepositoryRolloutIdentity`、真实 `OpenApiRolloutExecution`、签名进度校验 `SignedOpenApiEvidence`、`AdaptiveStageImprovementStrategy`、`OpenApiCandidateIsolation`、`ChannelFeedbackNotifications` 与阶段消息读取适配器。
- Stage improvement 是一次真实 Bot `send_and_wait` 调用，仅将其 JSON 结果解析为 typed `AdjustmentProposal`；动作、rerun、patch、请求反馈字段任一不满足合同即拒绝，不把自由文本穿孔提升为权限操作。
- 通知通过部署列现有 `NotifyMessagesProvider` 投递；未配置时保持原 `UnavailableMultiRolloutNotifications`。轻量公共测试环境或缺省工作行中未装端口仍返回原 fail-closed 适配器，因此没有把“发现端口缺省”伪装成“能力可用”。
- pre/线上没有环境专属代码分支，行为必须一致：两者都依赖同一 composition root。差异只允许出在环境 overlay 提供的 `OpenApiBotDeliveryPort` base URL/key、数据库/租户 scope 与通知通道配置。pre 和生产都必须部署本次代码并完成同一组真实集成验证。
- 新增 Hosted DI 测试验证 ONLINE Profile 在三个真实工作行端口绑定后，`create_product_collet` 不再命中 “product execution and evidence capabilities are not configured”，且真实写入 Collet/Rollout/Stage/Event；同时覆盖 identity、签名证据和 Agent typed proposal 合同。

实际验证（`apps/backend/`）：

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest -q \
  tests/community/core/task/context_collab/product_profile_service \
  tests/community/repository/task/context_collab/product_relational \
  tests/community/adapters/http/task/test_context_collab_products.py
```

结果：**295 passed，19 warnings**。

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest -q tests/community/architecture
```

结果：**470 passed，44 warnings**。

Ruff format/check 与 `git diff --check` 通过，新增/修改 source 均低于 1000 行。这些依旧是 SQLite、DI 替身和架构门禁证据；本段尚未目标库执行真实 OpenAPI Bot、通知通道或 MySQL/OceanBase/生产部署验证。

**仍未改变的边界**：本变更解决 Collet 创建前的 runtime capability admission；五表 adapter 对 `save`、late delivery、intent claim/finish 等执行修改路径仍 fail closed。因此完整 worker 派发、签名进度落库、交互后继 rollout 和 MultiRollout 控制流还没有在五表上交付，不能用本段冒充完整 runtime 上线。

## Schema correction (2026-11-28)

- `ContextCollabColletModel` now matches the deployed `ac_context_collab_collet` schema exactly. The model and fresh-install DDL use one non-null JSON `context_spec` column and remove the never-deployed physical `scope`, `collet_metadata`, `resources`, `creation_facts` and `root_task_ref` columns.
- L4 persistence encodes and decodes those semantic fields through the typed `StoredColletContextSpec` codec. New product Collets write an empty version-2 envelope; Taskless L4 rows and product selection rows mutate only that envelope. No fake ORM properties or hidden compatibility columns are introduced.

- Fresh-install SQL now mirrors the deployed table: `2026_11_11_context_collab.sql` recreates `context_spec`; the Task migration no longer adds `root_task_ref`; and obsolete split-column migrations are removed. The five-table migration still adds only `content`/`status`/`product_profile_id`/`current_rollout_id` and the documented rollout IDs/indexes.

验证（`apps/backend/`）：

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest -q \
  tests/community/repository/task/context_collab
```

结果：**361 passed，19 warnings**。

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest -q \
  tests/community/core/task/context_collab
```

结果：**1152 passed，19 warnings**。

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest -q tests/community/architecture
```

结果：**470 passed，44 warnings**。变更文件 `ruff format`/局部 `ruff check` 与 `git diff --check` 通过，新增/修改 source 均低于 1000 行。该验证仍是 SQLite、DI 与架构门禁证据，未执行目标 MySQL/OceanBase DDL 或生产部署。

## 后续调整：五表单 Bot 同步派发与进度接续（2026-11-29）

- ONLINE Profile 创建 Collet 后不再只提交五表初始化数据。`ProductProfileService` 会通过同一个 L5 `RolloutEngine.advance()` 链路选择第一个 ready stage，先持久化候选分配和任务输入，再调用部署中已有的 `OpenApiBotDeliveryPort.send_message()`，即 BaaS `POST /openapi/v1/messages`。
- OpenAPI 消息/回放 identity 不新增 DDL 或 Stage 控制列，由不可变业务主键生成：`message_id/run_id/product_stage_attempt = stage-execution:<stage_rollout_id>`。Bot 为 stage assignee，owner 为 Collet 创建 PrincipalRef，metadata 的 `sender_options.from`、lifecycle 分别使用该 owner 和 BaaS `online`；真实返回的 session_id 落库后置为 `RUNNING` 并记录 dispatch audit event。
- 五表运行保存路径复用既有 Collet `context_version` 做行锁/CAS，只写 stage/rollout/Collet 的业务字段和聚合状态，不保存 lease、dispatch_state、outbox、attempt 或候选 slot。已分配但无 session 的 CREATE 视为 unknown-delivery，当前不盲目重发。
- 签名进度报告现在可用五表保存验收、产物、错误和状态，并以确定性 `product-receipt-v1:<hash>` event 重放 request 结果；重复 report 返回原 accepted/revision，不重复调用 provider。可信的 `ACCEPTANCE_SUCCEED` 会尝试派发下一个 ready stage；下一阶段独立失败不影响已提交进度，响应 `advanced_after_progress=false` 并记录 warning。
- 该实现仍是同步通道，不是完整 MultiRollout 恢复协议。未交付 durable outbox/worker 与 lease 恢复、外部 unknown-delivery reconcile、取消闭环、human interactive 反馈后的 RE_DO/OPTIMIZE 后继 rollout、预算/超时策略控制和通知闭环。

验证（`apps/backend/`）：

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest -q \
  tests/community/repository/task/context_collab/product_relational
```

结果：**82 passed，18 warnings**。

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest -q \
  tests/community/core/task/context_collab/product_profile_service
```

结果：**181 passed，19 warnings**。

上述仍是 SQLite/DI 单测证据；未执行目标 MySQL/OceanBase 迁移、生产部署或真实 BaaS OpenAPI 连通性验证。

后续补充回归（`apps/backend/`）：

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest -q   tests/community/repository/task/context_collab
DEPLOY_PROFILE=test uv run --no-sync pytest -q   tests/community/core/task/context_collab
DEPLOY_PROFILE=test uv run --no-sync pytest -q   tests/community/adapters/http/task
DEPLOY_PROFILE=test uv run --no-sync pytest -q tests/community/architecture
```

结果分别为：**370 passed，18 warnings**、**1152 passed，19 warnings**、
**552 passed，19 warnings**、**470 passed，44 warnings**。变更源/测试的
`ruff format`、`ruff check --select F` 和仓库级 `git diff --check` 也通过；
未执行 Backend full CI/coverage gate，也未执行目标数据库或真实 BaaS 集成。

## 后续调整：五表 Durable Intent 与 MultiRollout 恢复通道（2026-11-29）

- 在不新增表、控制列或物理外键的前提下，把 `ac_context_collab_event` 扩展为产品
  runtime intent ledger：`product_runtime.intent` 保存持久意图，
  `product_runtime.intent.claim` / `product_runtime.intent.finish` 通过
  `parent_event` 表示 lease 和终态/重试。lease、retry、eligible 时间只存 Event
  payload，五表 DDL 保持不变。
- `RolloutIntentWorker.run_once()` 负责读取、claim 和 finish 这些 Event intent。
  unknown delivery 不再停留为不可恢复状态：延迟 reconcile 对仍为 CREATE 且无
  session 的 stage，以同一个 `stage-execution:<stage_rollout_id>` provider 幂等键
  重试；已有 session 或状态已经变化则 superseded。stale advance 由 Collet CAS
  revision 判定，避免陈旧推进。
- Cancel 闭环：worker 发送 provider cancel request 后，必须观察真实 terminal 状态
  才能确认。确认时落 stage/rollout/Collet `RUN_FAILED`、`error_msg=run cancelled` 和
  `product_runtime.stage.cancel_confirmed`；未 terminal 则保持 requested 并按 Event
  retry_at 重试，不把 cancel request 当成取消成功。
- Cancel 的 requested→confirmed 重试不会因记录 request 结果造成的聚合 revision
  增长而被误判 stale：worker 仍以同一 stage、attempt 和 route 幂等匹配取消意图；
  stage 进入终态或 delivery/route 已变更时继续 fail closed。
- Human feedback 接入 governed `AdaptiveProductFeedbackInteraction`。RE_DO/OPTIMIZE
  在同一事务创建 successor rollout：`ordinal=previous+1`、保留 `predecessor_id`、
  Collet 指向新 rollout；全部 Stage fresh CREATE，随后自动派发第一个 ready stage。
  Profile MultiRollout `max_rollouts` 作为 successor 数量硬边界。
- 公共服务仍不自动启动后台 worker；宿主需显式调度 `run_once()`。这是五表产品
  intent ledger，不是通用 operation receipt/outbox 队列。

本轮新增/更新测试（`apps/backend/`）：

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest \
  tests/community/repository/task/context_collab/product_relational -q
```

结果：**88 passed，18 warnings**。

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest \
  tests/community/repository/task/context_collab -q
```

结果：**376 passed，18 warnings**。

以上验证覆盖 SQLite 真实事务、claim/lease 防重、finish 终态、延迟 reconcile、
确定性 unknown-delivery retry、真实 terminal observation 取消闭环、human successor
和 stale advance supersession。其余 ContextCollab core、HTTP、Architecture 和 full
CI 完成后须补充最终结果。

截至本节，尚未连接目标 MySQL/OceanBase 或真实 BaaS 预发/生产环境；因此本节不声称
已通过目标库 DDL/行锁/迁移验证或真实 provider 连通性验证。

## 交付收口（2026-11-29）

- 五表 Durable Product Rollout 恢复通道已完成：Event intent ledger、显式 worker
  claim/lease、崩溃后 unknown-delivery reconcile、真实 terminal observation 取消
  闭环、human RE_DO/OPTIMIZE successor rollout，以及确定性 OpenAPI execution key。
- 本次交付保留的已知后继项：完整预算/策略/通知控制状态、目标 MySQL/OceanBase
  DDL/行锁/迁移与历史迁移部署仍未执行，不在本节折算为已验证。
- `coverage_baseline.txt` 显式登记 64 个当前分支新增/扩展 Todo、BotTeam、Product
  profile/interaction 路由的 endpoint-runner 覆盖缺口；它们不伪装成已覆盖。

收口验证（`apps/backend/`）：

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest \
  tests/community/repository/task/context_collab/product_relational -q
```

结果：**88 passed，18 warnings**。

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest \
  tests/community/repository/task/context_collab -q
```

结果：**376 passed，18 warnings**。

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest \
  tests/community/core/task/context_collab/multi_rollout -q
```

结果：**133 passed，19 warnings**。

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest \
  tests/community/core/task/context_collab -q
```

结果：**1152 passed，19 warnings**。

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest \
  tests/community/adapters/http/openapi_v1/test_principal_seam.py \
  tests/community/adapters/http/openapi_v1/test_explicit_user_id.py \
  tests/community/adapters/http/openapi_v1/test_schema_docs.py \
  tests/community/core/bot_knowledge/test_stage_selection.py \
  tests/community/framework/test_coverage_gate.py::test_endpoint_coverage_against_baseline -q
```

结果：**86 passed，19 warnings**。

按用户 2026-11-29 确认，真实 BaaS 生产连通性验证和完整 Backend CI/coverage gate
不作为本次交付门槛；因此本文只记录聚焦验证，不声称 full CI 已通过。此前尝试
pre/prod BaaS Open API 时 ACE 均拒绝未登录请求，该通道仍需有效登录身份后才能验证。

## 2026-11-29 增量：Profile 创建同名幂等

- `create_product_profile` 现在在配置编译之前优先按
  `avernet_tenant + env + name` 查找 Profile。找到时直接返回既有
  `ProductProfile`，不新增行、不改 `description/status/config`，也不因其
  `stages` 与持久化配置不同而报错；因此重复调用可重试。
- `SqlProductBusinessRepository.create_profile` 保留事务内锁定的按名查找，
  作为预检和持久化之间出现并发创建时的第二道防线；获胜事务插入，另一事务
  在锁定 lookup 后返回已提交的同一 Profile。历史若已存在绕过应用写入的同名
  多行，则确定性返回最小 ID。
- `ProductProfileRepository` 增加 `get_profile_by_name` 读接口，业务仓储和
  legacy runtime 仓储均实现；`update_product_profile` 拒绝把 Profile 改名为
  同 scope 下已存在的其他名称，防止绕过 create 幂等规则。
- 不修改表结构：`idx_cc_profile_scope_name` 仍为非唯一普通索引，唯一性由
  上述锁定 lookup 和应用写入边界维护，因此已有部署无需新增 DDL 或索引。

增量验证（`apps/backend/`）：

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest \
  tests/community/core/task/context_collab/product_profile_service \
  tests/community/repository/task/context_collab/product_relational \
  tests/community/core/task/context_collab/multi_rollout/test_default_profile.py \
  -q
```

结果：**289 passed，19 warnings**。

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest tests/community/architecture -q
```

结果：**471 passed，44 warnings**。

## 2026-11-29 增量：事件上报使用普通用户认证并移除旧入口

按用户要求，本轮将产品进度 HTTP 上报收敛为唯一入口
`POST /api/v1/collaboration/task/context_collab/events`：

- handler 和 `ProgressReport` 移至 `context_collab/events.py`，删除
  `product_progress.py` 及其路由挂载。旧 `/api/v1/collaboration/task/product-progress`
  返回 404，OpenAPI 不再公布该路由或 events 的 Bot-only security 扩展。
- 上报沿用其他内部 context-collaboration 接口的 `get_current_user`，不再依赖
  `require_commission_bot`、`X-Avernet-Principal` 或 Bot 签名验证器配置。
  使用已认证 `staffId` 记录 human actor；保留普通登录、产品 Owner 权限与共享
  middleware 的租户隔离，不把 body/query/header 声明提升为 actor/tenant。
- G1 明确拒绝非 Owner 的 human 报告；L5 接受 Owner 的 `RUN_FAILED`。
  已安装的 `OpenApiProgressEvidence` 同时校验 Owner 验收事实与既有可信 Bot
  库调用。HTTP 不冒充执行 Bot。attempt、aggregate CAS revision、幂等、实际
  完成观察、验收条件精确覆盖、成功产物证据和失败事务回滚规则不变。
- 原 Bot 审计/receipt 不改写为 human；身份迁移不承诺跨 actor 重放。旧 commission
  A2A 的 v1 Bot 认证不受影响，无 DDL 或数据迁移。
- 影响面为该 HTTP 消费者、独立 progress Service API 的授权语义、共享 runtime
  evidence 装配及对应测试；客户端需迁移路径并携带普通用户登录态。未探测或修改
  仓库外消费者。同步更新[HTTP 合同](../../src/agentclaw/community/adapters/http/task/context_collab/README.md#product-event-reporting-and-task-advancement)、
  [产品运行合同](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/README.md#runtime-and-authority)、
  [存储边界](../../src/agentclaw/community/core/task/context_collab/l6_products/persistence/RELATIONAL-STORAGE.md)
  和 [MultiRollout 进度合同](../../src/agentclaw/community/core/task/context_collab/l5_methods/MULTI-ROLLOUT.md#scheduling-progress-and-recovery)。

### 实际验证

命令均在 `apps/backend/` 执行：

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest -q \
  tests/community/core/task/context_collab \
  tests/community/repository/task/context_collab \
  tests/community/adapters/http/task --tb=short
```

结果：**2159 passed，19 warnings**。包含真实 DI/SQLite 的 Owner 无 Bot 签名上报、
事件/状态/receipt 原子提交、同 Owner 重放、非 Owner/缺登录拒绝、租户隔离、
成功推进、失败等待反馈以及旧路径 404。

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest -q \
  tests/community/architecture \
  tests/community/framework/test_coverage_gate.py \
  tests/community/adapters/http/openapi_v1/test_explicit_user_id.py \
  tests/community/adapters/http/openapi_v1/test_schema_docs.py \
  tests/community/core/bot_config_surface/test_no_handler_only_checks.py --tb=short
```

结果：**531 passed，45 warnings**；覆盖架构与 HTTP 快速门禁。

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest -q \
  tests/community/endpoints/test_endpoint_runner.py \
  -k 'context_collab/events' --tb=short
```

结果：**4 passed，2245 deselected，19 warnings**；通过真实 app 路由与服务/SQL
验证成功、错误 attempt、缺登录和非 Owner。

补充重跑 `test_progress_http.py` 与 `test_event_ingress.py`：**28 passed**，
确认新增的异常后 actor scope 恢复、已提交 receipt 的非 Owner 重放拒绝断言。
变更 Python 的 Ruff format/check、每文件小于 1000 行、Markdown 相对链接目标及
`git diff --check` 均通过。

初次聚焦运行曾有新增测试漏导入 `ActorContext`；首次 HTTP 门禁加载还发现旧 alias
测试引用了已删除的 `signed_headers`。均已修正，并将重复端点用例收敛到唯一
`test_context_collab_event_endpoints.py` 后重跑通过；这些失败不代表当前残留问题。

本轮未执行完整 Backend CI/coverage、真实 SSO/BaaS/部署验证，也未 commit/push。
单元/路由测试不证明线上已更新，仓库外旧调用方的迁移仍需对应部署协调。

## 2026-11-29 follow-up: dedicated Todo replanning Bot

Implemented in the working tree; not committed, pushed, merged or deployed.
The owning reusable contract is [human-feedback replanning](../../src/agentclaw/community/core/task/context_collab/l5_methods/REPLANNING.md),
linked from the [L5 boundary](../../src/agentclaw/community/core/task/context_collab/l5_methods/README.md#human-feedback-replanning)
and [Product service guide](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/README.md#human-feedback-replanning).

### Verified behavior

- `stage-improvement-agent@1` reads `task_config` by normalized environment and
  `config_name=to_do_task_re_plan_bot`, requires `config_type=single_string`,
  decodes the configured Bot runtime identity, and resolves its owner. It never
  selects the failed Stage's execution candidate as a fallback. Configuration
  reads happen for each proposal, outside the async event loop/SQL transaction.
  Missing, malformed or incorrectly typed config and unavailable/ambiguous Bots
  fail closed. No deployment Bot identity or real configuration row is added.
- The request is readable task/history text, not a serialized JSON request. It
  includes the actual current rollout content, every Stage's execution/status,
  inputs, evidence/acceptance/error, current human feedback and failure details.
- Strict `todo-replan@1` output validation covers overall and every Stage's
  `needs_adjustment` and executable `adjustment`. Unknown/missing/duplicate Stage
  names, inconsistent flags, non-boolean flags, empty changes and unauthorized
  extra fields are rejected before receipt/successor persistence. Failed planning
  runs cannot publish even an otherwise valid decision.
- `ACCEPTANCE_FAILED` and `RUN_FAILED` force actual adjustment, including every
  failed Stage. For the current five-table path, authenticated feedback on
  `ACCEPTANCE_SUCCEED` calls the planner and honors either `OPTIMIZE` or
  `DO_NOTHING`. Active comments and explicit human shutdown preserve their
  separate behavior; legacy terminal MultiRollout controllers are not reopened.
- Overall rationale/plan and named Stage instructions survive adaptation into the
  successor context. A no-change successful task creates no successor. Existing
  five-table successors still restart the workflow with fresh Stage rows; a
  per-Stage no-change flag is not a runtime evidence-reuse guarantee. Existing
  UUID replay still avoids another planner call or dispatch. No public HTTP
  signature, status enum, graph contract or DDL is changed.

### Verification performed

Commands run from `apps/backend/` on the working tree:

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest \
  tests/community/core/task/context_collab/test_stage_replanning.py \
  tests/community/repository/task/context_collab/product_relational/test_hosted_runtime_di.py \
  tests/community/repository/task/context_collab/product_relational/test_event_ingress.py \
  -q --tb=short --disable-warnings
```

Result: **97 passed**, 19 warnings. Uses real isolated SQLite/DI and recording
external Bot doubles; includes failed Stage rollout ID `15`, distinct planner
and worker owners, success/no-op, required fixes, malformed configuration/output,
receipt replay and invalid-output rollback/retry.

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest -n 4 --dist loadfile \
  tests/community/architecture \
  tests/community/core/task/context_collab \
  tests/community/repository/task/context_collab \
  tests/community/core/task/todos \
  tests/community/adapters/http/task/test_context_collab_products.py \
  -q --tb=short --disable-warnings
```

Result: **2528 passed, 2 failed**, 120 warnings. All architecture, affected
ContextCollab/runtime/HTTP tests pass. The two failures are the existing
`test_consumer_contract.py` Todo tests whose `FakeTodoRepository` lacks
`get_source_binding`; they occur before the changed replanning path.

The additional HTTP fast checks (targeted tests plus `test_coverage_gate.py`,
`test_explicit_user_id.py`, `test_schema_docs.py`, and
`test_no_handler_only_checks.py`) produced **127 passed, 1 failed**. The failing
coverage gate reports missing happy/error cases for the existing
`context_collab/collets/{collet_id}/rollouts` and
`context_collab/rollouts/{rollout_id}/interactive` routes.

Both Todo failures and that coverage-gate failure were reproduced against an
isolated unmodified archive of HEAD
`6ea4c30ee2e634b6024dfa1d3570ce6fdb005b4c`: **16 passed, 3 failed** when running
`test_consumer_contract.py` plus `test_coverage_gate.py`. No gates or baseline
entries were weakened, and unrelated mocks/routes were not changed.

The first expanded run exposed the new required config binding in the existing
HTTP ingress fixture and an incorrect new test assumption about partial runtime
reuse. These were corrected by sharing the real config fixture, migrating the
recording Bot response to the new schema, and asserting the existing full-restart
contract; the final expanded run above has no change-related failure.

Ruff check/format, changed Python file line counts (<1000), newly added Markdown
link targets and `git diff --check` pass. The L5 README still has eight unrelated
pre-existing broken historical test links; they were not rewritten in this task.

### Remaining gaps

No live BaaS/planning Bot, deployed `task_config` row, target database migration,
enterprise host/deployment, or full Backend CI/coverage execution was verified.
An operator must provision the dedicated planning Bot and environment-specific
configuration before invoking the new replanning path. The known baseline tests
and endpoint coverage gaps above remain outstanding.

## 2026-11-29 follow-up: four-way overall and Stage decisions

This supersedes the boolean-only output and forced instruction-edit descriptions
in the dedicated-replanning follow-up above. The owning
[replanning contract](../../src/agentclaw/community/core/task/context_collab/l5_methods/REPLANNING.md)
now defines explicit `action` at both levels: `DO_NOTHING`, `OPTIMIZE`, `RE_DO`,
`SHUTDOWN`, with an overall rationale/plan and a complete list of Stage decisions.
The dedicated Bot configuration and readable request remain unchanged.

### Implementation outcome

- Strict parsing validates the closed actions, complete unique Stage coverage,
  text bounds and overall consistency. Overall priority is SHUTDOWN > OPTIMIZE >
  RE_DO > DO_NOTHING. Failure requires a non-no-op overall action and non-no-op
  intent for every failed Stage; successful tasks may choose any valid action.
- Immutable `StageAdjustment` values survive proposal validation and the
  five-table interaction adapter. Only optimized Stages produce instruction
  patches; mixed optimize/redo preserves both rerun targets. A pure redo carries
  no new instruction. Structured Stage decisions persist in the receipt and
  successor content; readable messages retain overall and Stage explanations.
- The frozen graph cannot skip a node. Any Stage shutdown requires explicit
  overall shutdown; lower-priority suggestions are retained as intent, not
  executed. Shutdown creates no successor. Full-workflow successor restart
  remains unchanged; no selective evidence/session reuse is claimed.
- Exercising shutdown exposed the existing five-table adapter's unconditional
  `stopped=False` reconstruction. A deterministic `product_runtime.stopped` Event
  now commits atomically with the receipt and cancellation intents. Scoped reads
  reconstruct the stopped flag; engine advance and hosted replanning cannot
  resume the Todo after service reconstruction. Previously committed UUIDs still
  replay. No new table, column, public HTTP field or lifecycle enum was added.
- Generic legacy no-op/redundant-stop audit behavior remains compatible; attempted
  RE_DO/OPTIMIZE after stopping is rejected. Existing strategy implementations
  without per-Stage metadata retain their prior contract. Legacy controller
  decisions retain the new typed Stage intent through real SQL snapshot reloads.
- The storage contract documents that pre-change shutdown receipts are not
  automatically backfilled. Remote provider cancellation still requires actual
  terminal observation; a committed stop is not evidence of a killed Bot run.

Owning knowledge updated: the replanning contract, L5 navigation/MultiRollout
contract, ProductProfileService guide and
[relational storage boundary](../../src/agentclaw/community/core/task/context_collab/l6_products/persistence/RELATIONAL-STORAGE.md).

### Verification performed

Final focused run from `apps/backend/`:

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest \
  tests/community/core/task/context_collab/test_stage_replanning.py \
  tests/community/core/task/context_collab/product_profile_service/test_interactive_idempotency.py \
  tests/community/core/task/context_collab/multi_rollout/test_adaptive.py \
  tests/community/repository/task/context_collab/product_relational/test_hosted_runtime_di.py \
  tests/community/repository/task/context_collab/product_relational/test_event_ingress.py \
  -q --tb=short --disable-warnings
```

Result: **204 passed**, 19 warnings. Includes all 16 two-Stage action combinations,
three legal failure actions for both failure statuses, success/no-op, invalid
outputs, mixed optimize/redo projection, receipt replay, fresh-service stop
reconstruction, real SQLite stop-write failure/transaction rollback/retry, and
legacy controller decision/plan round trips. External Bots remain recording
Protocol doubles.

The expanded architecture/ContextCollab/repository/Todo/Product HTTP command
recorded above was rerun against the completed source changes: **2593 passed,
2 failed**, 120 warnings. This run preceded three additional legacy decision
round-trip test cases, which all pass in the final focused run. The only expanded
failures remain the two baseline `FakeTodoRepository.get_source_binding` cases
already reproduced on unmodified HEAD above. No gates or unrelated mocks were
weakened. An earlier expanded run exposed an overbroad stop guard that rejected
legacy redundant-stop auditing; the guard was narrowed to preserve that contract
while preventing execution restart, and its regression now passes.

Ruff check/format, modified/new Python line counts (all <=1000), added Markdown
link targets and `git diff --check` pass. No commit, push, live Bot invocation,
deployment configuration write, target database migration or full Backend
CI/coverage run was performed. Live/enterprise integration and the earlier
baseline endpoint-coverage gaps remain unverified/outstanding as described above.

## 2026-11-29 follow-up: shutdown only on an explicit current-user request

This supersedes the preceding unconditional allowance for a planning Bot to
choose `SHUTDOWN` on failed or successful tasks. The four-way `todo-replan@1`
schema remains unchanged, but **overall and every Stage shutdown now require an
explicit stop request in the current authenticated user's feedback**. Failure,
impossibility/risk judgments, historical feedback, task content and Bot-generated
rationales never grant that consent.

### Implementation outcome

- A shared, fail-closed stop-command recognizer drives direct interaction,
  readable-prompt authorization and output validation. It retains the original
  stop vocabulary and accepts bounded, standalone Chinese/English imperatives
  such as `请停止这个任务` and `please stop this task`. Negations, questions,
  quotations, historical references, conditional requests and other ambiguous
  free-form feedback are not stop authorization; the owning contract documents
  this recognition limit and the option to submit a separate explicit command.
- The prompt states the actual authorization for this request. Without stop
  authorization, failed Stages must choose `OPTIMIZE` or `RE_DO`; successful tasks
  may also choose `DO_NOTHING`, but cannot be stopped at the planner's discretion.
- The parser now requires the original current feedback as a keyword argument
  and rejects unauthorized overall or per-Stage `SHUTDOWN`, including mixed
  decisions. The hosted interaction adapter repeats the guard for substituted
  strategy implementations that bypass JSON parsing. Invalid decisions are
  errors, not silent no-ops or accepted receipts.
- Explicit user stop retains the direct path and bypasses the planning Bot. It
  does not fabricate per-Stage planning metadata. Stop Event/receipt atomicity,
  reconstruction, replay and cancellation intent semantics remain unchanged.
  No schema/HTTP/DDL changes or new configuration are introduced by this follow-up.
- Updated the owning [replanning contract](../../src/agentclaw/community/core/task/context_collab/l5_methods/REPLANNING.md),
  L5 navigation/MultiRollout guide and ProductProfileService documentation. The
  latter also removes stale descriptions of calling the failed worker Bot and
  treating successfully accepted task feedback as an active-task comment.

### Verification performed

Final focused run from `apps/backend/`:

```bash
DEPLOY_PROFILE=test uv run --no-sync pytest \
  tests/community/core/task/context_collab/test_stage_replanning.py \
  tests/community/core/task/context_collab/test_feedback_shutdown.py \
  tests/community/core/task/context_collab/product_profile_service/test_interactive_idempotency.py \
  tests/community/core/task/context_collab/multi_rollout/test_adaptive.py \
  tests/community/repository/task/context_collab/product_relational/test_hosted_runtime_di.py \
  tests/community/repository/task/context_collab/product_relational/test_event_ingress.py \
  -q --tb=short --disable-warnings
```

Result: **296 passed**, 19 warnings. Covers explicit stop recognition and negative
cases; authorized/unauthorized prompt rules; overall, Stage-only and mixed
unsolicited shutdown; custom-strategy bypass rejection; failure/success behavior;
direct-stop planner bypass; and the existing action/config/storage/legacy suites.
Real SQLite/DI tests reject unsolicited shutdown for both failure statuses and
success, leaving the revision, stop flag and receipt unchanged, and accept a valid
plan retried with the same UUID. Explicit-stop transaction failure/rollback/retry
and fresh-service stopped-state reconstruction still pass.

The expanded architecture/ContextCollab/repository/Todo/Product HTTP command
recorded above was rerun on the final source/tests: **2688 passed, 2 failed**,
120 warnings. Both failures remain the previously baseline-confirmed Todo
`test_consumer_contract.py` cases where `FakeTodoRepository` lacks
`get_source_binding`. There are no new failures in the affected suites; no gate
or unrelated mock was weakened.

Ruff check/format for all 19 changed/new Python files, <=1000-line source checks,
added/updated Markdown link targets and `git diff --check` pass.

### Remaining gaps

Changes remain uncommitted on `todo-product-protocol-separation-1125-jj`. No live
Bot, deployment configuration write, target database operation, commit, push, PR,
full Backend CI/coverage or enterprise integration was performed. The previously
recorded baseline Todo failures and endpoint-coverage gaps remain outstanding;
no deployment or production behavior is inferred from local tests.

## 2026-11-29 — Beijing Event audit clock and action-specific worker sessions

This increment supersedes earlier **fresh worker session for every successor**
wording for five-table `OPTIMIZE` only. Fresh Stage IDs, new execution/message
keys, frozen DAG/acceptance, authorization, CAS, receipts and isolated legacy
MultiRollout behavior remain in force. The existing base commit is
`d113306c6107335869202407c91298c9535600ee`; this increment is not committed or
pushed.

### Implemented behavior

- The shared L4 Event model normalizes aware `gmt_create` / `gmt_modified`
  bindings to Beijing naive wall time and uses an explicit UTC+8 application
  clock for defaults/updates. All L4 and product Event aliases share the binding,
  including receipt/audit/progress/stop and intent claim/finish writers. Physical
  DATETIME types and server defaults are preserved; `occurred_at`, other tables
  and historical rows are not rewritten. Raw SQL bypassing the model must supply
  Beijing GMT explicitly.
- `todo-iteration@1` successor context records overall action, original Collet
  content, current feedback and typed per-Stage adjustments. Stored structured
  history is not sent as the worker message.
- `OPTIMIZE` inherits corresponding predecessor sessions at Stage creation,
  including waiting downstream Stages. Explicit per-Stage `RE_DO` still starts
  fresh; a never-executed Stage cannot inherit a nonexistent session. Continued
  messages contain readable current feedback and only that Stage's adjustment.
- Overall/per-Stage `RE_DO` sends readable original Collet content and latest
  feedback in a fresh session, without escaped historical iteration JSON.
- An inherited CREATE session is a validated pending target, not a delivered old
  run. Reconstruction validates lineage and original Bot ownership. Reservation
  persists the immutable text; unknown-delivery reconciliation uses the same
  target, new deterministic key and identical payload. Attachment writes the new
  run and dispatch audit. Candidate authorization, worker/runtime pinning,
  provider-session validation and receipt replay prevent silent retargeting or
  duplicate feedback sends.

Owning knowledge updated: [Event audit clock](../../src/agentclaw/community/core/task/context_collab/README.md#event-audit-clock),
[worker/session contracts](../../src/agentclaw/community/core/task/context_collab/l5_methods/REPLANNING.md#successor-execution-and-worker-messages),
[L5 input navigation](../../src/agentclaw/community/core/task/context_collab/l5_methods/README.md#stage-dispatch-input),
[product service](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/README.md)
and [storage/recovery](../../src/agentclaw/community/core/task/context_collab/l6_products/persistence/RELATIONAL-STORAGE.md).

### Verification

No CI script or remote pipeline was run, as requested. Local checks only:

```bash
cd apps/backend
DEPLOY_PROFILE=test uv run --no-sync pytest -q \
  tests/community/architecture/test_context_collab_l1_boundaries.py \
  tests/community/architecture/test_context_collab_l4_dependencies.py \
  tests/community/architecture/test_context_collab_l5_dependencies.py \
  tests/community/architecture/test_context_collab_compatibility_imports.py \
  tests/community/architecture/test_module_boundaries.py \
  tests/community/core/task/context_collab \
  tests/community/repository/task/context_collab
```

Result: **1899 passed**, 19 warnings. Includes real SQLite storage, public DI,
worker/session behavior, HTTP ingress, legacy controllers and applicable layer
boundaries. The final focused run passed **195 tests**, 18 warnings (overlaps with
the domain run; do not add the counts). It additionally verifies the final planning prompt,
wire-level `metadata.session_id`, identity/runtime mismatch rejection, fresh redo,
mixed per-Stage actions, unexecuted-stage fallback, repeated iterations, pending
reconstruction, timeout reconciliation, receipt replay and Beijing GMT defaults,
updates, L4 encoding and product intent children.

Ruff check/format pass for all 23 changed/new Python files; all are <=1000 lines.
The 11 added/updated local Markdown link targets and `git diff --check` pass. Logs are
local temporary evidence, not repository artifacts:
`/tmp/avernet-continuation-domains.log` and
`/tmp/avernet-continuation-final-focused.log`.

### Remaining boundaries

No target MySQL/OceanBase operation, live Bot/provider call, deployed configuration
write, migration, full Backend CI/coverage, commit, push or PR was performed for
this increment. Local recording Bot tests do not establish deployed continuation
behavior. Previously recorded unrelated Todo consumer-test gaps are unchanged;
those separate Todo adapter tests are not part of the command above.

## 2026-11-30 follow-up: provider-generated stage message IDs

The requested dispatch behavior supersedes this report's earlier use of
`stage-execution:<stage_id>` as the OpenAPI message/run key. Stage sends now omit
`message_id` and explicit session IDs, allowing BaaS to generate a fresh UUID and
session per actual send. The stage key remains allocation/report correlation
metadata, not provider idempotency. Actual returned run IDs are committed in the
existing dispatch audit and recovered with the session for observation/cancellation;
legacy audits without a run ID retain the original stage-derived identity. No DDL
migration is required. Unknown deliveries are not automatically resent because a
random-ID resend can start duplicate work. Compatible readers must accompany new
writers and remain available during rollback.

Current behavior and compatibility are owned by the [L5 dispatch contract](../../src/agentclaw/community/core/task/context_collab/l5_methods/README.md#stage-dispatch-input)
and [relational storage guide](../../src/agentclaw/community/core/task/context_collab/l6_products/persistence/RELATIONAL-STORAGE.md).

Verification used `DEPLOY_PROFILE=test .venv/bin/python -m pytest` from
`apps/backend/`: the complete context-collab core/repository suites passed
(**1646 passed**, four workers); architecture plus runtime-logging/Product Bot DI
checks passed (**504 passed**). After adding stricter dispatch-audit validation,
the relational suites and L1 delivery tests passed again (**154 passed**),
including missing/invalid audit rejection. Initial fixed-message-ID mock assumptions
were updated and the affected suites rerun successfully. Changed Python Ruff
checks, source line limits, added documentation links and `git diff --check` passed.
Full Backend CI/coverage, simulator/live-provider verification, host integration,
deployment and commit/push were not performed; existing failed sessions were not
modified or replayed.


## 2026-11-30 integration: remote replanning and provider-generated IDs

The current fix branch fast-forwarded from `e430f3e011` to `52cc95d08a`,
including seven commits from `origin/todo-product-protocol-separation-1125`.
Pre-existing uncommitted provider-ID changes were backed up and restored;
conflicts were integrated without creating another commit or pushing.

This supersedes the preceding follow-up's blanket fresh-session statement:
`message_id` is still omitted for **every** Stage send, but an authorized
`OPTIMIZE` explicitly supplies the validated predecessor `metadata.session_id`.
The dedicated planner remains selected by `to_do_task_re_plan_bot`; it never
falls back to the failed worker. Per-Stage `RE_DO` and stages without a prior
session remain fresh-session sends. New Stage identities, stopped-state
reconstruction and existing worker/owner/runtime checks are preserved.

Dispatch audits store each new actual provider run ID even for a reused session.
An inherited CREATE session is only a pending continuation and must not require
a dispatch audit before its first successful send. Reloaded delivered routes
restore their own actual run IDs, not the predecessor run or business Stage key.
Unknown delivery remains non-idempotent and is not automatically resent; an
explicit resend requires prior-delivery reconciliation. The owning
[replanning contract](../../src/agentclaw/community/core/task/context_collab/l5_methods/REPLANNING.md#successor-execution-and-worker-messages),
L5 dispatch guide and Product/storage guides document these combined semantics.

### Verification performed

From `apps/backend/`:

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest -q -n 4 --dist loadfile \
  --tb=short --disable-warnings \
  tests/community/core/task/context_collab \
  tests/community/repository/task/context_collab \
  tests/community/architecture \
  tests/community/di/test_product_bot_delivery.py
```

Result: **2425 passed**, 120 warnings. Continuation regressions assert that sends
omit `message_id`, preserve the authorized old session, use a fresh provider UUID,
and retain that run identity after repository/service reconstruction. Initial
integration runs exposed old deterministic-ID assertions and test import/
indentation errors; these were corrected before the final complete rerun.

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest -q --tb=short --disable-warnings \
  tests/community/adapters/http/task/test_context_collab_products.py \
  tests/community/adapters/http/task/test_context_collab_artifact_object_files.py \
  tests/community/endpoints/test_task_artifact_object_file_endpoints.py
```

Result: **80 passed**, 19 warnings. Ruff check/format, compile checks, <=1000-line
checks for all 16 locally changed/new Python files, added/edited local Markdown
links and `git diff --check` pass. No unmerged index entries remain.

The restored/integrated local edits remain uncommitted and unstaged; the original
backup stash is retained. No full Backend CI/coverage, live provider call, runtime
configuration change, deployment, push or PR was performed. These local recording
provider tests do not establish production execution/session state.

## 2026-11-30 follow-up: planner-evaluated feedback in every task status

This increment supersedes the earlier informational-only behavior for active-task
feedback. Both the hosted interaction adapter's fixed `DO_NOTHING` return and the
planning strategy's failure/success-only admission check are removed. New feedback
on the current non-stopped rollout now calls `task_config.to_do_task_re_plan_bot`
in `CREATE`, `RUNNING` and `RUN_FINISHED` as well as terminal acceptance/failure
states. The prompt distinguishes active tasks from accepted tasks rather than
claiming every nonfailed task has succeeded. Nonfailed tasks may keep, optimize
or redo according to the planner; existing mandatory failed-Stage decisions and
strict output validation remain in place.

Explicit user stop commands still take the direct shutdown path; a planning Bot
cannot authorize shutdown itself. Stopped/historical rollout checks, receipt
replay and aggregate CAS remain unchanged. In particular, old informational
`DO_NOTHING` receipts still replay; a new evaluation requires a new
`interactive_uuid`. No HTTP/configuration schema or SQL migration is needed, but
active feedback now requires the installed planner configuration and a real Bot
call. The separate legacy MultiRollout controller's admission limits are unchanged.

Current behavior is owned by the [L5 replanning contract](../../src/agentclaw/community/core/task/context_collab/l5_methods/REPLANNING.md),
[L5 feedback guide](../../src/agentclaw/community/core/task/context_collab/l5_methods/README.md#human-feedback-replanning)
and [Product feedback guide](../../src/agentclaw/community/core/task/context_collab/l6_products/product_profile_service/README.md#human-feedback-replanning).

### Verification performed

From `apps/backend/`:

```bash
DEPLOY_PROFILE=test .venv/bin/python -m pytest -q --tb=short --disable-warnings \
  tests/community/core/task/context_collab/test_stage_replanning.py \
  tests/community/core/task/context_collab/test_feedback_shutdown.py \
  tests/community/core/task/context_collab/product_profile_service/test_interactive_idempotency.py \
  tests/community/core/task/context_collab/multi_rollout/test_adaptive.py \
  tests/community/repository/task/context_collab/product_relational/test_hosted_runtime_di.py \
  tests/community/repository/task/context_collab/product_relational/test_replanning_sessions.py \
  tests/community/repository/task/context_collab/product_relational/test_event_ingress.py \
  tests/community/architecture/test_context_collab_l5_dependencies.py
```

Result: **337 passed**, 19 warnings. The updated unit matrix verifies dedicated
planner dispatch and `DO_NOTHING`/`OPTIMIZE`/`RE_DO` decisions in every nonfailed
status. Real SQLite/public-DI tests verify active-task no-op receipt replay and
successor dispatch from `CREATE`, `RUNNING` and `RUN_FINISHED`, including fresh
run IDs, authorized OPTIMIZE continuation, fresh RE_DO and durable cancellation
intents for prior deliveries. Unsolicited planner shutdown remains rejected with
no accepted receipt or successor. Ruff lint/format, syntax, <=1000-line source
limits, added/edited local link targets and `git diff --check` pass. A broader
modified-document link scan encountered the pre-existing missing
`tests/community/core/task/context_collab/test_l5_open_method_policies.py`
target in the L5 README; that unrelated link is unchanged by this increment.

No full CI/coverage, live Bot/provider call, runtime configuration write,
deployment, commit or push was performed for this increment. Cancellation intents
in recording-provider tests do not prove cancellation of a live provider run.

## 2026-11-30 follow-up: predecessor file download reminder

New Stage dispatch text now includes:
`注意：如果前序节点有文件产物，可以使用 context-collab-report skill 下载文件产物。`
The shared renderer covers ordinary and isolated MultiRollout dispatches; existing
Stage-ID reporting and completion/upload reminders are unchanged. Rendering does
not fetch files, activate the skill or rewrite previously frozen inputs. The
[L5 dispatch guide](../../src/agentclaw/community/core/task/context_collab/l5_methods/README.md#stage-dispatch-input)
owns the updated prompt behavior.

Verification from `apps/backend/`, with `DEPLOY_PROFILE=test .venv/bin/python -m
pytest -q --tb=short --disable-warnings`, passed **37 tests** (19 warnings) across
`test_stage_input.py`, relational `test_service_adapter.py` and
`test_replanning_sessions.py`, and MultiRollout `test_delivery.py`. Coverage
includes predecessor file metadata plus the download reminder in the next
Stage's actual message, identical stored/sent text, and frozen-input reuse.
Changed Python Ruff lint/format, <=1000-line file limits, the added local link
target and `git diff --check` pass. No full CI, live Bot/file-download operation,
deployment, commit or push was performed for this increment.
