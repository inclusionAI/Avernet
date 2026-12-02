ALTER TABLE ac_todo_product_interaction
  ADD COLUMN failure_reason VARCHAR(512) NULL COMMENT 'Bounded user-facing failure reason' AFTER failure_code,
  ADD COLUMN completed_at TIMESTAMP NULL DEFAULT NULL COMMENT 'Terminal completion timestamp' AFTER failure_reason;
