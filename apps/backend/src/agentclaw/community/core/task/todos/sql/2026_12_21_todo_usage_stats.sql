-- Explicit user-initiated Todo workbench usage facts for daily PV/UV.
-- PV = COUNT(*), UV = COUNT(DISTINCT user_id) under the requested filters.
-- Automatic imports, schedulers, Todo runs and background polling never write
-- this table; they do not pass through the usage-events HTTP seam.
CREATE TABLE IF NOT EXISTS `ac_todo_usage_event` (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    event_id VARCHAR(64) NOT NULL,
    client_event_id VARCHAR(128) NULL,
    event_date DATE NOT NULL,
    action_type VARCHAR(32) NOT NULL,
    space_id BIGINT NOT NULL,
    todo_id VARCHAR(64) NULL,
    user_id VARCHAR(256) NOT NULL,
    env VARCHAR(20) NOT NULL,
    avernet_tenant VARCHAR(64) NOT NULL DEFAULT 'teamclaw',
    gmt_create TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_todo_usage_event_tenant_env_event (avernet_tenant, env, event_id),
    UNIQUE KEY uk_todo_usage_event_client (avernet_tenant, env, client_event_id),
    KEY idx_todo_usage_event_query (avernet_tenant, env, event_date, action_type, space_id, todo_id),
    KEY idx_todo_usage_event_user (avernet_tenant, env, event_date, action_type, user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
