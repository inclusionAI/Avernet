-- Append-only audit trail for the unified manual/automatic Dima import path.
-- Business fields live on ac_todo / ac_todo_source_binding; this table records
-- why each import ran, who triggered it, and the resulting action.

CREATE TABLE IF NOT EXISTS `ac_todo_import_audit` (
    `id`                  bigint(20)    NOT NULL AUTO_INCREMENT COMMENT '内部主键',
    `audit_id`            varchar(64)   NOT NULL                COMMENT '导入审计稳定标识',
    `todo_id`             varchar(64)   NOT NULL DEFAULT ''     COMMENT '关联待办；创建失败时为空',
    `space_id`            bigint(20)    NOT NULL                COMMENT '导入目标产品空间',
    `source_type`         varchar(32)   NOT NULL                COMMENT '来源类型，例如 dima',
    `source_container_id` varchar(128)  NOT NULL DEFAULT ''     COMMENT '来源容器标识',
    `source_item_id`      varchar(128)  NOT NULL                COMMENT '来源工作项稳定标识',
    `trigger_type`        varchar(16)   NOT NULL                COMMENT 'manual/auto',
    `imported_by`         varchar(256)  NOT NULL                COMMENT '实际触发人；自动任务为系统身份',
    `trigger_rule_id`     varchar(64)   DEFAULT NULL            COMMENT '自动导入规则标识',
    `action`              varchar(16)   NOT NULL                COMMENT 'created/updated/unchanged/failed',
    `detail`              text          NOT NULL                COMMENT '动作或失败原因摘要',
    `env`                 varchar(20)   NOT NULL                COMMENT '环境分区',
    `avernet_tenant`      varchar(64)   NOT NULL DEFAULT 'teamclaw' COMMENT '租户分区',
    `gmt_create`          timestamp     NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    PRIMARY KEY (`id`),
    UNIQUE KEY `uk_todo_import_audit_id` (`avernet_tenant`, `env`, `audit_id`),
    KEY `idx_todo_import_audit_source` (`avernet_tenant`, `env`, `source_type`, `source_item_id`, `gmt_create`, `id`),
    KEY `idx_todo_import_audit_trigger` (`avernet_tenant`, `env`, `trigger_type`, `imported_by`, `gmt_create`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='统一来源导入审计表';
