-- Add automation display metadata and exact Cron scheduling state.

ALTER TABLE `ac_todo_source_import_rule`
  ADD COLUMN `name` varchar(128) NOT NULL DEFAULT '未命名自动化'
    COMMENT '自动化名称'
    AFTER `space_id`,
  ADD COLUMN `schedule_type` varchar(16) NOT NULL DEFAULT 'interval'
    COMMENT '调度类型：interval 固定间隔；cron 自定义周期'
    AFTER `trigger_interval_seconds`,
  ADD COLUMN `timeout_secs` int NOT NULL DEFAULT 1800
    COMMENT '单次自动化执行超时秒数'
    AFTER `cron_expression`;
