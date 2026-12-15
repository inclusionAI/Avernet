-- Cross-run incremental task analysis index for RSI strategies (state.kv@1).
-- Dialect: OceanBase (MySQL mode); `GLOBAL` marks secondary indexes as global.
-- ORM: core/evolution_runs/task_index_orm.py (column-for-column parity test-pinned).
CREATE TABLE IF NOT EXISTS `ac_evolution_task_index` (
  `id`                         varchar(32)  NOT NULL COMMENT '记录唯一标识（uuid4 hex）',
  `scope`                      varchar(64)  NOT NULL COMMENT 'Bot/项目作用域键（env/tenant/entity_id/bot_id 哈希）',
  `task_key`                   varchar(256) NOT NULL COMMENT '任务唯一键（<app>/<namespace>/<external_id>）',
  `app`                        varchar(64)  NOT NULL COMMENT '业务应用标识',
  `source_namespace`           varchar(64)  NOT NULL COMMENT '任务来源命名空间（如工作空间、项目或业务域）',
  `external_id`                varchar(64)  NOT NULL COMMENT '任务外部唯一标识（如工单 ID 或会话 ID）',
  `last_completed_fingerprint` varchar(64)  DEFAULT NULL COMMENT '最近一次成功 Judge 的证据指纹 SHA-256',
  `last_run_id`                varchar(32)  DEFAULT NULL COMMENT '最近一次成功 Judge 的 Run ID',
  `judge_artifact_uri`         varchar(512) DEFAULT NULL COMMENT '最近一次成功 Judge 报告在对象存储中的相对路径',
  `attempt_status`             varchar(32)  NOT NULL COMMENT '最近尝试状态: pending/running/failed/needs-evidence/completed',
  `attempt_fingerprint`        varchar(64)  DEFAULT NULL COMMENT '最近尝试对应的证据指纹 SHA-256',
  `attempt_reason`             varchar(512) DEFAULT NULL COMMENT '最近尝试说明或失败原因',
  `retry_when`                 varchar(256) DEFAULT NULL COMMENT 'needs-evidence 状态下的恢复重试条件',
  `gmt_create`                 timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
  `gmt_modified`               timestamp    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '修改时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_evolution_task_scope_key` (`scope`, `task_key`) GLOBAL,
  KEY `idx_evolution_task_scope_status` (`scope`, `attempt_status`) GLOBAL
) DEFAULT CHARSET = utf8mb4
  COMMENT = 'Bot Evolution 跨轮增量任务分析指纹索引表';
