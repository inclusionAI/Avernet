-- Additive: no legacy rows are changed or treated as authorized CI releases.
-- Dialect: OceanBase (MySQL mode); `GLOBAL` marks secondary indexes as global.
-- ORM: core/evolution_catalog/orm.py (the two must agree column for column; test-pinned).
CREATE TABLE IF NOT EXISTS `ac_evolution_release` (
  `release_key`    varchar(64) NOT NULL COMMENT '插件版本唯一键（env/tenant/kind/id/version 哈希）',
  `scope_key`      varchar(64) NOT NULL COMMENT '作用域查询键（env/tenant/kind 哈希）',
  `env`            varchar(16) NOT NULL COMMENT '环境标识: prod/pre/dev',
  `avernet_tenant` varchar(64) NOT NULL DEFAULT 'teamclaw' COMMENT '数据隔离租户',
  `created_at`     timestamp   NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '版本登记时间',
  `payload`        json        NOT NULL COMMENT '已校验的插件发布描述符 JSON',
  `gmt_create`     timestamp   NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `gmt_modified`   timestamp   NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '修改时间',
  PRIMARY KEY (`release_key`),
  KEY `idx_evolution_release_scope_key` (`scope_key`) GLOBAL
) DEFAULT CHARSET = utf8mb4
  COMMENT = 'Bot Evolution 插件版本目录表（不可变 CI 发布记录）';
