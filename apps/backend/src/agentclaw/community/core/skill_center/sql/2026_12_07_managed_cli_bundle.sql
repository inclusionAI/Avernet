CREATE TABLE IF NOT EXISTS `ac_bot_cli_bundle` (
    `id` BIGINT NOT NULL AUTO_INCREMENT,
    `avernet_tenant` VARCHAR(64) NOT NULL DEFAULT 'default',
    `env` VARCHAR(32) NOT NULL,
    `bot_pk` BIGINT UNSIGNED NOT NULL,
    `stage` VARCHAR(32) NOT NULL DEFAULT 'DRAFT',
    `platform_key` VARCHAR(64) NOT NULL,
    `bundle_sha256` CHAR(64) NOT NULL,
    `oss_key` VARCHAR(512) NOT NULL,
    `compression` VARCHAR(16) NOT NULL DEFAULT 'gzip',
    `size_bytes` BIGINT UNSIGNED NOT NULL DEFAULT 0,
    `cli_codes_json` TEXT NOT NULL,
    `gmt_create` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    `gmt_modified` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (`id`),
    UNIQUE KEY `uk_tenant_env_bot_stage_platform` (`avernet_tenant`, `env`, `bot_pk`, `stage`, `platform_key`),
    KEY `idx_bot_pk` (`bot_pk`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
