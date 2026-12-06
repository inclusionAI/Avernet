CREATE TABLE IF NOT EXISTS ac_bot_cli_installation (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    avernet_tenant VARCHAR(64) NOT NULL DEFAULT 'teamclaw',
    env VARCHAR(50) NOT NULL,
    owner_id VARCHAR(128) NOT NULL,
    bot_id VARCHAR(100) NOT NULL,
    cli_code VARCHAR(256) NOT NULL,
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_bot_cli_installation (avernet_tenant, env, owner_id, bot_id, cli_code)
);

CREATE TABLE IF NOT EXISTS ac_skill_set_cli (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    avernet_tenant VARCHAR(64) NOT NULL DEFAULT 'teamclaw',
    env VARCHAR(50) NOT NULL,
    skill_set_id BIGINT NOT NULL,
    cli_code VARCHAR(256) NOT NULL,
    user_id VARCHAR(128) NOT NULL,
    name VARCHAR(256),
    command VARCHAR(256),
    description TEXT,
    icon TEXT,
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_skill_set_cli (avernet_tenant, env, skill_set_id, cli_code)
);

CREATE TABLE IF NOT EXISTS ac_default_skillset_cli_exclusion (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    avernet_tenant VARCHAR(64) NOT NULL DEFAULT 'teamclaw',
    user_id VARCHAR(128) NOT NULL,
    bot_id VARCHAR(100) NOT NULL,
    skill_set_id BIGINT NOT NULL,
    cli_code VARCHAR(256) NOT NULL,
    excluded_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_default_skillset_cli_exclusion
        (avernet_tenant, user_id, bot_id, skill_set_id, cli_code)
);

CREATE TABLE IF NOT EXISTS ac_bot_cli_delivery (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    env VARCHAR(50) NOT NULL,
    bot_pk BIGINT NOT NULL,
    stage VARCHAR(16) NOT NULL,
    cli_code VARCHAR(256) NOT NULL,
    desired_action VARCHAR(16) NOT NULL,
    status VARCHAR(16) NOT NULL,
    last_operation_id VARCHAR(32),
    last_error TEXT,
    gmt_create DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_bot_cli_delivery (env, bot_pk, stage, cli_code),
    KEY idx_bot_cli_delivery_pending (env, bot_pk, stage, status, id)
);
