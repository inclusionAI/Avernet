-- Unified manual/automatic Dima import: source snapshot columns + audit trail.
-- Both entries write the same rows; only trigger_type differs.

ALTER TABLE `ac_todo_source_binding`
    ADD COLUMN `source_owner_id` varchar(256) DEFAULT NULL
        COMMENT 'Dima processor identity snapshot；与导入人不混用',
    ADD COLUMN `source_owner_name` varchar(256) DEFAULT NULL
        COMMENT 'Dima processor display name snapshot',
    ADD COLUMN `source_status` varchar(64) DEFAULT NULL
        COMMENT 'Dima status label snapshot',
    ADD COLUMN `source_priority` varchar(32) DEFAULT NULL
        COMMENT 'Dima priority label snapshot',
    ADD COLUMN `source_created_at` varchar(128) DEFAULT NULL
        COMMENT 'Dima creation timestamp snapshot',
    ADD COLUMN `source_completed_at` varchar(128) DEFAULT NULL
        COMMENT 'Dima completion timestamp snapshot',
    ADD COLUMN `trigger_type` varchar(16) DEFAULT NULL
        COMMENT 'manual/auto：最近一次导入触发方式',
    ADD COLUMN `rule_id` varchar(64) DEFAULT NULL
        COMMENT '自动导入时命中的规则 ID',
    ADD INDEX `idx_todo_source_binding_trigger`
        (`avernet_tenant`, `env`, `trigger_type`, `gmt_modified`);

CREATE TABLE IF NOT EXISTS `ac_todo_import_audit` (
    `id` bigint(20) NOT NULL AUTO_INCREMENT COMMENT '内部主键',
    `audit_id` varchar(64) NOT NULL COMMENT '导入尝试稳定标识',
    `todo_id` varchar(64) DEFAULT NULL COMMENT '本次创建或刷新的待办 ID；失败可为空',
    `space_id` bigint(20) NOT NULL COMMENT '目标 TeamClaw 空间',
    `source_type` varchar(32) NOT NULL COMMENT '来源类型，例如 dima',
    `source_container_id` varchar(128) NOT NULL COMMENT 'Dima 空间或项目 ID',
    `source_item_id` varchar(128) NOT NULL COMMENT 'Dima 工作项 ID',
    `trigger_type` varchar(16) NOT NULL COMMENT 'manual/auto',
    `imported_by` varchar(256) NOT NULL COMMENT '实际触发人；自动任务记录规则所有者/系统身份',
    `source_owner_id` varchar(256) NOT NULL DEFAULT '' COMMENT '来源负责人身份快照',
    `source_owner_name` varchar(256) NOT NULL DEFAULT '' COMMENT '来源负责人名称快照',
    `todo_owner_id` varchar(256) NOT NULL DEFAULT '' COMMENT '映射后的平台待办负责人',
    `todo_owner_name` varchar(256) NOT NULL DEFAULT '' COMMENT '映射后的平台待办负责人名称',
    `source_status` varchar(64) DEFAULT NULL COMMENT '来源状态快照',
    `platform_status` varchar(32) DEFAULT NULL COMMENT '本次尝试后的平台状态',
    `priority` varchar(32) DEFAULT NULL COMMENT '来源优先级快照',
    `rule_id` varchar(64) DEFAULT NULL COMMENT '自动导入规则 ID',
    `trace_id` varchar(128) DEFAULT NULL COMMENT '调用链追踪 ID',
    `triggered_at` datetime(6) DEFAULT NULL COMMENT '触发上下文携带的时间',
    `outcome` varchar(16) NOT NULL COMMENT 'created/updated/unchanged/failed',
    `error_code` varchar(64) DEFAULT NULL COMMENT '失败时的稳定错误码',
    `error_detail` text NOT NULL COMMENT '失败原因或空串',
    `env` varchar(20) NOT NULL COMMENT '环境分区',
    `avernet_tenant` varchar(64) NOT NULL DEFAULT 'teamclaw' COMMENT '租户分区',
    `gmt_create` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '导入尝试时间',
    PRIMARY KEY (`id`),
    UNIQUE KEY `uk_todo_import_audit_id` (`avernet_tenant`, `env`, `audit_id`),
    KEY `idx_todo_import_audit_identity`
        (`avernet_tenant`, `env`, `space_id`, `source_type`, `source_item_id`, `gmt_create`),
    KEY `idx_todo_import_audit_trigger`
        (`avernet_tenant`, `env`, `trigger_type`, `imported_by`, `gmt_create`),
    KEY `idx_todo_import_audit_trace`
        (`avernet_tenant`, `env`, `trace_id`, `gmt_create`),
    KEY `idx_todo_import_audit_todo`
        (`avernet_tenant`, `env`, `todo_id`, `gmt_create`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='待办统一导入审计表';
