ALTER TABLE ac_todo_product_interaction
    ADD COLUMN client_request_id VARCHAR(128) NULL AFTER interaction_id,
    ADD COLUMN attempt_count INT NOT NULL DEFAULT 0 AFTER failure_code,
    ADD COLUMN next_retry_at TIMESTAMP NULL AFTER attempt_count,
    ADD COLUMN delivery_deadline_at TIMESTAMP NULL AFTER next_retry_at,
    ADD COLUMN last_attempt_at TIMESTAMP NULL AFTER delivery_deadline_at;

CREATE UNIQUE INDEX uk_todo_product_interaction_request
    ON ac_todo_product_interaction (avernet_tenant, env, todo_id, client_request_id);

CREATE INDEX idx_todo_product_interaction_due
    ON ac_todo_product_interaction (avernet_tenant, env, delivery_state, next_retry_at, id);
