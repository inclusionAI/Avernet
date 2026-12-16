-- Apply before enabling typed maintenance scans. Existing rows belong to session recovery.
ALTER TABLE insight_session_recovery_schedule ADD COLUMN task_type VARCHAR(32) NOT NULL DEFAULT 'session_recovery';
CREATE INDEX idx_repair_schedule_type_due ON insight_session_recovery_schedule (control_plane_env, task_type, maintenance_kind, next_check_at_ms, task_id);
