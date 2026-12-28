-- User-level Bot pin preferences.
-- Conversation groups and Bot-management spaces each own an independent list;
-- the application enforces the 5-per-scope ceiling.
CREATE TABLE ac_bot_pin (
    id BIGINT NOT NULL AUTO_INCREMENT,
    user_id VARCHAR(64) NOT NULL,
    scope VARCHAR(64) NOT NULL,
    bot_id VARCHAR(128) NOT NULL,
    sort_order INT NOT NULL DEFAULT 0,
    env VARCHAR(20) DEFAULT NULL,
    gmt_created DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_bot_pin_user_scope_bot_env (user_id, scope, bot_id, env),
    KEY idx_bot_pin_user_scope_env_order (user_id, scope, env, sort_order)
);
