-- Append-only Product action facts for daily Todo PV/UV.
CREATE TABLE IF NOT EXISTS ac_todo_user_action_event (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    event_id VARCHAR(128) NOT NULL,
    event_name VARCHAR(64) NOT NULL,
    actor_id VARCHAR(256) NOT NULL,
    space_id BIGINT UNSIGNED NULL,
    todo_id VARCHAR(64) NULL,
    occurred_at TIMESTAMP NOT NULL,
    stat_date DATE NOT NULL,
    env VARCHAR(20) NOT NULL,
    avernet_tenant VARCHAR(64) NOT NULL DEFAULT 'teamclaw',
    gmt_create TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_todo_user_action_event_tenant_env_id (avernet_tenant, env, event_id),
    KEY idx_todo_user_action_event_daily (avernet_tenant, env, event_name, stat_date),
    KEY idx_todo_user_action_event_todo (avernet_tenant, env, todo_id, stat_date),
    KEY idx_todo_user_action_event_space (avernet_tenant, env, space_id, event_name, stat_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
