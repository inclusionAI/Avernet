-- Friend-connect approval events must be idempotent by
-- (event_type, biz_type, biz_id, recipient set): a retried BCS notification
-- after a lost response must reuse the existing pending work order instead of
-- creating a second actionable item. The digest lives in dedup_key; terminal
-- rows keep their key so an already-decided request is never reopened.
ALTER TABLE ac_work_order
    ADD COLUMN dedup_key VARCHAR(128) NULL COMMENT 'sha256 idempotency digest for friend approval events';

CREATE UNIQUE INDEX uk_work_order_dedup_key
    ON ac_work_order (avernet_tenant, dedup_key, env);
