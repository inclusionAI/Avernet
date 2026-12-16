-- One-time MySQL/MariaDB upgrade; apply before starting the new BaaS binary.
ALTER TABLE `baas_bot_run`
  ADD COLUMN `external_task_id` varchar(128) DEFAULT NULL COMMENT '外部协议任务ID(如A2A taskId)' AFTER `result_content_long`;

ALTER TABLE `baas_bot_run`
  ADD UNIQUE KEY `uk_baas_bot_run_external_task_id` (`external_task_id`);
