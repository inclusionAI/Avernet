CREATE TABLE bcs_channel_routes (
    binding_id VARCHAR(64) NOT NULL,
    im_conversation_id VARCHAR(256) NOT NULL,
    im_conversation_type VARCHAR(16) NOT NULL,
    session_scope VARCHAR(32) NOT NULL,
    im_user_id VARCHAR(128) NOT NULL,
    bcs_session_id VARCHAR(128) NOT NULL UNIQUE,
    last_active_at BIGINT NOT NULL,
    PRIMARY KEY (binding_id, im_conversation_id, session_scope, im_user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
