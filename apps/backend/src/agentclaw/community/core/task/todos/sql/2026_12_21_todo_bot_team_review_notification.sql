-- Delivery state for Bot-team review notifications.
-- One row identifies one todo / stage-rollout / review-bot target.
CREATE TABLE IF NOT EXISTS `ac_todo_bot_team_review_notification` (
    `id`               BIGINT       NOT NULL AUTO_INCREMENT,
    `notification_id` VARCHAR(128) NOT NULL COMMENT 'Target-level stable notification ID',
    `todo_id`          VARCHAR(64)  NOT NULL COMMENT 'Todo stable ID',
    `stage_rollout_id` BIGINT       NOT NULL COMMENT 'Protocol stage rollout ID',
    `review_bot_id`    VARCHAR(128) NOT NULL COMMENT 'Configured review Bot ID',
    `state`            VARCHAR(32)  NOT NULL COMMENT 'sending/sent/failed',
    `attempt_count`    INT          NOT NULL DEFAULT 1 COMMENT 'Delivery attempt count',
    `last_error`       TEXT         NULL COMMENT 'Most recent delivery error',
    `last_attempt_at`  TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT 'Last claim time',
    `delivered_at`      TIMESTAMP    NULL COMMENT 'Successful delivery time',
    `env`              VARCHAR(20)  NOT NULL COMMENT 'Environment partition',
    `avernet_tenant`    VARCHAR(64)  NOT NULL DEFAULT 'teamclaw' COMMENT 'Tenant partition',
    `gmt_create`       TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    `gmt_modified`     TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (`id`),
    UNIQUE KEY `uk_todo_bot_team_review_notification_id`
        (`avernet_tenant`, `env`, `notification_id`),
    UNIQUE KEY `uk_todo_bot_team_review_notification_target`
        (`avernet_tenant`, `env`, `todo_id`, `stage_rollout_id`, `review_bot_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    COMMENT='Bot-team review notification delivery state';
