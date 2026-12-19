-- Isolated new control-plane store; no legacy binding or run is implicitly activated.
-- Dialect: OceanBase (MySQL mode). ORM: core/evolution_bindings/orm.py
-- (the two must agree column for column; test-pinned).
CREATE TABLE IF NOT EXISTS `ac_evolution_binding` (
  `scope_key`      varchar(64)  NOT NULL COMMENT 'Bot 作用域唯一键（env/tenant/entity_id/bot_id 哈希）',
  `etag`           varchar(32)  NOT NULL COMMENT '乐观锁版本号（uuid4 hex）',
  `updated_by`     varchar(256) NOT NULL COMMENT '最后修改人标识',
  `payload`        json         NOT NULL COMMENT 'Binding 草稿列表及已锁定的插件镜像信息 JSON',
  `gmt_create`     timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `gmt_modified`   timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '修改时间',
  PRIMARY KEY (`scope_key`)
) DEFAULT CHARSET = utf8mb4
  COMMENT = 'Bot Evolution 控制面 Binding 草稿配置表';
