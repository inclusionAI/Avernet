-- Apply before deploying the Owner-wait deadline writer. Existing readers ignore this additive column.
ALTER TABLE insight_session_recovery_schedule
  ADD COLUMN maintenance_kind VARCHAR(20) NOT NULL DEFAULT 'normal'
  COMMENT '下一项维护工作：normal常规调度、owner_expiry等待Owner到期、cleanup终态收尾';

ALTER TABLE insight_session_recovery_schedule
  ADD INDEX idx_recovery_schedule_kind_due
    (control_plane_env, maintenance_kind, next_check_at_ms, task_id);
