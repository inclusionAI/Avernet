-- Runtime audit state for backend-triggered Dima Bot dispatches.

ALTER TABLE `ac_todo_source_import_rule`
  ADD COLUMN `last_triggered_at` timestamp(6) NULL DEFAULT NULL
    COMMENT '最近一次定时派发时间' AFTER `created_by`,
  ADD COLUMN `last_trigger_status` varchar(32) NULL
    COMMENT '最近一次定时派发结果：dispatching/dispatched/failed' AFTER `last_triggered_at`;
