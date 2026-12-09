# 实施计划：Bot 双向好友

1. 在 edge store 的 SQLite/内存契约中覆盖单边、有效双边、错误反向边和 Human 单向；用真实 Connect 复现残余单边阻止重新申请。
2. 修改 `friend_queries.rs` 的公共查询和 `memory.rs` 的集合计算；沿用分页、候选分块、事务内去重。不改变 `is_authorized` 或撤销语义。
3. 调整依赖旧语义的准入与发现夹具，核对从拒绝到放行的转换。更新当前契约和 Gateway 公开快照，不改历史迁移。
4. 跑相关 Rust 测试、真实 MySQL 迁移链中的发现/事务用例和契约检查。记录实际结果与未验证范围。

## 本地验证（2026-12-09）

- 修改前：SQLite 与内存都把单边 Bot `C` 列为好友，Connect 对残余单边返回 `Approved` 而非 `Pending`。修改后，这三个回归用例全部通过。
- 受影响的 11 个 Rust crate：2,555 个测试通过，默认运行跳过 11 个；两个 HTTP crate：1,169 个通过。另跑好友、发现和升级相关 bootstrap 集成测试，31 个通过。工作区 `cargo check --locked --workspace --all-targets` 通过。
- 在隔离的 MySQL 9.7.2 上通过完整迁移链、发现页大小写/尾空格匹配和候选读取成本测试。SQLite 与 MySQL 均实测 0/1/100/101/257 个不同候选分别使用 0/1/1/2/3 次读取，第二批出错时不返回部分结果。
- 好友 OpenAPI 测试 3 个、Gateway 测试 25 个通过；BCS 公开契约 75 个操作校验通过，生成的 Gateway 快照逐字节相同。未访问生产库，未实测 OceanBase 或生产延迟。
