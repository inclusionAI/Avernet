-- Increase Todo description storage for full imported Dima documents.
-- Apply once to existing installations before deploying this writer. No row
-- is rewritten; the change only raises the column's storage ceiling.

ALTER TABLE `ac_todo`
  MODIFY COLUMN `description` MEDIUMTEXT NOT NULL COMMENT '待办描述';
