-- Idempotent additive DDL for `ac_todo_source_import_rule`.
--
-- The 2026-11-27 dispatch/schedule migrations and the 2026-12-02 schedule
-- upgrade add columns that the ORM now maps for every read.  A managed schema
-- that missed any of them fails the auto-import tick and the
-- `auto-import-rules` API with MySQL 1054 (`Unknown column
-- 'ac_todo_source_import_rule.name' in 'field list'`).
--
-- This file is safe to re-run: each column is added only when absent.  It
-- is the authoritative repair path for production, where DDL runs through ODC.
-- The in-process guard in
-- `core/repository/implementations/task/todos/schema_guard.py` adds the same
-- columns as a bounded safety net and can be disabled with
-- `TODO_AUTO_IMPORT_SCHEMA_GUARD=disabled` in strict ODC-only environments.

DROP PROCEDURE IF EXISTS `_todo_auto_import_rule_schema_guard`;
DELIMITER //
CREATE PROCEDURE `_todo_auto_import_rule_schema_guard`()
BEGIN
  DECLARE n INT DEFAULT 0;

  SELECT COUNT(*) INTO n FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ac_todo_source_import_rule' AND COLUMN_NAME = 'name';
  IF n = 0 THEN
    ALTER TABLE `ac_todo_source_import_rule`
      ADD COLUMN `name` varchar(128) NOT NULL DEFAULT '未命名自动化' COMMENT '自动化名称';
  END IF;

  SELECT COUNT(*) INTO n FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ac_todo_source_import_rule' AND COLUMN_NAME = 'scheduler_bot_id';
  IF n = 0 THEN
    ALTER TABLE `ac_todo_source_import_rule`
      ADD COLUMN `scheduler_bot_id` varchar(256) NULL COMMENT '创建者名下用于执行定时自动化的 Bot 标识；历史规则可为空';
  END IF;

  SELECT COUNT(*) INTO n FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ac_todo_source_import_rule' AND COLUMN_NAME = 'trigger_interval_seconds';
  IF n = 0 THEN
    ALTER TABLE `ac_todo_source_import_rule`
      ADD COLUMN `trigger_interval_seconds` int NOT NULL DEFAULT 1800 COMMENT '自动化触发间隔秒数';
  END IF;

  SELECT COUNT(*) INTO n FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ac_todo_source_import_rule' AND COLUMN_NAME = 'schedule_type';
  IF n = 0 THEN
    ALTER TABLE `ac_todo_source_import_rule`
      ADD COLUMN `schedule_type` varchar(16) NOT NULL DEFAULT 'interval' COMMENT '调度类型：interval 固定间隔；cron 自定义周期';
  END IF;

  SELECT COUNT(*) INTO n FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ac_todo_source_import_rule' AND COLUMN_NAME = 'cron_expression';
  IF n = 0 THEN
    ALTER TABLE `ac_todo_source_import_rule`
      ADD COLUMN `cron_expression` varchar(128) NOT NULL DEFAULT '*/30 * * * *' COMMENT '外部 Agent 使用的五段 Cron 调度表达式';
  END IF;

  SELECT COUNT(*) INTO n FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ac_todo_source_import_rule' AND COLUMN_NAME = 'timeout_secs';
  IF n = 0 THEN
    ALTER TABLE `ac_todo_source_import_rule`
      ADD COLUMN `timeout_secs` int NOT NULL DEFAULT 1800 COMMENT '单次自动化执行超时秒数';
  END IF;

  SELECT COUNT(*) INTO n FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ac_todo_source_import_rule' AND COLUMN_NAME = 'last_triggered_at';
  IF n = 0 THEN
    ALTER TABLE `ac_todo_source_import_rule`
      ADD COLUMN `last_triggered_at` datetime NULL COMMENT '最近一次定时派发时间';
  END IF;

  SELECT COUNT(*) INTO n FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ac_todo_source_import_rule' AND COLUMN_NAME = 'last_trigger_status';
  IF n = 0 THEN
    ALTER TABLE `ac_todo_source_import_rule`
      ADD COLUMN `last_trigger_status` varchar(32) NULL COMMENT '最近一次定时派发结果：dispatching/dispatched/failed';
  END IF;
END//
DELIMITER ;
CALL `_todo_auto_import_rule_schema_guard`();
DROP PROCEDURE `_todo_auto_import_rule_schema_guard`;
