# 最终提交验收执行清单

本清单描述应如何验收，不是一次执行通过的声明。当前基线为 `45c01f10bc`；新增测试和 spec 修改提交后必须重新固定最终 head。历史测试报告不能冒充该 head 的报告。

## 1. 固定输入和证据边界

- 仅在本任务专用 worktree 执行，保留其它 checkout 的 WIP。先 review/提交本轮改动，再固定 HEAD、目标 dev SHA、merge-base、工具链、数据库版本和配置。
- 最终验收应在干净工作树上执行。开发态回归可在 dirty 工作树运行，但要记录 `HEAD + diff`，不能标成“HEAD 已通过”。运行中不修改源码或复用其它提交的报告。
- 目标分支移动后先评估差异；涉及 BCS/共同装配/测试基础设施时重新集成、产生新的候选提交并重跑相关 gate。使用 merge-base 计算 PR 变更范围，不用直接 tree diff 把 dev 独有改动算进来。
- 清点可用磁盘、占用端口和本人测试进程。全量 Rust coverage/Singlebox 会显著增长磁盘，优先在 CI 运行聚合 gate；本机资源不足不靠删除当前活跃 target、其它会话产物或降低门槛解决。
- 使用仓库规定的 Rust 工具链，保持 cargo/rustc/rustdoc 一致；不要因本机旧 Homebrew 工具链失败而改代码或门槛。
- 证据记录精确 SHA、命令、退出码、报告路径、成功/失败/ignored/skip 数量。私密 URL/token 不写报告。

下列命令从仓库根执行，先设置变量；不自动提交、push、获取生产凭据或启动数据库：

```bash
REPO="$(git rev-parse --show-toplevel)"
HEAD_SHA="$(git rev-parse HEAD)"
TARGET_SHA="$(git rev-parse origin/dev)" # 执行前刷新并记录实际 PR 目标
BASE_SHA="$(git merge-base "$TARGET_SHA" "$HEAD_SHA")"
git status --porcelain
```

## 2. 快速回归：开发反馈，不替代全量验收

```bash
cargo test --manifest-path "$REPO/apps/bcs/Cargo.toml" --locked \
  -p bcs --test directed_friend_interop --test friend_edge_trace
cargo test --manifest-path "$REPO/apps/bcs/Cargo.toml" --locked \
  -p bcs-edge-permission -p bcs-edge-permission-store \
  -p bcs-app-directed-edge -p bcs-edge-log-context
```

核对测试实际执行数，不能把零匹配、ignored MySQL 或仅编译当通过。四个 interop 测试验证顺序的跨接口行为；它们不证明所有跨 writer 并发、生产 Principal 验证器、完整迁移链或网络服务启动。

## 3. 全量 unit、架构和接口契约

优先使用最终 PR head 的 Unit Tests / Architecture Checks CI。BCS 单元生产者和 verdict 是两步，生产者成功退出不一定表示全部测试通过。等价本地入口：

```bash
bash "$REPO/apps/bcs/scripts/ci_test.sh" --base "$BASE_SHA" --head "$HEAD_SHA" --coverage
python3 "$REPO/apps/bcs/scripts/cov_gate.py" --base-ref "$BASE_SHA" --bcs-dir "$REPO/apps/bcs"
bash "$REPO/apps/bcs/scripts/ci/arch-check.sh"
```

- Unit gate：测试通过率 100%，总体行覆盖 >87%；映射到报告的可执行变更行至少 51 行时，变更行覆盖 >85%。以候选提交的脚本和 CI 配置为准，不覆盖门槛、不用 retry 掩盖 flaky。
- 还需对应 OpenAPI/endpoint inventory、Service API conformance、日志/依赖边界和 agent 文档检查。PR 必需检查的成功不得只是“无变更跳过”或旧 head 结果。
- 既有架构失败要给同基线证据和新增差异；不添加白名单绕过，也不把“新增为零”写成“全量绿”。
- 当前默认 pre-push lint-only 不是本项的替代证据。

## 4. 真实 MySQL与完整迁移链

- 使用有明确清理所有权的独立空库，绝不指向开发共享库、预发或生产。通过安全环境变量配置 `BCS_TEST_MYSQL_URL`，不在文档写实际连接串。
- 新鲜库执行完整生产迁移链，再覆盖定向回滚、既有 default 不变、Provider/env、退役、并发和 SQL 方言。Connect 的原子写/删除和 strict-read 相关 MySQL 合同也要使用 CI 中登记的入口，不只跑单向 happy path。
- 每个要求空库的测试使用独立空库或按 fixture 的清理契约串行执行；不能让全链测试并发污染同一库。

已存在的 directed 专项入口：

```bash
cargo test --manifest-path "$REPO/apps/bcs/Cargo.toml" --locked \
  -p bcs-edge-permission-store --test directed_mysql -- --ignored
```

需要看到实际非零执行和迁移/断言结果。SQLite、mock、缺少变量后提前返回或 ignored 不算 MySQL 通过。MySQL 结果不等于其它生产数据库发行版已验证。

## 5. 统一 Singlebox 和 artifact verifier

使用与 `.github/workflows/singlebox-coverage.yml` 一致的正式入口，默认所有已登记模块。不要用单故事 PASS、`--module` 聚焦诊断或独立 `e2e_coverage.sh` 结果替代聚合验收。

```bash
OUT="$REPO/singlebox/.dependencies/coverage/pr4987-${HEAD_SHA}-$(date +%Y%m%d%H%M%S)"
mkdir -p "$OUT"
RUST_LOG=info SINGLEBOX_BASE_REF="$BASE_SHA" BCS_E2E_CHANGED_BASE_REF="$BASE_SHA" \
  bash "$REPO/singlebox/ci/singlebox_coverage.sh" --coverage-root "$OUT" \
  >"$OUT/runner.log" 2>&1
# runner 非零即本轮失败；仍执行 verifier 收集诊断，不能用后者成功覆盖前者失败。
python3 "$REPO/singlebox/ci/verify_singlebox_coverage_artifacts.py" \
  --reports-dir "$OUT/reports" >"$OUT/artifact-verification.log" 2>&1
```

执行器须分别保存两个退出码；CI 的 artifact 上传应在失败时也保留报告。

本基线真实门槛是：BCS 行覆盖至少 60%、方法至少 56%、HTTP/CLI 均 100%；E2E 范围内至少 20 个可执行变更行时，变更行覆盖严格高于 65%。不沿用过时说明中的较低数字；Backend/BaaS 等其它模块按 manifest/verifier 门槛执行。

本轮新增到 `directed_edges_story.py` 的 live 检查：

1. 单边时双方不是好友；第二个 PUT 后双方是好友，不需要另发 Connect。
2. 不生成审批历史；单向 revoke 后好友消失、反向仍有效。
3. Owner 从任一端删除 outgoing-only/incoming-only 授权，directed GET 验证两方向均无效；重复删除无变化。
4. Both 删除一起撤销；恢复关系后继续原有退役、鉴权和清理场景。

故事必须真实运行且清理通过；不得只增加 route 命中或断言 HTTP 200。签名 Principal 使用现有本地测试密钥配置，不绕过真实服务鉴权。

报告包含 summary.json/summary.md/dashboard.html、JUnit、BCS coverage、端点/CLI 覆盖以及 verifier 结果。核对 fixture：边 inactive、Bot 退役、Provider 禁用；不宣称物理删除生命周期历史。

## 6. 最后回读及失败处理

- CI 的 head SHA 必须等于最终推送 head；若使用 GitHub merge ref，记录 merge SHA 和两父提交，确认其中 PR parent 对应目标 head。
- 全量验收通过后再改生产代码，旧报告即不再代表最终版本。若失败，定位后用相同基线对照；没有反事实证据时不直接归因“既有问题”。修复后重新生成受影响报告，不能拼凑几次失败运行的覆盖率。
- 输出三项独立结论：代码/CI 验收、目标环境数据处置、部署/联调。只有第一项通过不能宣称生产就绪。
- 本轮未启动上述全量 gate 或部署；本轮实际执行结果记入 plan.md。
