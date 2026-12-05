# Group A2A 第一期实施与验收计划（简化版）

以[当前 spec](spec.md)为准。交付管理、注册、协议入口，不交付 FSM 执行与新的可靠投递系统。

1. **存储和升级。** SQLite 053、MySQL 056 只增加默认 false 的 `bcs_groups.support_a2a`。历史 public normal 回填移至[独立上线 SQL](../../scripts/backfill_group_support_a2a.sql)，暂停群写入时按环境手工执行一次。分别验证 DDL 不改开关、脚本筛选及旧版自动回填记录兼容。测试 fresh、dev、已有 #4285 记录及已完成旧一期的数据库；保留历史 checksum、管理员已关闭的开关及无关数据，不创建、删除或修改已有 FSM 表。
2. **管理。** V1 与原生入口支持 `supportA2A`；创建默认 false，授权 PATCH 可显式设置；转私有同事务清位。测试无效 ID、DM、越权、缓存陈旧和独立关闭回执。
3. **公开入口。** 配置启用后读权威群快照；合法 Card 匿名返回，缺失或不合格 404，存储故障 503。以同一投影配置生成 Gateway 和 Fuse 的业务 Card，验证 `documentationUrl`、HTTP 接口及扩展声明。
4. **A2A 合同。** 六类操作遵循 A2A 1.0.1；必选 caller 和可选 includeProgress 的载体见[扩展协议资产](../../assets/group-a2a/)。缺少必填消息字段不得进入执行接缝，标准 extended Card 地址返回能力错误。无执行器时合法请求 503、不创建 Session 或 Task。
5. **目录同步。** 复用提交后 `group_changed(id)`、合并 ID 的内存队列与有界退避。测试开启/改名/关闭/转私有/删群、旧 Card 替换与类型冲突。没有发布账本、后台轮询或管理 CLI；遗失通知和历史群上线按[运行手册](../../docs/bcsfuse-catalog.md)补发。
6. **联合验收。** `group_publication_story.py` 使用真实 BCS、Gateway 和 Fuse 路由，核对源卡、TLS、错误和无副作用。二期只接执行器，Session/Task 的真实持久化门槛见 spec。
