-- Persist scheduling hints consumed by the external Dima auto-import Agent.

ALTER TABLE `ac_todo_source_import_rule`
  ADD COLUMN `scheduler_bot_id` varchar(256) NULL
    COMMENT '创建者名下用于执行定时自动化的 Bot 标识；历史规则可为空'
    AFTER `bot_id`,
  ADD COLUMN `trigger_interval_seconds` int NOT NULL DEFAULT 1800
    COMMENT '自动化触发间隔秒数'
    AFTER `scheduler_bot_id`,
  ADD COLUMN `cron_expression` varchar(128) NOT NULL DEFAULT '*/30 * * * *'
    COMMENT '保留的五段 Cron 表达式，当前运行时不参与调度判断，仅用于展示或未来扩展'
    AFTER `trigger_interval_seconds`;
