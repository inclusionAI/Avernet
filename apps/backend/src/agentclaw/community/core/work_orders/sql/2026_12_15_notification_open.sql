-- Recipient-scoped open facts for work-order notifications.
CREATE TABLE IF NOT EXISTS ac_work_order_notification_open (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    notification_id BIGINT UNSIGNED NOT NULL,
    recipient_user_id VARCHAR(256) NOT NULL,
    source VARCHAR(32) NOT NULL,
    biz_type VARCHAR(64) NOT NULL,
    biz_id VARCHAR(128) NOT NULL,
    first_opened_at DATETIME NOT NULL,
    last_opened_at DATETIME NOT NULL,
    open_count INT UNSIGNED NOT NULL DEFAULT 1,
    env VARCHAR(20) NOT NULL,
    avernet_tenant VARCHAR(64) NOT NULL DEFAULT 'teamclaw',
    gmt_created DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmt_modified DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_work_order_notification_open
        (avernet_tenant, recipient_user_id, notification_id, source, env),
    KEY idx_work_order_notification_open_biz
        (avernet_tenant, biz_type, biz_id, recipient_user_id, env)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
