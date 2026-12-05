-- Persist the business completion time, the platform sync time and the
-- triggering completion event together with the completed status. The status
-- history table is append-only so reopen/complete cycles remain auditable.

ALTER TABLE `ac_todo`
    ADD COLUMN `completed_at` datetime NULL COMMENT '业务完成时间（UTC）；未完成或已重开时为空' AFTER `product_collet_id`,
    ADD COLUMN `completion_synced_at` datetime NULL COMMENT '平台写完成事实的时间（UTC）' AFTER `completed_at`,
    ADD COLUMN `completion_source` varchar(32) NULL COMMENT '完成时间来源：product_event/platform_received/manual' AFTER `completion_synced_at`,
    ADD COLUMN `completion_event_id` varchar(256) NULL COMMENT '触发完成的幂等事件标识' AFTER `completion_source`;

CREATE TABLE IF NOT EXISTS `ac_todo_status_history` (
    `id` bigint(20) NOT NULL AUTO_INCREMENT COMMENT '内部主键',
    `history_id` varchar(128) NOT NULL COMMENT '幂等历史记录标识',
    `todo_id` varchar(64) NOT NULL COMMENT '所属待办标识',
    `from_status` varchar(32) DEFAULT NULL COMMENT '变更前状态；创建后的首个变更可为空',
    `to_status` varchar(32) NOT NULL COMMENT '变更后状态',
    `trigger_source` varchar(64) NOT NULL COMMENT '触发来源：product_state_sync/manual_acceptance/stage_outcome/resume/cancel',
    `occurred_at` datetime DEFAULT NULL COMMENT '业务事件发生时间（UTC）',
    `synced_at` datetime NOT NULL COMMENT '平台记录该变更的时间（UTC）',
    `completed_at` datetime DEFAULT NULL COMMENT '本次变更写入的业务完成时间（UTC）',
    `completion_source` varchar(32) DEFAULT NULL COMMENT '完成时间来源',
    `completion_event_id` varchar(256) DEFAULT NULL COMMENT '触发完成的幂等事件标识',
    `reason` text DEFAULT NULL COMMENT '状态变更原因',
    `actor_id` varchar(256) DEFAULT NULL COMMENT '触发人标识；系统同步为空',
    `env` varchar(20) NOT NULL COMMENT '环境分区',
    `avernet_tenant` varchar(64) NOT NULL DEFAULT 'teamclaw' COMMENT '租户分区',
    `gmt_create` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
    `gmt_modified` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
    PRIMARY KEY (`id`),
    UNIQUE KEY `uk_todo_status_history_id` (`avernet_tenant`, `env`, `history_id`),
    KEY `idx_todo_status_history_list` (`avernet_tenant`, `env`, `todo_id`, `id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='待办产品状态变更历史';
